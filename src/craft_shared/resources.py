"""Admission for caller-owned physical pools and optional host sharing."""

from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
from threading import Lock
from time import monotonic

from .distributed import DistributedGovernor
from .governor import Governor
from .workers import WorkerLimitsUnavailable


@dataclass(frozen=True)
class CapacityDecision:
    capacity: int
    native_limit_active: bool


class ResourcePool:
    """One authority for all services that use the same physical capacity."""

    def __init__(self, slots, *, reserve=0, apply_optional_native_limit=None,
                 distributed: DistributedGovernor | None = None):
        if type(slots) is not int or slots < 1:
            raise ValueError("Expected a positive number of physical slots")
        if type(reserve) is not int or not 0 <= reserve <= slots:
            raise ValueError("Expected a reserve within the physical capacity")
        if apply_optional_native_limit is not None and not callable(apply_optional_native_limit):
            raise TypeError("Expected a native limit callback")
        self._available = slots - reserve
        self._apply_native = apply_optional_native_limit
        self._distributed = distributed
        if distributed is None:
            self.governor = Governor(self._available, min_capacity=0, yield_on_reduction=True)
        else:
            if not isinstance(distributed, DistributedGovernor):
                raise TypeError("Expected a distributed governor")
            if apply_optional_native_limit is not None:
                raise ValueError("Configure process-native limits separately from distributed admission")
            distributed._validate_adaptive_pool(self._available)
            self.governor = distributed
        self._lock = Lock()

    def update_load(self, foreign_slots) -> CapacityDecision:
        """Adapt to externally occupied slot equivalents using an optional OS control.

        The callback must apply any optional native limit only to owned
        resources. Raise WorkerLimitsUnavailable or OSError when unavailable.
        Mandatory worker isolation remains the caller's separate requirement.
        """
        if type(foreign_slots) is not int or foreign_slots < 0:
            raise ValueError("Expected a nonnegative number of occupied slots")
        capacity = max(0, self._available - foreign_slots)
        if self._distributed is not None:
            self._distributed._set_capacity(capacity, adaptive_maximum=self._available)
            return CapacityDecision(capacity, False)
        with self._lock:
            if capacity < self.governor.capacity:
                self.governor.set_capacity(capacity)
            native_active = False
            if self._apply_native is not None:
                try:
                    self._apply_native(capacity)
                except (WorkerLimitsUnavailable, OSError):
                    pass
                else:
                    native_active = True
            self.governor.set_capacity(capacity)
        return CapacityDecision(capacity, native_active)


class ResourceHost:
    """A local authority for pools and an independent share policy in each direction."""

    def __init__(self, pools, services, *, clock=monotonic):
        self._pools = dict(pools)
        self._services = dict(services)
        if any(not isinstance(pool, ResourcePool) for pool in self._pools.values()):
            raise TypeError("Expected physical resource pools")
        if any(pool not in self._pools for pool in self._services.values()):
            raise ValueError("Each service must name a configured physical pool")
        self._clock = clock
        self._lock = Lock()
        self._offer = self._receive = False
        self._paused_until = None

    def configure_sharing(self, *, offer: bool, receive: bool) -> None:
        """Apply the caller's current decisions for offering and receiving."""
        if type(offer) is not bool or type(receive) is not bool:
            raise ValueError("Expected explicit sharing decisions")
        with self._lock:
            self._offer, self._receive = offer, receive

    def pause_offers(self, seconds: float) -> None:
        """Suspend new offers and deny offered work at its next live check."""
        if type(seconds) not in (int, float) or not isfinite(seconds) or seconds <= 0:
            raise ValueError("Expected a finite positive pause duration")
        with self._lock:
            until = self._clock() + seconds
            if self._paused_until is None or until > self._paused_until:
                self._paused_until = until

    def _accepts(self, source) -> bool:
        if source is self:
            return True
        first, second = sorted((self, source), key=id)
        with first._lock, second._lock:
            return (source._receive and self._offer
                    and (self._paused_until is None or self._clock() >= self._paused_until))

    @contextmanager
    def slot(self, service, attempt_id, *, kind, allowed, source=None, timeout=60, live_route=None):
        """Take a lease at the authority that owns the physical device.

        Local calls may omit source. A broker of remote calls must provide the
        authenticated source authority and still check request authorization.
        """
        if source is None:
            source = self
        if not isinstance(source, ResourceHost):
            raise TypeError("Expected a source resource authority")
        pool = self._pools[self._services[service]]
        if live_route is not None and not callable(live_route):
            raise TypeError("Expected a live route guard")
        if pool._distributed is not None and source is not self and live_route is None:
            raise PermissionError("Distributed offers require a live route guard")

        def route_allowed():
            return self._accepts(source) and (live_route is None or live_route() is True)

        if not route_allowed():
            raise PermissionError("Resource sharing denied")
        with pool.governor.slot(
            attempt_id, kind=kind, allowed=allowed, timeout=timeout,
            live_route=route_allowed,
        ) as lease:
            yield lease
            lease.check()
