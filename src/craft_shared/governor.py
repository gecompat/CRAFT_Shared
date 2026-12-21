"""Process-local model capacity shared by interactive and background workers."""

from collections import deque
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from math import isfinite
from threading import Condition, Event, TIMEOUT_MAX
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

    def __init__(self, allowed: Callable[[], bool]):
        self._allowed = allowed
        self._scope = allowed.scope if isinstance(allowed, _BoundGuard) else None
        self._admitted = False
        self._released = False
        self._cancelled = Event()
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
        if not self._admitted or not isinstance(self._allowed, _Admission):
            if self._allowed() is not True:
                raise PermissionError("Access denied")
            self._admitted = True
        self._active()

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
                 max_capacity: int | None = None):
        if max_capacity is None:
            max_capacity = capacity
        if (type(capacity) is not int or type(min_capacity) is not int
                or type(max_capacity) is not int
                or not 0 <= min_capacity <= capacity <= max_capacity):
            raise ValueError("Expected integer capacities with 0 <= minimum <= initial <= maximum")
        self._min_capacity = min_capacity
        self._max_capacity = max_capacity
        self._capacity = capacity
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

    @contextmanager
    def slot(self, attempt_id: str, *, kind: str, allowed: Callable[[], bool],
             timeout: float = 60) -> Iterator[Lease]:
        """Use admission(decide) for new work. All other guards remain live."""
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("Expected a nonempty attempt ID")
        if kind not in self._queues or not callable(allowed):
            raise ValueError("Invalid scheduling class or guard")
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("Invalid timeout")
        lease = Lease(allowed)
        queue = self._queues[kind]
        started = monotonic()
        granted = entered = None
        outcome = "failed"
        with self._condition:
            if attempt_id in self._seen:
                raise ValueError("Reused attempt ID")
            self._seen.add(attempt_id)
            self._leases[attempt_id] = lease
            queue.append(attempt_id)
        try:
            watch = lease._scope._watch(self._condition) if lease._scope else nullcontext()
            with watch, self._condition:
                while True:
                    lease._active()
                    remaining = timeout - (monotonic() - started)
                    if ((timeout == 0 or remaining > 0)
                            and len(self._running) < self._capacity
                            and self._next() == attempt_id):
                        queue.popleft()
                        self._running.add(attempt_id)
                        if kind == "interactive" and self._queues["background"]:
                            self._burst += 1
                        else:
                            self._burst = 0
                        granted = monotonic()
                        self._condition.notify_all()
                        break
                    if remaining <= 0:
                        outcome = "timed_out"
                        raise TimeoutError("Slot wait expired")
                    self._condition.wait(remaining)
            lease.check()
            entered = monotonic()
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
                del self._leases[attempt_id]
                self._history.append(Timing(
                    attempt_id, kind, outcome,
                    (ended if granted is None else granted) - started,
                    None if entered is None else ended - entered,
                    lease._model_seconds, lease._cache_hit, lease._retry,
                ))
                self._condition.notify_all()
            if cancelled_at_exit:
                raise CancelledError()
