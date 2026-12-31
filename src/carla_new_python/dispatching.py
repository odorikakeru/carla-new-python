"""Hardware-independent dispatch of frames to callback plans."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum, auto
from threading import Condition, Event, Thread, current_thread
from types import MappingProxyType

from .scheduling import CallbackPlan, FrameData, _validate_max_workers

_DEFAULT_MAX_WORKERS = 4


@dataclass(frozen=True, slots=True)
class ScopeDispatchDiagnostics:
    """A read-only snapshot of one scope's dispatch state."""

    queue_depth: int
    accepted: int
    completed: int
    failed: int


class FrameDispatchFailure(Exception):
    """An exception raised for one frame that failed in a scope."""

    def __init__(
        self,
        scope: str,
        frame: FrameData,
        original_exception: BaseException,
        *,
        delivery_id: int | None = None,
    ) -> None:
        """Describe a background plan execution failure."""
        super().__init__(f'frame {frame.frame_id} failed in scope {scope!r}')
        self.scope = scope
        self.frame = frame
        self.delivery_id = delivery_id
        self.original_exception = original_exception
        self.__cause__ = original_exception


class FrameDispatchError(ExceptionGroup):
    """Errors observed while draining dispatched frames."""


class FrameDispatcherClosed(RuntimeError):
    """Raised when an admission cannot complete after shutdown begins."""

    def __init__(
        self,
        message: str,
        *,
        delivery_id: int,
        frame: FrameData,
        failed_scope: str,
        accepted_receipts: tuple[FrameDispatchReceipt, ...],
    ) -> None:
        """Describe a closed submission and expose every completed admission."""
        super().__init__(message)
        self.delivery_id = delivery_id
        self.frame = frame
        self.failed_scope = failed_scope
        self.accepted_receipts = accepted_receipts


class FrameDispatchReceipt:
    """A thread-safe completion receipt for one admitted scope delivery."""

    def __init__(self, delivery_id: int, scope: str, frame: FrameData) -> None:
        """Identify a scope delivery before its asynchronous completion."""
        self.delivery_id = delivery_id
        self.scope = scope
        self.frame = frame
        self._completed = Event()
        self._failure: FrameDispatchFailure | None = None

    @property
    def completed(self) -> bool:
        """Return whether scope execution has finished."""
        return self._completed.is_set()

    @property
    def succeeded(self) -> bool:
        """Return whether execution has completed successfully."""
        return self.completed and self._failure is None

    @property
    def failed(self) -> bool:
        """Return whether execution completed with a failure."""
        return self.completed and self._failure is not None

    @property
    def failure(self) -> FrameDispatchFailure | None:
        """Return the attributed failure after completion, if any."""
        if not self.completed:
            return None
        return self._failure

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for completion and return whether it finished."""
        return self._completed.wait(timeout)

    def result(self) -> None:
        """Wait for completion and raise the delivery failure if one occurred."""
        self._completed.wait()
        if self._failure is not None:
            raise self._failure

    def _complete(self) -> None:
        self._completed.set()

    def _complete_with_failure(self, failure: FrameDispatchFailure) -> None:
        self._failure = failure
        self._completed.set()


@dataclass(frozen=True, slots=True)
class FrameDispatchSubmission:
    """One frame delivery and the receipts admitted for it."""

    delivery_id: int
    frame: FrameData
    receipts: tuple[FrameDispatchReceipt, ...]


class _DispatcherState(Enum):
    NEW = auto()
    RUNNING = auto()
    CLOSING = auto()
    CLOSED = auto()


@dataclass(slots=True)
class _ScopeRuntime:
    plan: CallbackPlan
    queue: deque[_DispatchedFrame]
    accepted: int = 0
    completed: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class _DispatchedFrame:
    frame: FrameData
    receipt: FrameDispatchReceipt


class FrameDispatcher:
    """Route frames through independent, lossless per-scope queues."""

    def __init__(
        self,
        plans: Mapping[str, CallbackPlan],
        *,
        queue_capacity: int,
        max_workers: int = _DEFAULT_MAX_WORKERS,
    ) -> None:
        """Create a stopped dispatcher with a bounded queue for each plan."""
        if not plans:
            raise ValueError('at least one scope plan is required')
        if isinstance(queue_capacity, bool) or not isinstance(queue_capacity, int):
            raise TypeError('queue_capacity must be an integer')
        if queue_capacity < 1:
            raise ValueError('queue_capacity must be greater than zero')
        _validate_max_workers(max_workers)

        seen_names: set[str] = set()
        seen_plans: set[int] = set()
        runtimes: dict[str, _ScopeRuntime] = {}
        for name, plan in plans.items():
            if not isinstance(name, str):
                raise TypeError('scope names must be strings')
            if not name:
                raise ValueError('scope names must not be empty')
            if name in seen_names:
                raise ValueError(f'duplicate scope name {name!r}')
            if not isinstance(plan, CallbackPlan):
                raise TypeError('scope values must be CallbackPlan instances')
            if id(plan) in seen_plans:
                raise ValueError('each scope must have a distinct CallbackPlan')
            seen_names.add(name)
            seen_plans.add(id(plan))
            runtimes[name] = _ScopeRuntime(plan, deque())

        self._scopes = runtimes
        self._scope_names = tuple(runtimes)
        self._queue_capacity = queue_capacity
        self._max_workers = max_workers
        self._condition = Condition()
        self._state = _DispatcherState.NEW
        self._threads: tuple[Thread, ...] = ()
        self._failures: list[FrameDispatchFailure] = []
        self._next_delivery_id = 0

    @property
    def scope_names(self) -> tuple[str, ...]:
        """Return configured scope names in mapping insertion order."""
        return self._scope_names

    @property
    def diagnostics(self) -> Mapping[str, ScopeDispatchDiagnostics]:
        """Return a read-only snapshot of per-scope counters and queue depth."""
        with self._condition:
            snapshots = {
                name: ScopeDispatchDiagnostics(
                    queue_depth=len(runtime.queue),
                    accepted=runtime.accepted,
                    completed=runtime.completed,
                    failed=runtime.failed,
                )
                for name, runtime in self._scopes.items()
            }
        return MappingProxyType(snapshots)

    @property
    def failures(self) -> tuple[FrameDispatchFailure, ...]:
        """Return failures observed by background scope workers."""
        with self._condition:
            return tuple(self._failures)

    def start(self) -> None:
        """Start one frame worker per scope."""
        attempted: list[Thread] = []
        startup_exception: BaseException | None = None
        with self._condition:
            if self._state is not _DispatcherState.NEW:
                raise RuntimeError('frame dispatcher cannot be started more than once')

            try:
                for name, runtime in self._scopes.items():
                    thread = Thread(
                        target=self._run_scope,
                        args=(name, runtime),
                        name=f'carla-frame-{name}',
                    )
                    attempted.append(thread)
                    thread.start()
            except BaseException as exception:
                self._state = _DispatcherState.CLOSING
                self._threads = tuple(attempted)
                self._condition.notify_all()
                startup_exception = exception
            else:
                self._threads = tuple(attempted)
                self._state = _DispatcherState.RUNNING
                self._condition.notify_all()

        if startup_exception is not None:
            interruption = self._join_workers()
            if interruption is not None:
                raise BaseExceptionGroup(
                    'frame dispatcher startup and cleanup were interrupted',
                    [startup_exception, interruption],
                )
            raise RuntimeError('frame dispatcher failed to start') from startup_exception

    def submit(
        self,
        frame: FrameData,
        *,
        scopes: Iterable[str] | None = None,
    ) -> FrameDispatchSubmission:
        """Admit one frame to selected scopes, blocking when a scope queue is full."""
        if not isinstance(frame, FrameData):
            raise TypeError('frame must be a FrameData instance')
        selected = self._selected_scopes(scopes)
        accepted: list[FrameDispatchReceipt] = []
        with self._condition:
            self._next_delivery_id += 1
            delivery_id = self._next_delivery_id
        for name in selected:
            runtime = self._scopes[name]
            with self._condition:
                while (
                    len(runtime.queue) >= self._queue_capacity
                    and self._state is _DispatcherState.RUNNING
                ):
                    self._condition.wait()
                if self._state is not _DispatcherState.RUNNING:
                    raise FrameDispatcherClosed(
                        f'frame dispatcher is not accepting frames for scope {name!r}',
                        delivery_id=delivery_id,
                        frame=frame,
                        failed_scope=name,
                        accepted_receipts=tuple(accepted),
                    )
                receipt = FrameDispatchReceipt(delivery_id, name, frame)
                runtime.queue.append(_DispatchedFrame(frame, receipt))
                accepted.append(receipt)
                runtime.accepted += 1
                self._condition.notify_all()
        return FrameDispatchSubmission(delivery_id, frame, tuple(accepted))

    def shutdown(self) -> None:
        """Stop admission, drain all accepted frames, and report background failures."""
        owns_shutdown = self._begin_shutdown()
        interruption = self._join_workers() if owns_shutdown else None
        self._raise_shutdown_result(interruption)

    def is_current_thread_worker(self) -> bool:
        """Return whether the caller is executing this dispatcher's owned work."""
        with self._condition:
            if any(thread is current_thread() for thread in self._threads):
                return True
        return any(runtime.plan.is_current_thread_worker() for runtime in self._scopes.values())

    def _begin_shutdown(self) -> bool:
        if self.is_current_thread_worker():
            raise RuntimeError('frame dispatcher cannot shut down from its own worker')
        with self._condition:
            if self._state in (_DispatcherState.NEW, _DispatcherState.CLOSED):
                self._state = _DispatcherState.CLOSED
                self._condition.notify_all()
                owns_shutdown = False
            elif self._state is _DispatcherState.CLOSING:
                while self._state is _DispatcherState.CLOSING:
                    self._condition.wait()
                owns_shutdown = False
            else:
                self._state = _DispatcherState.CLOSING
                self._condition.notify_all()
                owns_shutdown = True
        return owns_shutdown

    def _join_workers(self) -> BaseException | None:
        interruption: BaseException | None = None
        for thread in self._threads:
            if thread.ident is None:
                continue
            needs_join = True
            while needs_join or thread.is_alive():
                try:
                    thread.join()
                except BaseException as exception:
                    if interruption is None:
                        interruption = exception
                else:
                    needs_join = False
        with self._condition:
            self._state = _DispatcherState.CLOSED
            self._condition.notify_all()
        return interruption

    def _raise_shutdown_result(self, interruption: BaseException | None) -> None:
        failures = self.failures
        if interruption is not None:
            if failures:
                raise BaseExceptionGroup(
                    'dispatcher shutdown was interrupted after frame failures',
                    [
                        interruption,
                        FrameDispatchError(
                            'one or more dispatched frames failed',
                            failures,
                        ),
                    ],
                )
            raise interruption
        if failures:
            raise FrameDispatchError('one or more dispatched frames failed', failures)

    def _selected_scopes(self, scopes: Iterable[str] | None) -> tuple[str, ...]:
        selected = self._scope_names if scopes is None else tuple(scopes)
        if not selected:
            raise ValueError('at least one scope must be selected')
        seen: set[str] = set()
        for name in selected:
            if not isinstance(name, str):
                raise TypeError('scope names must be strings')
            if name not in self._scopes:
                raise KeyError(name)
            if name in seen:
                raise ValueError(f'duplicate scope selection {name!r}')
            seen.add(name)
        return selected

    def _run_scope(self, name: str, runtime: _ScopeRuntime) -> None:
        while True:
            with self._condition:
                while not runtime.queue and self._state not in (
                    _DispatcherState.CLOSING,
                    _DispatcherState.CLOSED,
                ):
                    self._condition.wait()
                if not runtime.queue:
                    return
                dispatched = runtime.queue.popleft()
                self._condition.notify_all()

            try:
                runtime.plan.execute(dispatched.frame, max_workers=self._max_workers)
            except BaseException as exception:
                failure = FrameDispatchFailure(
                    name,
                    dispatched.frame,
                    exception,
                    delivery_id=dispatched.receipt.delivery_id,
                )
                with self._condition:
                    runtime.failed += 1
                    self._failures.append(failure)
                dispatched.receipt._complete_with_failure(failure)
            else:
                with self._condition:
                    runtime.completed += 1
                dispatched.receipt._complete()
