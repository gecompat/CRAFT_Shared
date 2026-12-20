"""A process-local lifetime for work already admitted by the caller's authority."""

from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass
import os
from threading import Lock
from typing import Callable


@dataclass(frozen=True, slots=True, repr=False)
class _Admission:
    decide: Callable[[], bool]

    def __call__(self) -> bool:
        return self.decide() is True


def admission(decide: Callable[[], bool]) -> Callable[[], bool]:
    """Mark a one-time decision for each new lease, without caching across leases."""
    if not callable(decide) or isinstance(decide, _BoundGuard):
        raise TypeError("Expected an admission check")
    return _Admission(decide)


class RequestScope:
    """One trusted request, including internal pauses. Carries no user credentials."""

    def __init__(self):
        self._process = os.getpid()
        self._lock = Lock()
        self._state = "active"
        self._entered = False
        self._waiters = []

    def __reduce_ex__(self, protocol):
        raise TypeError("Request scopes cannot be copied or serialized")

    def __enter__(self):
        self.check()
        with self._lock:
            if self._entered or self._state != "active":
                raise PermissionError("Request unavailable")
            self._entered = True
        return self

    def __exit__(self, *exc):
        self.close()

    def check(self) -> None:
        """Check only the lifetime of this request, without resolving permissions."""
        if self._process != os.getpid():
            raise PermissionError("Request unavailable")
        with self._lock:
            if self._state == "cancelled":
                raise CancelledError()
            if self._state != "active":
                raise PermissionError("Request unavailable")

    def guard(self, live_route: Callable[[], bool]):
        """Bind a live delivery check to this request for a resource lease."""
        self.check()
        if not callable(live_route) or isinstance(live_route, _Admission):
            raise TypeError("Expected a delivery check")
        return _BoundGuard(self, live_route)

    def close(self) -> None:
        self._finish("closed")

    def cancel(self) -> None:
        self._finish("cancelled")

    def _finish(self, state):
        with self._lock:
            if self._state != "active":
                return
            self._state = state
            waiters = self._waiters.copy()
        # Never acquire a scheduler lock while holding the request lock.
        for condition in waiters:
            with condition:
                condition.notify_all()

    @contextmanager
    def _watch(self, condition):
        self.check()
        with self._lock:
            self._waiters.append(condition)
        try:
            yield
        finally:
            with self._lock:
                self._waiters.remove(condition)


@dataclass(frozen=True, slots=True, repr=False)
class _BoundGuard:
    scope: RequestScope
    live_route: Callable[[], bool]

    def __call__(self) -> bool:
        self.scope.check()
        permitted = self.live_route() is True
        self.scope.check()
        return permitted
