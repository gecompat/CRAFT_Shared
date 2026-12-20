"""Explicit step routes and an in-memory credential boundary for synthetic runs."""

from dataclasses import dataclass
from threading import Lock
from typing import Callable, Mapping


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("Invalid identifier")


def _tokens(value: int) -> None:
    if type(value) is not int or value < 1:
        raise ValueError("Expected a positive token limit")


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    relay: str | None = None

    def __post_init__(self):
        _identifier(self.provider)
        _identifier(self.model)
        if self.relay is not None:
            _identifier(self.relay)


@dataclass(frozen=True)
class Limits:
    routes: frozenset[Route]
    max_tokens: int
    trusted_relays: frozenset[str] = frozenset()

    def __post_init__(self):
        _tokens(self.max_tokens)
        object.__setattr__(self, "routes", frozenset(self.routes))
        if not all(isinstance(route, Route) for route in self.routes):
            raise TypeError("Expected routes")
        if isinstance(self.trusted_relays, str):
            raise TypeError("Expected a collection of relay identifiers")
        object.__setattr__(self, "trusted_relays", frozenset(self.trusted_relays))
        for relay in self.trusted_relays:
            _identifier(relay)


@dataclass(frozen=True)
class Step:
    primary: Route
    max_tokens: int
    fallback: Route | None = None

    def __post_init__(self):
        _tokens(self.max_tokens)
        if not isinstance(self.primary, Route):
            raise TypeError("Expected a primary route")
        if self.fallback is not None and not isinstance(self.fallback, Route):
            raise TypeError("Expected a fallback route")


@dataclass(frozen=True)
class Selection:
    route: Route
    max_tokens: int


class Policy:
    """Enforce the processing and delivery limits supplied for this specific call."""

    def __init__(self, steps: Mapping[str, Step]):
        self._steps = dict(steps)
        for name, step in self._steps.items():
            _identifier(name)
            if not isinstance(step, Step):
                raise TypeError("Expected a step configuration")

    def resolve(self, name: str, *mandatory_limits: Limits,
                fallback: bool = False) -> Selection:
        if type(fallback) is not bool:
            raise TypeError("Fallback must be explicit")
        step = self._steps.get(name)
        if step is None or not mandatory_limits:
            raise PermissionError("Missing step or limits")
        route = step.fallback if fallback else step.primary
        if route is None:
            raise PermissionError("No fallback configured")
        tokens = step.max_tokens
        for limits in mandatory_limits:
            if not isinstance(limits, Limits) or route not in limits.routes:
                raise PermissionError("Route denied")
            if route.relay is not None and route.relay not in limits.trusted_relays:
                raise PermissionError("Relay denied")
            tokens = min(tokens, limits.max_tokens)
        return Selection(route, tokens)


class CredentialStore:
    """Single synthetic credential, with a trusted adapter fixed at construction.

    The adapter handles key material privately. Callers supply only a request.
    Each public operation has one admission decision. An admitted operation
    retains that decision while its adapter runs. A rotation must still validate
    the candidate and cannot overwrite a concurrent rotation. This in-memory
    fixture provides no durable storage.
    """

    def __init__(self, initial: bytes, *, allowed: Callable[[str, str], bool],
                 adapter: Callable[[bytes, bytes], bytes]):
        if not isinstance(initial, bytes) or not initial:
            raise ValueError("Expected a credential")
        if not callable(allowed) or not callable(adapter):
            raise TypeError("Expected a guard and an adapter")
        self._allowed = allowed
        self._adapter = adapter
        self._lock = Lock()
        self._state = (1, initial)

    @property
    def version(self) -> int:
        with self._lock:
            return self._state[0]

    def _require(self, actor: str, action: str) -> None:
        _identifier(actor)
        if self._allowed(actor, action) is not True:
            raise PermissionError("Credential access denied")

    def use(self, actor: str, request: bytes) -> bytes:
        self._require(actor, "use")
        with self._lock:
            key = self._state[1]
        return self._adapter(key, request)

    def reveal(self, actor: str) -> bytes:
        self._require(actor, "reveal")
        with self._lock:
            return self._state[1]

    def rotate(self, actor: str, candidate: bytes, *,
               validate: Callable[[bytes], bool]) -> int:
        self._require(actor, "rotate")
        if not isinstance(candidate, bytes) or not candidate:
            raise ValueError("Expected a candidate credential")
        version = self.version
        if validate(candidate) is not True:
            raise ValueError("Candidate rejected")
        with self._lock:
            if self._state[0] != version:
                raise RuntimeError("Credential changed during validation")
            self._state = (version + 1, candidate)
            return self._state[0]
