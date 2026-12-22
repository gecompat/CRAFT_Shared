"""Process-local model capacity shared by interactive and background workers."""

from collections import deque
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from math import isfinite
from threading import Condition, Event, Lock, TIMEOUT_MAX
from time import monotonic
from typing import Callable, Iterator

from .request import _Admission, _BoundGuard


@dataclass(frozen=True)
class Timing:
    attempt_id: str
    kind: str
    outcome: str
    queue_seconds: float
    run_seconds: float | None
    model_seconds: float | None
    cache_hit: bool | None
    retry: bool | None


class Lease:
    """Owned by one worker. Call check between interruptible chunks of work."""

    def __init__(self, allowed: Callable[[], bool], live_route: Callable[[], bool] | None = None):
        self._allowed = allowed
        self._live_route = live_route
        self._scope = allowed.scope if isinstance(allowed, _BoundGuard) else None
        self._admitted = False
        self._released = False
        self._cancelled = Event()
        self._worker_lock = Lock()
        self._holds_slot = False
        self._verify_claim: Callable[[], None] | None = None
        self._yield_slot: Callable[[], bool] | None = None
        self._model_seconds = self._cache_hit = self._retry = None

    def _active(self) -> None:
        if self._cancelled.is_set():
            raise CancelledError()
        if self._released:
            raise PermissionError("Lease released")
        if self._scope is not None:
            self._scope.check()

    def check(self) -> None:
        """Admit once. A bound route remains subject to live delivery checks."""
        self._active()
        if self._verify_claim is not None:
            self._verify_claim()
        self._check_live_route()
        if not self._admitted or not isinstance(self._allowed, _Admission):
            if self._allowed() is not True:
                raise PermissionError("Access denied")
            self._admitted = True
            self._check_live_route()
        self._active()

    def _check_live_route(self) -> None:
        if self._live_route is not None and self._live_route() is not True:
            raise PermissionError("Resource route denied")

    def checkpoint(self) -> None:
        """Check the lease and let eligible interactive work use a contested local slot."""
        if not self._worker_lock.acquire(blocking=False):
            raise RuntimeError("Wait for the local worker to stop before checkpointing")
        try:
            self.check()
            if self._yield_slot is not None and self._yield_slot():
                self.check()
        finally:
            self._worker_lock.release()

    @contextmanager
    def _granted(self):
        with self._worker_lock:
            self._holds_slot = True
        try:
            yield
        finally:
            with self._worker_lock:
                self._holds_slot = False

    @contextmanager
    def _worker_run(self):
        if not self._worker_lock.acquire(blocking=False):
            raise RuntimeError("This lease already has a local worker or checkpoint")
        try:
            if not self._holds_slot:
                raise PermissionError("A granted slot is required for local execution")
            self.check()
            yield
        finally:
            self._worker_lock.release()

    def record(self, *, cache_hit: bool | None = None, retry: bool | None = None,
               model_seconds: float | None = None) -> None:
        """Attach measured values. Omitted values remain unknown."""
        for flag in (cache_hit, retry):
            if flag is not None and type(flag) is not bool:
                raise ValueError("Expected a boolean")
        if model_seconds is not None:
            if (type(model_seconds) not in (int, float)
                    or not isfinite(model_seconds) or model_seconds < 0):
                raise ValueError("Invalid model duration")
            self._model_seconds = model_seconds
        if cache_hit is not None:
            self._cache_hit = cache_hit
        if retry is not None:
            self._retry = retry


class Governor:
    """FIFO per class, with at most three priority grants per waiting background grant.

    Share an instance across all worker threads. Attempt IDs are unique for the
    lifetime of this instance. History is kept in memory for the duration of a run.
    """

    def __init__(self, capacity: int = 1, *, min_capacity: int = 1,
                 max_capacity: int | None = None, yield_on_reduction: bool = False):
        if max_capacity is None:
            max_capacity = capacity
        if (type(capacity) is not int or type(min_capacity) is not int
                or type(max_capacity) is not int
                or not 0 <= min_capacity <= capacity <= max_capacity):
            raise ValueError("Expected integer capacities with 0 <= minimum <= initial <= maximum")
        if type(yield_on_reduction) is not bool:
            raise ValueError("Expected an explicit reduction policy")
        self._min_capacity = min_capacity
        self._max_capacity = max_capacity
        self._capacity = capacity
        self._yield_on_reduction = yield_on_reduction
        self._condition = Condition()
        self._queues = {"interactive": deque(), "background": deque()}
        self._leases: dict[str, Lease] = {}
        self._running: set[str] = set()
        self._seen: set[str] = set()
        self._history: list[Timing] = []
        self._burst = 0

    @property
    def capacity(self) -> int:
        """Current admission limit. Active leases can exceed it after a reduction."""
        with self._condition:
            return self._capacity

    def set_capacity(self, capacity: int) -> None:
        """Change the admission limit within the configured bounds."""
        if (type(capacity) is not int
                or not self._min_capacity <= capacity <= self._max_capacity):
            raise ValueError("Capacity is outside the configured bounds")
        with self._condition:
            increased = capacity > self._capacity
            self._capacity = capacity
            if increased:
                self._condition.notify_all()

    @property
    def pending(self) -> tuple[str, ...]:
        """Queued IDs in arrival order."""
        with self._condition:
            return tuple(key for key in self._leases if key not in self._running)

    @property
    def active(self) -> int:
        with self._condition:
            return len(self._running)

    @property
    def history(self) -> tuple[Timing, ...]:
        with self._condition:
            return tuple(self._history)

    def summary(self) -> dict:
        """Only known observations contribute to means and rates."""
        rows = self.history
        result = {"attempts": len(rows), "outcomes": {}}
        for row in rows:
            counts = result["outcomes"]
            counts[row.outcome] = counts.get(row.outcome, 0) + 1
        for field in ("queue_seconds", "run_seconds", "model_seconds", "cache_hit", "retry"):
            known = [value for row in rows if (value := getattr(row, field)) is not None]
            result[field] = {
                "observations": len(known),
                "total": sum(known) if known else None,
                "mean": sum(known) / len(known) if known else None,
            }
        return result

    def cancel(self, attempt_id: str) -> bool:
        """Wake a queued worker or signal an active one without reclaiming its slot."""
        with self._condition:
            lease = self._leases.get(attempt_id)
            if lease is None or lease._cancelled.is_set():
                return False
            lease._cancelled.set()
            scope = lease._scope
            self._condition.notify_all()
        if scope is not None:
            scope.cancel()
        return True

    def _next(self) -> str:
        foreground = self._queues["interactive"]
        background = self._queues["background"]
        if background and (not foreground or self._burst >= 3):
            return background[0]
        return foreground[0]

    def _wait_for_slot(self, attempt_id: str, kind: str, lease: Lease, *,
                       started: float, timeout: float | None = None) -> float:
        """Wait with the condition held and the attempt already in its queue."""
        while True:
            lease._active()
            remaining = None if timeout is None else timeout - (monotonic() - started)
            if ((remaining is None or timeout == 0 or remaining > 0)
                    and len(self._running) < self._capacity
                    and self._next() == attempt_id):
                self._queues[kind].popleft()
                self._running.add(attempt_id)
                if kind == "interactive" and self._queues["background"]:
                    self._burst += 1
                else:
                    self._burst = 0
                granted = monotonic()
                self._condition.notify_all()
                return granted
            if remaining is not None and remaining <= 0:
                raise TimeoutError("Slot wait expired")
            self._condition.wait(remaining)

    @contextmanager
    def slot(self, attempt_id: str, *, kind: str, allowed: Callable[[], bool],
             timeout: float = 60, live_route: Callable[[], bool] | None = None) -> Iterator[Lease]:
        """Use admission(decide) for new work. All other guards remain live."""
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("Expected a nonempty attempt ID")
        if kind not in self._queues or not callable(allowed):
            raise ValueError("Invalid scheduling class or guard")
        if live_route is not None and not callable(live_route):
            raise ValueError("Invalid live route guard")
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("Invalid timeout")
        lease = Lease(allowed, live_route)
        queue = self._queues[kind]
        started = monotonic()
        granted = entered = None
        paused_seconds = 0.0
        outcome = "failed"

        def yield_slot() -> bool:
            nonlocal paused_seconds
            with self._condition:
                lease._active()
                active = len(self._running)
                contested = (active == self._capacity and self._queues["interactive"]
                             and self._burst < 3)
                reduced = self._yield_on_reduction and active > self._capacity
                if not reduced and not contested:
                    return False
                paused = monotonic()
                self._running.remove(attempt_id)
                queue.append(attempt_id)
                # Pending IDs reflect this new queue arrival.
                self._leases[attempt_id] = self._leases.pop(attempt_id)
                self._condition.notify_all()
                try:
                    resumed = self._wait_for_slot(attempt_id, kind, lease, started=paused)
                except BaseException:
                    lease._released = True
                    paused_seconds += monotonic() - paused
                    raise
                paused_seconds += resumed - paused
                return True

        with self._condition:
            if attempt_id in self._seen:
                raise ValueError("Reused attempt ID")
            self._seen.add(attempt_id)
            self._leases[attempt_id] = lease
            queue.append(attempt_id)
        try:
            watch = lease._scope._watch(self._condition) if lease._scope else nullcontext()
            with watch:
                with self._condition:
                    try:
                        granted = self._wait_for_slot(
                            attempt_id, kind, lease, started=started, timeout=timeout)
                    except TimeoutError:
                        outcome = "timed_out"
                        raise
                lease.check()
                if type(self) is Governor and kind == "background":
                    lease._yield_slot = yield_slot
                entered = monotonic()
                with lease._granted():
                    yield lease
                lease._active()
            outcome = "completed"
        except CancelledError:
            outcome = "cancelled"
            raise
        except PermissionError:
            outcome = "denied"
            raise
        finally:
            ended = monotonic()
            with self._condition:
                # Close cancellation and publish the outcome under the same lock.
                cancelled_at_exit = outcome == "completed" and lease._cancelled.is_set()
                if cancelled_at_exit:
                    outcome = "cancelled"
                if attempt_id in queue:
                    queue.remove(attempt_id)
                self._running.discard(attempt_id)
                lease._released = True
                lease._allowed = lease._scope = None
                lease._live_route = None
                lease._yield_slot = None
                del self._leases[attempt_id]
                self._history.append(Timing(
                    attempt_id, kind, outcome,
                    (ended if granted is None else granted) - started + paused_seconds,
                    None if entered is None else ended - entered - paused_seconds,
                    lease._model_seconds, lease._cache_hit, lease._retry,
                ))
                self._condition.notify_all()
            if cancelled_at_exit:
                raise CancelledError()
