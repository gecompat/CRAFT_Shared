"""Cooperative scheduling for one pool shared by independent workers."""

from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
import json
from math import isfinite
import re
from threading import Condition, TIMEOUT_MAX
from time import monotonic
from typing import Callable, Iterator
from uuid import uuid4

from .governor import Governor, Lease, Timing


_LOCK = """
DECLARE @result int;
EXEC @result = sys.sp_getapplock @Resource = %s, @LockMode = 'Exclusive',
    @LockOwner = 'Transaction', @LockTimeout = 1000;
SELECT @result;
"""
_READ = """
SELECT state, DATEDIFF_BIG(millisecond, '19700101', SYSUTCDATETIME())
FROM dbo.craft_resource_pool WHERE pool_id = %s
"""
_WRITE = "UPDATE dbo.craft_resource_pool SET state = %s WHERE pool_id = %s"
_SEEN = "SELECT 1 FROM dbo.craft_resource_attempt WHERE pool_id = %s AND attempt_id = %s"
_REMEMBER = "INSERT INTO dbo.craft_resource_attempt (pool_id, attempt_id) VALUES (%s, %s)"


class SqlPool:
    """Transactional pool state on a single SQL Server authority.

    The factory returns a fresh pymssql connection in transactional mode.
    Install the pool schema and provision the row before using the pool.
    """

    def __init__(self, connect: Callable, pool_id: str, *, verify: Callable | None = None):
        if not isinstance(pool_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,63}", pool_id):
            raise ValueError("Invalid pool ID")
        self._connect = connect
        self._pool_id = pool_id
        self._verify = verify

    @contextmanager
    def transaction(self):
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                if self._verify is not None:
                    self._verify(cursor)
                cursor.execute(_LOCK, ("craft_resource_pool:" + self._pool_id,))
                if cursor.fetchone()[0] not in (0, 1):
                    raise RuntimeError("Resource pool authority unavailable")
                cursor.execute(_READ, (self._pool_id,))
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("Resource pool is not provisioned")
                encoded, now = row
                state = json.loads(encoded)
                if state["version"] != 1:
                    raise RuntimeError("Unsupported resource pool state")
                def register(attempt_id):
                    parameters = (self._pool_id, attempt_id)
                    cursor.execute(_SEEN, parameters)
                    if cursor.fetchone() is not None:
                        raise ValueError("Reused attempt ID")
                    cursor.execute(_REMEMBER, parameters)

                yield state, now, register
                updated = json.dumps(state, separators=(",", ":"), sort_keys=True)
                if updated != encoded:
                    cursor.execute(_WRITE, (updated, self._pool_id))
            connection.commit()
        finally:
            # Closing the connection rolls back an unfinished transaction.
            connection.close()


def _queues(state, now):
    attempts = state["attempts"]
    queues = {"interactive": [], "background": []}
    expired = []
    for key, entry in attempts.items():
        if entry["state"] != "waiting":
            continue
        if entry["until"] <= now:
            expired.append(key)
        elif not entry["cancelled"]:
            queues[entry["kind"]].append(key)
    for key in expired:
        del attempts[key]
    for queue in queues.values():
        queue.sort(key=lambda key: attempts[key]["position"])
    return queues


def _enqueue(state, entry, now, lifetime):
    entry.update(state="waiting", position=state["next"], until=now + lifetime)
    state["next"] += 1


def _active(state):
    return sum(entry["state"] == "running" for entry in state["attempts"].values())


class DistributedGovernor:
    """Use one authority for admission and checkpoints across all workers.

    A worker returns a slot only after physical use ends. Loss of contact
    leaves a running claim occupied until explicit reconciliation.
    """

    def __init__(self, pool: SqlPool, *, poll_seconds: float = 0.1,
                 capacity_controller: str | None = None):
        if (type(poll_seconds) not in (int, float) or not isfinite(poll_seconds)
                or not 0.01 <= poll_seconds <= 1):
            raise ValueError("Expected a polling interval from 0.01 to 1 seconds")
        if capacity_controller is not None and (
            not isinstance(capacity_controller, str)
            or not re.fullmatch(r"[!-~]{1,160}", capacity_controller)
        ):
            raise ValueError("Invalid capacity controller ID")
        self._pool = pool
        self._poll = poll_seconds
        self._capacity_controller = capacity_controller
        self._condition = Condition()
        self._history: list[Timing] = []

    @property
    def history(self) -> tuple[Timing, ...]:
        with self._condition:
            return tuple(self._history)

    summary = Governor.summary

    @property
    def active(self) -> int:
        with self._pool.transaction() as (state, _, _register):
            return _active(state)

    @property
    def pending(self) -> tuple[str, ...]:
        with self._pool.transaction() as (state, now, _register):
            queues = _queues(state, now)
            return tuple(sorted(queues["interactive"] + queues["background"],
                                key=lambda key: state["attempts"][key]["position"]))

    @property
    def capacity(self) -> int:
        with self._pool.transaction() as (state, _, _register):
            return state["capacity"]

    def set_capacity(self, capacity: int) -> None:
        """Set capacity within the row's bounds and controller assignment."""
        self._set_capacity(capacity)

    @staticmethod
    def _check_adaptive_pool(state, maximum):
        controller = state.get("capacity_controller")
        if not isinstance(controller, str) or not re.fullmatch(r"[!-~]{1,160}", controller):
            raise ValueError("Adaptive SQL capacity requires a provisioned controller ID")
        if state["min"] != 0 or state["max"] != maximum:
            raise ValueError("Adaptive pool bounds must match the provisioned SQL pool")
        if type(state["capacity"]) is not int or not 0 <= state["capacity"] <= maximum:
            raise ValueError("Adaptive pool capacity is outside its provisioned bounds")

    def _validate_adaptive_pool(self, maximum):
        with self._pool.transaction() as (state, _, _register):
            self._check_adaptive_pool(state, maximum)

    def _set_capacity(self, capacity, *, adaptive_maximum=None):
        with self._pool.transaction() as (state, _, _register):
            if adaptive_maximum is not None:
                self._check_adaptive_pool(state, adaptive_maximum)
            if "capacity_controller" in state or self._capacity_controller is not None:
                controller = state.get("capacity_controller")
                if controller is None or controller != self._capacity_controller:
                    raise PermissionError("Only the assigned capacity controller may change the pool")
            if type(capacity) is not int or not state["min"] <= capacity <= state["max"]:
                raise ValueError("Capacity is outside the configured bounds")
            state["capacity"] = capacity

    def cancel(self, attempt_id: str) -> bool:
        with self._pool.transaction() as (state, now, _register):
            _queues(state, now)
            entry = state["attempts"].get(attempt_id)
            if entry is None or entry["cancelled"]:
                return False
            entry["cancelled"] = True
            return True

    def reconcile_stopped(self, attempt_id: str, *, confirm_stopped: Callable[[], bool]) -> bool:
        """Return a stranded claim after the caller fences its resource user."""
        with self._pool.transaction() as (state, _, _register):
            entry = state["attempts"].get(attempt_id)
            if entry is None or entry["state"] != "running":
                return False
            if confirm_stopped() is not True:
                raise PermissionError("Resource use has not been fenced")
            del state["attempts"][attempt_id]
            return True

    @staticmethod
    def _entry(state, attempt_id, owner):
        entry = state["attempts"].get(attempt_id, {})
        if entry.get("owner") != owner:
            raise TimeoutError("Resource queue claim expired")
        if entry["cancelled"]:
            raise CancelledError()
        return entry

    def _wait(self, lease, attempt_id, owner, *, deadline=None, immediate=False):
        while True:
            lease._active()
            lease._check_live_route()
            with self._pool.transaction() as (state, now, _register):
                queues = _queues(state, now)
                entry = self._entry(state, attempt_id, owner)
                if deadline is not None and monotonic() >= deadline and not immediate:
                    raise TimeoutError("Slot wait expired")
                # Heartbeats can abandon waiting attempts, never running work.
                if entry["until"] < now + 25000:
                    entry["until"] = now + 30000
                foreground, background = queues["interactive"], queues["background"]
                preferred = (background if background and (not foreground or state["burst"] >= 3)
                             else foreground)
                if _active(state) < state["capacity"] and preferred and preferred[0] == attempt_id:
                    entry["state"] = "running"
                    entry.pop("until")
                    entry.pop("position")
                    state["burst"] = (state["burst"] + 1
                                      if entry["kind"] == "interactive" and background else 0)
                    return monotonic()
            if immediate:
                raise TimeoutError("Slot wait expired")
            with self._condition:
                remaining = self._poll if deadline is None else min(self._poll, deadline - monotonic())
                if remaining > 0:
                    self._condition.wait(remaining)

    @contextmanager
    def slot(self, attempt_id: str, *, kind: str, allowed: Callable[[], bool],
             timeout: float = 60, live_route: Callable[[], bool] | None = None) -> Iterator[Lease]:
        if not isinstance(attempt_id, str) or not re.fullmatch(r"[!-~]{1,160}", attempt_id):
            raise ValueError("Expected a printable ASCII attempt ID of at most 160 characters")
        if kind not in ("interactive", "background") or not callable(allowed):
            raise ValueError("Invalid scheduling class or guard")
        if live_route is not None and not callable(live_route):
            raise ValueError("Invalid live route guard")
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("Invalid timeout")
        lease = Lease(allowed, live_route)
        owner = uuid4().hex
        started = monotonic()
        granted = entered = None
        paused_seconds = 0.0
        outcome = "failed"

        def verify_running():
            with self._pool.transaction() as (state, _, _register):
                if self._entry(state, attempt_id, owner)["state"] != "running":
                    raise PermissionError("Resource claim is not active")

        def yield_slot() -> bool:
            nonlocal paused_seconds
            with self._pool.transaction() as (state, now, _register):
                queues = _queues(state, now)
                entry = self._entry(state, attempt_id, owner)
                active, capacity = _active(state), state["capacity"]
                contested = active == capacity and queues["interactive"] and state["burst"] < 3
                if active <= capacity and not contested:
                    return False
                paused = monotonic()
                _enqueue(state, entry, now, 30000)
            try:
                self._wait(lease, attempt_id, owner)
            except BaseException:
                lease._released = True
                raise
            finally:
                paused_seconds += monotonic() - paused
            return True

        try:
            with self._pool.transaction() as (state, now, register):
                register(attempt_id)
                entry = {"owner": owner, "kind": kind, "cancelled": False}
                state["attempts"][attempt_id] = entry
                _enqueue(state, entry, now, 30000)
            watch = lease._scope._watch(self._condition) if lease._scope else nullcontext()
            with watch:
                deadline = started + timeout
                granted = self._wait(lease, attempt_id, owner, deadline=deadline,
                                     immediate=timeout == 0)
                if timeout and monotonic() >= deadline:
                    raise TimeoutError("Slot wait expired")
                lease._verify_claim = verify_running
                lease.check()
                if timeout and monotonic() >= deadline:
                    raise TimeoutError("Slot wait expired")
                if kind == "background":
                    lease._yield_slot = yield_slot
                entered = monotonic()
                with lease._granted():
                    yield lease
                lease.check()
            outcome = "completed"
        except CancelledError:
            outcome = "cancelled"
            if lease._scope is not None:
                lease._scope.cancel()
            raise
        except PermissionError:
            outcome = "denied"
            raise
        except TimeoutError:
            if entered is None:
                outcome = "timed_out"
            raise
        finally:
            ended = monotonic()
            cancelled_at_exit = False
            try:
                with self._pool.transaction() as (state, _, _register):
                    entry = state["attempts"].get(attempt_id, {})
                    if entry.get("owner") == owner:
                        if outcome == "completed" and entry["cancelled"]:
                            outcome = "cancelled"
                            cancelled_at_exit = True
                        del state["attempts"][attempt_id]
            except BaseException:
                outcome = "release_unconfirmed"
                raise
            finally:
                if cancelled_at_exit and lease._scope is not None:
                    lease._scope.cancel()
                lease._released = True
                lease._allowed = lease._scope = None
                lease._live_route = None
                lease._yield_slot = lease._verify_claim = None
                with self._condition:
                    self._history.append(Timing(
                        attempt_id, kind, outcome,
                        (ended if granted is None else granted) - started + paused_seconds,
                        None if entered is None else ended - entered - paused_seconds,
                        lease._model_seconds, lease._cache_hit, lease._retry,
                    ))
            if cancelled_at_exit:
                raise CancelledError()
