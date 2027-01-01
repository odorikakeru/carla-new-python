"""Composition of frame dispatch and controller execution runtimes."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum, auto
from threading import Condition, Event, Lock, Thread, current_thread
from types import MappingProxyType
from typing import Literal

from .dispatching import (
    FrameDispatcher,
    FrameDispatcherClosed,
    FrameDispatchReceipt,
    FrameDispatchSubmission,
)
from .proposals import ControllerRuntime
from .scheduling import FrameData

_DEFAULT_DELIVERY_CAPACITY = 16
_NO_RESULT = object()


class FrameOrchestratorClosed(RuntimeError):
    """Raised when the orchestrator is not accepting new deliveries."""

    def __init__(
        self,
        message: str,
        *,
        delivery: FrameOrchestrationDelivery | None = None,
    ) -> None:
        """Optionally expose the partially admitted delivery."""
        super().__init__(message)
        self.delivery = delivery


class FrameOrchestrationFailure(Exception):
    """A prerequisite or controller failure for one orchestration delivery."""

    def __init__(
        self,
        *,
        controller: str,
        delivery_id: int,
        frame: FrameData,
        stage: Literal['admission', 'prerequisite', 'controller'],
        prerequisite_scope: str | None,
        original_exception: BaseException,
    ) -> None:
        """Describe a failure without replacing its original cause."""
        location = f' in scope {prerequisite_scope!r}' if prerequisite_scope is not None else ''
        super().__init__(
            f'controller {controller!r} delivery {delivery_id} failed during {stage}{location}'
        )
        self.controller = controller
        self.delivery_id = delivery_id
        self.frame = frame
        self.stage = stage
        self.prerequisite_scope = prerequisite_scope
        self.original_exception = original_exception
        self.__cause__ = original_exception


class FrameOrchestrationError(ExceptionGroup):
    """Failures observed while draining an orchestration runtime."""


class ControllerExecutionReceipt[ControllerResult]:
    """A thread-safe receipt for one controller's delivery outcome."""

    def __init__(
        self,
        controller: str,
        delivery_id: int,
        frame: FrameData,
        prerequisite_scopes: tuple[str, ...],
    ) -> None:
        """Identify one controller execution before it becomes ready."""
        self.controller = controller
        self.delivery_id = delivery_id
        self.frame = frame
        self.prerequisite_scopes = prerequisite_scopes
        self._completed = Event()
        self._result: ControllerResult | object = _NO_RESULT
        self._failure: FrameOrchestrationFailure | None = None

    @property
    def completed(self) -> bool:
        """Return whether the controller ran or its prerequisites failed."""
        return self._completed.is_set()

    @property
    def succeeded(self) -> bool:
        """Return whether the controller completed successfully."""
        return self.completed and self._failure is None

    @property
    def failed(self) -> bool:
        """Return whether the controller was not executed successfully."""
        return self.completed and self._failure is not None

    @property
    def failure(self) -> FrameOrchestrationFailure | None:
        """Return the controller or prerequisite failure after completion."""
        if not self.completed:
            return None
        return self._failure

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for completion and return whether it finished."""
        return self._completed.wait(timeout)

    def result(self) -> ControllerResult:
        """Wait for completion and return the controller result."""
        self._completed.wait()
        if self._failure is not None:
            raise self._failure
        if self._result is _NO_RESULT:
            raise RuntimeError('controller receipt completed without a result')
        return self._result

    def _complete(self, result: ControllerResult) -> None:
        self._result = result
        self._completed.set()

    def _complete_with_failure(self, failure: FrameOrchestrationFailure) -> None:
        self._failure = failure
        self._completed.set()


@dataclass(frozen=True, slots=True)
class FrameOrchestrationDelivery:
    """The dispatcher and controller receipts for one admitted delivery."""

    delivery_id: int
    frame: FrameData
    dispatch_receipts: Mapping[str, FrameDispatchReceipt]
    controller_receipts: Mapping[str, ControllerExecutionReceipt[object]]


class _OrchestratorState(Enum):
    NEW = auto()
    STARTING = auto()
    RUNNING = auto()
    CLOSING = auto()
    CLOSED = auto()


@dataclass(frozen=True, slots=True)
class _ControllerRegistration:
    name: str
    runtime: ControllerRuntime[object]
    prerequisites: tuple[str, ...]


@dataclass(slots=True)
class _DeliveryProgress:
    remaining: int


@dataclass(slots=True)
class _ControllerTask:
    controller: _ControllerRegistration
    receipt: ControllerExecutionReceipt[object]
    scope_receipts: Mapping[str, FrameDispatchReceipt]
    admission_failure: FrameDispatcherClosed | None
    progress: _DeliveryProgress
    enqueued: bool = False


class _ControllerWorker:
    def __init__(
        self,
        owner: FrameOrchestrator,
        registration: _ControllerRegistration,
    ) -> None:
        self._owner = owner
        self._registration = registration
        self._condition = Condition()
        self._tasks: deque[_ControllerTask] = deque()
        self._closed = False
        self._thread = Thread(
            target=self._run,
            name=f'carla-orchestrator-{registration.name}',
        )

    @property
    def thread(self) -> Thread:
        """Return the worker thread for lifecycle accounting."""
        return self._thread

    def start(self) -> None:
        """Start this controller worker."""
        self._thread.start()

    def submit(self, task: _ControllerTask) -> None:
        """Append one ordered controller task."""
        with self._condition:
            if self._closed:
                raise RuntimeError('controller worker is closed')
            self._tasks.append(task)
            task.enqueued = True
            self._condition.notify()

    def close(self) -> None:
        """Reject controller tasks and drain accepted tasks."""
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def is_current_thread_worker(self) -> bool:
        """Return whether the caller is this controller worker."""
        return self._thread is current_thread()

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._tasks and not self._closed:
                    self._condition.wait()
                if not self._tasks:
                    return
                task = self._tasks.popleft()
            self._owner._run_controller(task)


class FrameOrchestrator:
    """Coordinate accepted scope deliveries with explicit controller prerequisites."""

    def __init__(
        self,
        dispatcher: FrameDispatcher,
        *,
        delivery_capacity: int = _DEFAULT_DELIVERY_CAPACITY,
    ) -> None:
        """Create an owned composition around an unstarted dispatcher."""
        if not isinstance(dispatcher, FrameDispatcher):
            raise TypeError('dispatcher must be a FrameDispatcher instance')
        if isinstance(delivery_capacity, bool) or not isinstance(delivery_capacity, int):
            raise TypeError('delivery_capacity must be an integer')
        if delivery_capacity < 1:
            raise ValueError('delivery_capacity must be greater than zero')

        self._dispatcher = dispatcher
        self._delivery_capacity = delivery_capacity
        self._registrations: dict[str, _ControllerRegistration] = {}
        self._workers: dict[str, _ControllerWorker] = {}
        self._condition = Condition()
        self._submit_lock = Lock()
        self._state = _OrchestratorState.NEW
        self._pending_deliveries = 0
        self._active_submissions = 0
        self._failures: list[FrameOrchestrationFailure] = []
        self._shutdown_errors: tuple[BaseException, ...] = ()

    @property
    def pending_deliveries(self) -> int:
        """Return the number of deliveries retaining orchestrator-owned state."""
        with self._condition:
            return self._pending_deliveries

    @property
    def failures(self) -> tuple[FrameOrchestrationFailure, ...]:
        """Return controller and prerequisite failures observed so far."""
        with self._condition:
            return tuple(self._failures)

    def register_controller(
        self,
        name: str,
        runtime: ControllerRuntime[object],
        *,
        prerequisites: Iterable[str],
    ) -> None:
        """Register one owned controller with explicit prerequisite scope names."""
        if not isinstance(name, str):
            raise TypeError('controller name must be a string')
        if not name:
            raise ValueError('controller name must not be empty')
        if not isinstance(runtime, ControllerRuntime):
            raise TypeError('runtime must be a ControllerRuntime instance')
        if isinstance(prerequisites, (str, bytes, bytearray)):
            raise TypeError('prerequisites must be an iterable of scope names')
        selected = tuple(prerequisites)
        if not selected:
            raise ValueError('at least one prerequisite scope is required')
        scope_names = set(self._dispatcher.scope_names)
        seen: set[str] = set()
        for scope in selected:
            if not isinstance(scope, str):
                raise TypeError('prerequisite scope names must be strings')
            if scope not in scope_names:
                raise KeyError(scope)
            if scope in seen:
                raise ValueError(f'duplicate prerequisite scope {scope!r}')
            seen.add(scope)

        with self._condition:
            self._ensure_new()
            if name in self._registrations:
                raise ValueError(f'duplicate controller name {name!r}')
            if any(
                registration.runtime is runtime for registration in self._registrations.values()
            ):
                raise ValueError('one ControllerRuntime cannot be registered more than once')
            self._registrations[name] = _ControllerRegistration(name, runtime, selected)

    def start(self) -> None:
        """Start the owned dispatcher and one worker for each registered controller."""
        with self._condition:
            self._ensure_new()
            if not self._registrations:
                raise ValueError('at least one controller registration is required')
            self._state = _OrchestratorState.STARTING
            self._condition.notify_all()

        try:
            self._dispatcher.start()
        except BaseException as exception:
            self._finish_startup_failure(exception)

        attempted: list[_ControllerWorker] = []
        startup_errors: list[BaseException] = []
        try:
            for registration in self._registrations.values():
                worker = _ControllerWorker(self, registration)
                self._workers[registration.name] = worker
                attempted.append(worker)
                worker.start()
        except BaseException as exception:
            startup_errors.append(exception)
            try:
                self._dispatcher.shutdown()
            except BaseException as cleanup_exception:
                startup_errors.append(cleanup_exception)
            self._close_and_join_workers(attempted, startup_errors)
            self._shutdown_runtimes(startup_errors)
            self._complete_shutdown(startup_errors)
            self._raise_startup_failures(startup_errors)

        with self._condition:
            if self._state is _OrchestratorState.STARTING:
                self._state = _OrchestratorState.RUNNING
                self._condition.notify_all()
                startup_closed = False
            else:
                startup_closed = True
        if startup_closed:
            self._drain_owned_runtimes()

    def submit(self, frame: FrameData) -> FrameOrchestrationDelivery:
        """Admit one frame to all prerequisite scopes and queue eligible controllers."""
        if not isinstance(frame, FrameData):
            raise TypeError('frame must be a FrameData instance')

        with self._submit_lock:
            with self._condition:
                while (
                    self._state is _OrchestratorState.RUNNING
                    and self._pending_deliveries >= self._delivery_capacity
                ):
                    self._condition.wait()
                if self._state is not _OrchestratorState.RUNNING:
                    raise FrameOrchestratorClosed('frame orchestrator is not accepting deliveries')
                self._pending_deliveries += 1
                self._active_submissions += 1

            admission_failure: FrameDispatcherClosed | None = None
            try:
                try:
                    try:
                        submission = self._dispatcher.submit(
                            frame, scopes=self._all_prerequisites()
                        )
                    except FrameDispatcherClosed as exception:
                        admission_failure = exception
                        submission = FrameDispatchSubmission(
                            exception.delivery_id,
                            exception.frame,
                            exception.accepted_receipts,
                        )
                except BaseException:
                    with self._condition:
                        self._pending_deliveries -= 1
                        self._condition.notify_all()
                    raise
                delivery = self._queue_delivery(submission, admission_failure)
            finally:
                with self._condition:
                    self._active_submissions -= 1
                    self._condition.notify_all()

        if admission_failure is not None:
            raise FrameOrchestratorClosed(
                f'delivery {delivery.delivery_id} was only partially admitted',
                delivery=delivery,
            )
        return delivery

    def shutdown(self) -> None:
        """Stop admission, drain scope and controller work, and release owned runtimes."""
        self._reject_owned_shutdown()
        with self._condition:
            if self._state is _OrchestratorState.STARTING:
                self._state = _OrchestratorState.CLOSING
                self._condition.notify_all()
                while self._state is _OrchestratorState.CLOSING:
                    self._condition.wait()
                owns_shutdown = False
            elif self._state in (_OrchestratorState.NEW, _OrchestratorState.RUNNING):
                self._state = _OrchestratorState.CLOSING
                self._condition.notify_all()
                owns_shutdown = True
            elif self._state is _OrchestratorState.CLOSING:
                while self._state is _OrchestratorState.CLOSING:
                    self._condition.wait()
                owns_shutdown = False
            else:
                owns_shutdown = False

        if owns_shutdown:
            self._drain_owned_runtimes()
        self._raise_shutdown_result()

    def is_current_thread_worker(self) -> bool:
        """Return whether the caller is executing owned dispatcher or controller work."""
        if self._dispatcher.is_current_thread_worker():
            return True
        if any(worker.is_current_thread_worker() for worker in self._workers.values()):
            return True
        return any(
            registration.runtime.is_current_thread_worker()
            for registration in self._registrations.values()
        )

    def _queue_delivery(
        self,
        submission: FrameDispatchSubmission,
        admission_failure: FrameDispatcherClosed | None,
    ) -> FrameOrchestrationDelivery:
        receipts_by_scope = MappingProxyType(
            {receipt.scope: receipt for receipt in submission.receipts}
        )
        controller_receipts: dict[str, ControllerExecutionReceipt[object]] = {}
        tasks: list[tuple[_ControllerWorker, _ControllerTask]] = []
        progress = _DeliveryProgress(len(self._registrations))
        try:
            for name, registration in self._registrations.items():
                receipt = ControllerExecutionReceipt[object](
                    name,
                    submission.delivery_id,
                    submission.frame,
                    registration.prerequisites,
                )
                controller_receipts[name] = receipt
                tasks.append(
                    (
                        self._workers[name],
                        _ControllerTask(
                            registration,
                            receipt,
                            receipts_by_scope,
                            admission_failure,
                            progress,
                        ),
                    )
                )
            delivery = FrameOrchestrationDelivery(
                submission.delivery_id,
                submission.frame,
                receipts_by_scope,
                MappingProxyType(controller_receipts),
            )
        except BaseException as exception:
            progress.remaining = len(tasks)
            if not tasks:
                self._release_uncreated_delivery()
            else:
                self._fail_unenqueued_tasks(tasks, exception)
            raise
        try:
            for worker, task in tasks:
                worker.submit(task)
        except BaseException as exception:
            self._fail_unenqueued_tasks(tasks, exception)
            raise
        return delivery

    def _all_prerequisites(self) -> tuple[str, ...]:
        selected: list[str] = []
        seen: set[str] = set()
        for registration in self._registrations.values():
            for scope in registration.prerequisites:
                if scope not in seen:
                    selected.append(scope)
                    seen.add(scope)
        return tuple(selected)

    def _run_controller(self, task: _ControllerTask) -> None:
        registration = task.controller
        try:
            failure = self._prerequisite_failure(task)
            if failure is not None:
                self._complete_controller_failure(task, failure)
                return
            result = registration.runtime.run_frame(task.receipt.frame)
        except BaseException as exception:
            failure = FrameOrchestrationFailure(
                controller=registration.name,
                delivery_id=task.receipt.delivery_id,
                frame=task.receipt.frame,
                stage='controller',
                prerequisite_scope=None,
                original_exception=exception,
            )
            self._complete_controller_failure(task, failure)
        else:
            task.receipt._complete(result)
            self._finish_controller(task)

    def _prerequisite_failure(
        self,
        task: _ControllerTask,
    ) -> FrameOrchestrationFailure | None:
        for scope in task.controller.prerequisites:
            receipt = task.scope_receipts.get(scope)
            if receipt is None:
                if task.admission_failure is None:
                    raise RuntimeError(f'missing prerequisite receipt for scope {scope!r}')
                return FrameOrchestrationFailure(
                    controller=task.controller.name,
                    delivery_id=task.receipt.delivery_id,
                    frame=task.receipt.frame,
                    stage='admission',
                    prerequisite_scope=scope,
                    original_exception=task.admission_failure,
                )
            receipt.wait()
            if receipt.failed:
                dispatch_failure = receipt.failure
                if dispatch_failure is None:
                    raise RuntimeError('failed dispatch receipt did not expose a failure')
                return FrameOrchestrationFailure(
                    controller=task.controller.name,
                    delivery_id=task.receipt.delivery_id,
                    frame=task.receipt.frame,
                    stage='prerequisite',
                    prerequisite_scope=scope,
                    original_exception=dispatch_failure,
                )
        return None

    def _complete_controller_failure(
        self,
        task: _ControllerTask,
        failure: FrameOrchestrationFailure,
    ) -> None:
        with self._condition:
            self._failures.append(failure)
        task.receipt._complete_with_failure(failure)
        self._finish_controller(task)

    def _fail_unenqueued_tasks(
        self,
        tasks: list[tuple[_ControllerWorker, _ControllerTask]],
        exception: BaseException,
    ) -> None:
        for _, task in tasks:
            if task.enqueued or task.receipt.completed:
                continue
            failure = FrameOrchestrationFailure(
                controller=task.controller.name,
                delivery_id=task.receipt.delivery_id,
                frame=task.receipt.frame,
                stage='admission',
                prerequisite_scope=None,
                original_exception=exception,
            )
            self._complete_controller_failure(task, failure)

    def _release_uncreated_delivery(self) -> None:
        with self._condition:
            self._pending_deliveries -= 1
            self._condition.notify_all()

    def _finish_controller(self, task: _ControllerTask) -> None:
        with self._condition:
            task.progress.remaining -= 1
            if task.progress.remaining == 0:
                self._pending_deliveries -= 1
                self._condition.notify_all()

    def _reject_owned_shutdown(self) -> None:
        if self._dispatcher.is_current_thread_worker():
            raise RuntimeError('frame orchestrator cannot shut down from a dispatcher worker')
        if any(worker.is_current_thread_worker() for worker in self._workers.values()):
            raise RuntimeError('frame orchestrator cannot shut down from a controller worker')
        if any(
            registration.runtime.is_current_thread_worker()
            for registration in self._registrations.values()
        ):
            raise RuntimeError('frame orchestrator cannot shut down from a controller callback')

    def _drain_owned_runtimes(self) -> None:
        errors: list[BaseException] = []
        try:
            self._dispatcher.shutdown()
        except BaseException as exception:
            errors.append(exception)

        with self._condition:
            while self._active_submissions:
                self._condition.wait()

        self._close_and_join_workers(tuple(self._workers.values()), errors)
        self._shutdown_runtimes(errors)
        self._complete_shutdown(errors)

    def _complete_shutdown(self, errors: list[BaseException]) -> None:
        with self._condition:
            if self._failures:
                errors.extend(self._failures)
            self._shutdown_errors = tuple(errors)
            self._state = _OrchestratorState.CLOSED
            self._condition.notify_all()

    def _close_and_join_workers(
        self,
        workers: Iterable[_ControllerWorker],
        errors: list[BaseException],
    ) -> None:
        worker_list = tuple(workers)
        for worker in worker_list:
            worker.close()
        for worker in worker_list:
            thread = worker.thread
            if thread.ident is None:
                continue
            needs_join = True
            while needs_join or thread.is_alive():
                try:
                    thread.join()
                except BaseException as exception:
                    errors.append(exception)
                else:
                    needs_join = False

    def _shutdown_runtimes(self, errors: list[BaseException]) -> None:
        for registration in self._registrations.values():
            try:
                registration.runtime.shutdown()
            except BaseException as exception:
                errors.append(exception)

    def _finish_startup_failure(self, exception: BaseException) -> None:
        errors = [exception]
        self._shutdown_runtimes(errors)
        self._complete_shutdown(errors)
        self._raise_startup_failures(errors)

    def _raise_startup_failures(self, errors: list[BaseException]) -> None:
        if len(errors) == 1:
            raise RuntimeError('frame orchestrator failed to start') from errors[0]
        raise BaseExceptionGroup('frame orchestrator startup and cleanup failed', errors)

    def _raise_shutdown_result(self) -> None:
        errors = self._shutdown_errors
        if not errors:
            return
        if all(isinstance(error, Exception) for error in errors):
            raise FrameOrchestrationError('frame orchestration failed during shutdown', errors)
        raise BaseExceptionGroup('frame orchestration failed or was interrupted', errors)

    def _ensure_new(self) -> None:
        if self._state is not _OrchestratorState.NEW:
            raise RuntimeError('frame orchestrator can only be configured while new')
