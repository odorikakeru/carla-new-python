"""Hardware-independent callback registration and scheduling."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import IntEnum
from heapq import heappop, heappush
from typing import Protocol


class CallbackPhase(IntEnum):
    """A scope-local phase ordered FIRST, MAIN, then LAST."""

    FIRST = 0
    MAIN = 1
    LAST = 2


class CallbackGraphError(ValueError):
    """Raised when callback dependencies cannot form a valid schedule."""


class _CallbackRegistration(Protocol):
    @property
    def function(self) -> Callable[[], object]: ...

    @property
    def priority(self) -> int: ...

    @property
    def phase(self) -> CallbackPhase: ...

    @property
    def _scope(self) -> CallbackScope: ...

    @property
    def _dependencies(self) -> list[object]: ...

    @property
    def dependencies(self) -> tuple[object, ...]: ...

    def __call__(self) -> object: ...


@dataclass(eq=False, frozen=True)
class RegisteredCallback[CallbackResult]:
    """A registered zero-argument callback and its scheduling metadata."""

    function: Callable[[], CallbackResult]
    priority: int
    phase: CallbackPhase
    _scope: CallbackScope = field(repr=False)
    _dependencies: list[object] = field(default_factory=list, repr=False)

    @property
    def dependencies(self) -> tuple[object, ...]:
        """Return the callback's declared dependencies."""
        return tuple(self._dependencies)

    def __call__(self) -> CallbackResult:
        """Invoke the underlying callback."""
        return self.function()


@dataclass(frozen=True)
class CallbackPlan:
    """An immutable sequential order, not a frozen dependency graph."""

    callbacks: tuple[_CallbackRegistration, ...]

    def execute(self) -> tuple[object, ...]:
        """Execute callbacks in plan order and return their results."""
        return tuple(callback() for callback in self.callbacks)


class CallbackScope:
    """Register and schedule callbacks independently from other scopes."""

    def __init__(self) -> None:
        """Create an empty callback scope."""
        self._registrations: list[_CallbackRegistration] = []

    def register[ResultType](
        self,
        function: Callable[[], ResultType],
        *,
        priority: int = 0,
        phase: CallbackPhase = CallbackPhase.MAIN,
        after: _CallbackRegistration | Iterable[_CallbackRegistration] | None = None,
    ) -> RegisteredCallback[ResultType]:
        """Register a callback directly and return its dependency handle."""
        if not callable(function):
            raise TypeError('callback must be callable')
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise TypeError('priority must be an integer')
        if not isinstance(phase, CallbackPhase):
            raise TypeError('phase must be a CallbackPhase')

        registration = RegisteredCallback(function, priority, phase, self)
        registration._dependencies.extend(_dependency_items(after))
        self._registrations.append(registration)
        return registration

    def callback[ResultType](
        self,
        *,
        priority: int = 0,
        phase: CallbackPhase = CallbackPhase.MAIN,
        after: _CallbackRegistration | Iterable[_CallbackRegistration] | None = None,
    ) -> Callable[[Callable[[], ResultType]], RegisteredCallback[ResultType]]:
        """Return a decorator that replaces a function with its callable registration handle."""
        dependencies = _dependency_items(after)

        def decorate(function: Callable[[], ResultType]) -> RegisteredCallback[ResultType]:
            return self.register(function, priority=priority, phase=phase, after=dependencies)

        return decorate

    def add_dependency(
        self,
        callback: _CallbackRegistration,
        *,
        after: _CallbackRegistration | Iterable[_CallbackRegistration],
    ) -> None:
        """Add dependencies after registration, including forward references."""
        if not self._contains(callback):
            raise ValueError('callback is not registered in this scope')
        callback._dependencies.extend(_dependency_items(after))

    def build_schedule(self) -> CallbackPlan:
        """Validate registrations and build a deterministic sequential plan."""
        registration_order = {
            registration: index for index, registration in enumerate(self._registrations)
        }
        dependencies = self._validated_dependencies()
        ordered = tuple(
            callback
            for phase in CallbackPhase
            for callback in self._schedule_phase(phase, dependencies, registration_order)
        )
        return CallbackPlan(ordered)

    def _validated_dependencies(
        self,
    ) -> dict[_CallbackRegistration, tuple[_CallbackRegistration, ...]]:
        dependencies: dict[_CallbackRegistration, tuple[_CallbackRegistration, ...]] = {}
        for registration in self._registrations:
            resolved: list[_CallbackRegistration] = []
            for dependency in registration.dependencies:
                if not isinstance(dependency, RegisteredCallback):
                    raise CallbackGraphError(
                        f'{registration.function!r} has an unknown or unregistered dependency'
                    )
                if dependency._scope is not self:
                    raise CallbackGraphError(
                        f'{registration.function!r} depends on a callback from another scope'
                    )
                if not self._contains(dependency):
                    raise CallbackGraphError(
                        f'{registration.function!r} depends on an unregistered callback'
                    )
                if dependency.phase > registration.phase:
                    raise CallbackGraphError(
                        f'{registration.function!r} depends on a callback in a later phase'
                    )
                if not any(existing is dependency for existing in resolved):
                    resolved.append(dependency)
            dependencies[registration] = tuple(resolved)
        return dependencies

    def _schedule_phase(
        self,
        phase: CallbackPhase,
        dependencies: dict[_CallbackRegistration, tuple[_CallbackRegistration, ...]],
        registration_order: dict[_CallbackRegistration, int],
    ) -> tuple[_CallbackRegistration, ...]:
        phase_callbacks = [callback for callback in self._registrations if callback.phase is phase]
        phase_set = set(phase_callbacks)
        remaining = {
            callback: sum(dependency in phase_set for dependency in dependencies[callback])
            for callback in phase_callbacks
        }
        dependents: dict[_CallbackRegistration, list[_CallbackRegistration]] = {
            callback: [] for callback in phase_callbacks
        }
        for callback in phase_callbacks:
            for dependency in dependencies[callback]:
                if dependency in phase_set:
                    dependents[dependency].append(callback)

        ready: list[tuple[int, int, _CallbackRegistration]] = []
        for callback in phase_callbacks:
            if remaining[callback] == 0:
                heappush(ready, (-callback.priority, registration_order[callback], callback))

        ordered: list[_CallbackRegistration] = []
        while ready:
            _, _, callback = heappop(ready)
            ordered.append(callback)
            for dependent in dependents[callback]:
                remaining[dependent] -= 1
                if remaining[dependent] == 0:
                    heappush(
                        ready,
                        (-dependent.priority, registration_order[dependent], dependent),
                    )

        if len(ordered) != len(phase_callbacks):
            raise CallbackGraphError(f'circular callback dependency detected in {phase.name} phase')
        return tuple(ordered)

    def _contains(self, callback: _CallbackRegistration) -> bool:
        return any(registration is callback for registration in self._registrations)


def _dependency_items(after: object) -> tuple[_CallbackRegistration, ...]:
    if after is None:
        return ()
    if isinstance(after, RegisteredCallback):
        return (after,)
    if isinstance(after, (str, bytes, bytearray)):
        raise TypeError('after must be a registration handle or an iterable of handles')

    if not isinstance(after, Iterable):
        raise TypeError(
            'after must be a registration handle or an iterable of registration handles'
        )
    items = tuple(after)

    for index, item in enumerate(items):
        if not isinstance(item, RegisteredCallback):
            raise TypeError(
                'after must contain only registration handles; '
                f'item {index} has type {type(item).__name__}'
            )
    return items
