"""Hardware-independent callback registration and scheduling."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import IntEnum
from heapq import heappop, heappush
from threading import Lock, local
from typing import Protocol

_DEFAULT_MAX_WORKERS = 4
_execution_context = local()


@dataclass(frozen=True, slots=True)
class FrameData:
    """Caller-supplied metadata for one callback-plan execution."""

    frame_id: int
    timestamp: float


class CallbackPhase(IntEnum):
    """A scope-local phase ordered FIRST, MAIN, then LAST."""

    FIRST = 0
    MAIN = 1
    LAST = 2


class CallbackGraphError(ValueError):
    """Raised when callback dependencies cannot form a valid schedule."""


class _CallbackRegistration(Protocol):
    @property
    def function(self) -> Callable[[FrameData], object]: ...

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

    def __call__(self, frame: FrameData) -> object: ...


@dataclass(eq=False, frozen=True)
class RegisteredCallback[CallbackResult]:
    """A registered frame callback and its scheduling metadata."""

    function: Callable[[FrameData], CallbackResult]
    priority: int
    phase: CallbackPhase
    _scope: CallbackScope = field(repr=False)
    _dependencies: list[object] = field(default_factory=list, repr=False)

    @property
    def dependencies(self) -> tuple[object, ...]:
        """Return the callback's declared dependencies."""
        return tuple(self._dependencies)

    def __call__(self, frame: FrameData) -> CallbackResult:
        """Invoke the underlying callback."""
        return self.function(frame)


@dataclass(frozen=True)
class _CallbackGraphSnapshot:
    callbacks: tuple[_CallbackRegistration, ...]
    dependencies: tuple[tuple[int, ...], ...]
    phases: tuple[tuple[int, ...], ...]


@dataclass(frozen=True)
class CallbackPlan:
    """An immutable callback graph executed with a bounded worker pool."""

    _graph: _CallbackGraphSnapshot = field(repr=False)
    _execution_lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    @property
    def callbacks(self) -> tuple[_CallbackRegistration, ...]:
        """Return callbacks in validated sequential-plan order."""
        return self._graph.callbacks

    def execute(
        self,
        frame: FrameData,
        *,
        max_workers: int = _DEFAULT_MAX_WORKERS,
    ) -> tuple[object, ...]:
        """Execute the graph synchronously and reject an overlapping run."""
        _validate_max_workers(max_workers)
        if not self._execution_lock.acquire(blocking=False):
            raise RuntimeError('parallel callback plan is already executing')

        try:
            return _execute_parallel_graph(self, frame, max_workers)
        finally:
            self._execution_lock.release()

    def is_current_thread_worker(self) -> bool:
        """Return whether the caller is executing a callback from this plan."""
        return getattr(_execution_context, 'plan', None) is self


class CallbackScope:
    """Register and schedule callbacks independently from other scopes."""

    def __init__(self) -> None:
        """Create an empty callback scope."""
        self._registrations: list[_CallbackRegistration] = []

    def register[ResultType](
        self,
        function: Callable[[FrameData], ResultType],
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
    ) -> Callable[[Callable[[FrameData], ResultType]], RegisteredCallback[ResultType]]:
        """Return a decorator that replaces a function with its callable registration handle."""
        dependencies = _dependency_items(after)

        def decorate(
            function: Callable[[FrameData], ResultType],
        ) -> RegisteredCallback[ResultType]:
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
        """Validate registrations and build a reusable callback plan."""
        return CallbackPlan(self._validated_graph_snapshot())

    def _validated_graph_snapshot(self) -> _CallbackGraphSnapshot:
        registration_order = {
            registration: index for index, registration in enumerate(self._registrations)
        }
        dependencies = self._validated_dependencies()
        callbacks = tuple(
            callback
            for phase in CallbackPhase
            for callback in self._schedule_phase(phase, dependencies, registration_order)
        )
        callback_indices = {callback: index for index, callback in enumerate(callbacks)}
        dependency_indices = tuple(
            tuple(callback_indices[dependency] for dependency in dependencies[callback])
            for callback in callbacks
        )
        phases = tuple(
            tuple(index for index, callback in enumerate(callbacks) if callback.phase is phase)
            for phase in CallbackPhase
        )
        return _CallbackGraphSnapshot(callbacks, dependency_indices, phases)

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


def _validate_max_workers(max_workers: int) -> None:
    if isinstance(max_workers, bool) or not isinstance(max_workers, int):
        raise TypeError('max_workers must be an integer')
    if max_workers < 1:
        raise ValueError('max_workers must be greater than zero')


def _execute_parallel_graph(
    plan: CallbackPlan,
    frame: FrameData,
    max_workers: int,
) -> tuple[object, ...]:
    graph = plan._graph
    results: list[object] = [None] * len(graph.callbacks)
    with ThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix='carla-callback',
    ) as executor:
        for phase in graph.phases:
            _execute_phase(plan, frame, phase, results, executor, max_workers)
    return tuple(results)


def _execute_phase(
    plan: CallbackPlan,
    frame: FrameData,
    phase: tuple[int, ...],
    results: list[object],
    executor: ThreadPoolExecutor,
    max_workers: int,
) -> None:
    graph = plan._graph
    remaining, dependents, ready = _prepare_phase(graph, phase)
    active: dict[Future[object], int] = {}
    completed = 0
    while completed < len(phase):
        _submit_ready(plan, frame, ready, active, executor, max_workers)
        if not active:
            raise CallbackGraphError('callback graph could not make progress')

        done, _ = wait(active, return_when=FIRST_COMPLETED)
        completed, failure = _process_completed(
            graph,
            done,
            active,
            results,
            remaining,
            dependents,
            ready,
            completed,
        )
        if failure is not None:
            _drain_active(active)
            raise failure


def _prepare_phase(
    graph: _CallbackGraphSnapshot,
    phase: tuple[int, ...],
) -> tuple[dict[int, int], dict[int, list[int]], list[tuple[int, int]]]:
    phase_set = set(phase)
    remaining = {
        index: sum(dependency in phase_set for dependency in graph.dependencies[index])
        for index in phase
    }
    dependents: dict[int, list[int]] = {index: [] for index in phase}
    for index in phase:
        for dependency in graph.dependencies[index]:
            if dependency in phase_set:
                dependents[dependency].append(index)

    ready: list[tuple[int, int]] = []
    for index in phase:
        if remaining[index] == 0:
            heappush(ready, (-graph.callbacks[index].priority, index))
    return remaining, dependents, ready


def _submit_ready(
    plan: CallbackPlan,
    frame: FrameData,
    ready: list[tuple[int, int]],
    active: dict[Future[object], int],
    executor: ThreadPoolExecutor,
    max_workers: int,
) -> None:
    while ready and len(active) < max_workers:
        _, index = heappop(ready)
        active[executor.submit(_invoke_callback, plan, plan._graph.callbacks[index], frame)] = index


def _invoke_callback(
    plan: CallbackPlan,
    callback: _CallbackRegistration,
    frame: FrameData,
) -> object:
    previous = getattr(_execution_context, 'plan', None)
    _execution_context.plan = plan
    try:
        return callback(frame)
    finally:
        if previous is None:
            del _execution_context.plan
        else:
            _execution_context.plan = previous


def _process_completed(
    graph: _CallbackGraphSnapshot,
    done: set[Future[object]],
    active: dict[Future[object], int],
    results: list[object],
    remaining: dict[int, int],
    dependents: dict[int, list[int]],
    ready: list[tuple[int, int]],
    completed: int,
) -> tuple[int, BaseException | None]:
    failure: BaseException | None = None
    for future in done:
        index = active.pop(future)
        try:
            results[index] = future.result()
        except BaseException as exception:
            if failure is None:
                failure = exception
        else:
            completed += 1
            _release_dependents(graph, index, remaining, dependents, ready)
    return completed, failure


def _release_dependents(
    graph: _CallbackGraphSnapshot,
    index: int,
    remaining: dict[int, int],
    dependents: dict[int, list[int]],
    ready: list[tuple[int, int]],
) -> None:
    for dependent in dependents[index]:
        remaining[dependent] -= 1
        if remaining[dependent] == 0:
            heappush(ready, (-graph.callbacks[dependent].priority, dependent))


def _drain_active(active: dict[Future[object], int]) -> None:
    if not active:
        return
    for future in active:
        future.cancel()
    wait(active)
