"""Hardware-independent callback registration and scheduling."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import IntEnum
from heapq import heappop, heappush
from typing import TypeVar

_Result = TypeVar('_Result', covariant=True)


class CallbackPhase(IntEnum):
    """A scope-local phase ordered FIRST, MAIN, then LAST."""

    FIRST = 0
    MAIN = 1
    LAST = 2


class CallbackGraphError(ValueError):
    """Raised when callback dependencies cannot form a valid schedule."""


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
    """An immutable, validated callback order that executes sequentially."""

    callbacks: tuple[RegisteredCallback[object], ...]

    def execute(self) -> tuple[object, ...]:
        """Execute callbacks in plan order and return their results."""
        return tuple(callback() for callback in self.callbacks)


class CallbackScope:
    """Register and schedule callbacks independently from other scopes."""

    def __init__(self) -> None:
        """Create an empty callback scope."""
        self._registrations: list[RegisteredCallback[object]] = []

    def register(
        self,
        function: Callable[[], _Result],
        *,
        priority: int = 0,
        phase: CallbackPhase = CallbackPhase.MAIN,
        after: RegisteredCallback[object] | Iterable[RegisteredCallback[object]] | None = None,
    ) -> RegisteredCallback[_Result]:
        """Register a callback directly and return its dependency handle."""
        if not callable(function):
            raise TypeError('callback must be callable')
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise TypeError('priority must be an integer')
        if not isinstance(phase, CallbackPhase):
            raise TypeError('phase must be a CallbackPhase')
        if any(registration.function is function for registration in self._registrations):
            raise ValueError('callback is already registered in this scope')

        registration = RegisteredCallback(function, priority, phase, self)
        registration._dependencies.extend(_dependency_items(after))
        self._registrations.append(registration)
        return registration

    def callback(
        self,
        *,
        priority: int = 0,
        phase: CallbackPhase = CallbackPhase.MAIN,
        after: RegisteredCallback[object] | Iterable[RegisteredCallback[object]] | None = None,
    ) -> Callable[[Callable[[], _Result]], RegisteredCallback[_Result]]:
        """Return a decorator that registers its callback in this scope."""

        def decorate(function: Callable[[], _Result]) -> RegisteredCallback[_Result]:
            return self.register(function, priority=priority, phase=phase, after=after)

        return decorate

    def add_dependency(
        self,
        callback: RegisteredCallback[object],
        *,
        after: RegisteredCallback[object] | Iterable[RegisteredCallback[object]],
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
    ) -> dict[RegisteredCallback[object], tuple[RegisteredCallback[object], ...]]:
        dependencies: dict[RegisteredCallback[object], tuple[RegisteredCallback[object], ...]] = {}
        for registration in self._registrations:
            resolved: list[RegisteredCallback[object]] = []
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
        dependencies: dict[RegisteredCallback[object], tuple[RegisteredCallback[object], ...]],
        registration_order: dict[RegisteredCallback[object], int],
    ) -> tuple[RegisteredCallback[object], ...]:
        phase_callbacks = [callback for callback in self._registrations if callback.phase is phase]
        phase_set = set(phase_callbacks)
        remaining = {
            callback: sum(dependency in phase_set for dependency in dependencies[callback])
            for callback in phase_callbacks
        }
        dependents: dict[RegisteredCallback[object], list[RegisteredCallback[object]]] = {
            callback: [] for callback in phase_callbacks
        }
        for callback in phase_callbacks:
            for dependency in dependencies[callback]:
                if dependency in phase_set:
                    dependents[dependency].append(callback)

        ready: list[tuple[int, int, RegisteredCallback[object]]] = []
        for callback in phase_callbacks:
            if remaining[callback] == 0:
                heappush(ready, (-callback.priority, registration_order[callback], callback))

        ordered: list[RegisteredCallback[object]] = []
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

    def _contains(self, callback: RegisteredCallback[object]) -> bool:
        return any(registration is callback for registration in self._registrations)


def _dependency_items(after: object) -> tuple[object, ...]:
    if after is None:
        return ()
    if isinstance(after, RegisteredCallback):
        return (after,)
    if isinstance(after, Iterable):
        return tuple(after)
    return (after,)
