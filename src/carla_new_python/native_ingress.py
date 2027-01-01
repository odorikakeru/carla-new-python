"""Managed transfer of native frame records into frame orchestration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from threading import Condition, Thread, current_thread
from typing import Literal, Protocol

from .orchestration import FrameOrchestrationDelivery, FrameOrchestrator, FrameOrchestratorClosed
from .scheduling import FrameData


class NativeFrameSourceRecord(Protocol):
    """The plain record exposed by a native frame source."""

    frame_id: int
    timestamp: float


class NativeFrameSource(Protocol):
    """Lifecycle and blocking handoff operations supplied by a native adapter."""

    def start(self) -> None:
        """Start native production."""

    def stop(self) -> None:
        """Close admission, quiesce producers, and retain accepted records."""

    def take(self) -> NativeFrameSourceRecord | None:
        """Block until one accepted record is available or the source drains."""


@dataclass(frozen=True, slots=True)
class NativeFrameRecord:
    """An immutable Python-owned snapshot of a native frame record."""

    frame_id: int
    timestamp: float


class NativeIngressFailure(Exception):
    """An attributed terminal failure for one accepted native record."""

    def __init__(
        self,
        native_record: NativeFrameRecord,
        *,
        stage: Literal['conversion', 'admission', 'downstream', 'delivery'],
        original_exception: BaseException,
    ) -> None:
        """Retain the stage and original cause without replacing them."""
        super().__init__(f'native frame {native_record.frame_id} failed during {stage}')
        self.native_record = native_record
        self.stage = stage
        self.original_exception = original_exception
        self.__cause__ = original_exception


@dataclass(frozen=True, slots=True)
class NativeIngressOutcome:
    """Terminal native-to-orchestration outcome for one accepted record."""

    native_record: NativeFrameRecord
    frame: FrameData | None
    delivery: FrameOrchestrationDelivery | None
    failures: tuple[NativeIngressFailure, ...]

    @property
    def orchestration_admitted(self) -> bool:
        """Return whether orchestration returned or exposed a delivery."""
        return self.delivery is not None and not any(
            failure.stage == 'admission' for failure in self.failures
        )

    @property
    def succeeded(self) -> bool:
        """Return whether orchestration admitted and completed the record successfully."""
        return self.orchestration_admitted and not self.failures


class NativeIngressError(ExceptionGroup):
    """Native ingress lifecycle or outcome-delivery failures."""


@dataclass(frozen=True, slots=True)
class NativeIngressDiagnostics:
    """A read-only snapshot of managed ingress counters and lifecycle state."""

    state: NativeIngressState
    transferred: int
    completed: int
    failed: int


class NativeIngressState(Enum):
    """Externally observable lifecycle states for managed native ingress."""

    NEW = auto()
    STARTING = auto()
    RUNNING = auto()
    CLOSING = auto()
    CLOSED = auto()


class NativeFrameIngress:
    """Own native production and transfer accepted records to frame orchestration."""

    def __init__(
        self,
        source: NativeFrameSource,
        orchestrator: FrameOrchestrator,
        *,
        outcome_handler: Callable[[NativeIngressOutcome], None],
    ) -> None:
        """Create an unstarted native ingress composition with owned dependencies."""
        for name, operation in (
            ('start', getattr(source, 'start', None)),
            ('stop', getattr(source, 'stop', None)),
            ('take', getattr(source, 'take', None)),
        ):
            if not callable(operation):
                raise TypeError(f'source must provide a callable {name}() method')
        if not isinstance(orchestrator, FrameOrchestrator):
            raise TypeError('orchestrator must be a FrameOrchestrator instance')
        if not callable(outcome_handler):
            raise TypeError('outcome_handler must be callable')

        self._source = source
        self._orchestrator = orchestrator
        self._outcome_handler = outcome_handler
        self._condition = Condition()
        self._state = NativeIngressState.NEW
        self._worker: Thread | None = None
        self._transferred = 0
        self._completed = 0
        self._failed = 0
        self._outcome_handler_error: BaseException | None = None
        self._outcome_handler_error_count = 0
        self._shutdown_errors: tuple[BaseException, ...] = ()

    @property
    def state(self) -> NativeIngressState:
        """Return the current lifecycle state."""
        with self._condition:
            return self._state

    @property
    def diagnostics(self) -> NativeIngressDiagnostics:
        """Return a read-only snapshot of bounded in-flight counters."""
        with self._condition:
            return NativeIngressDiagnostics(
                self._state,
                self._transferred,
                self._completed,
                self._failed,
            )

    def start(self) -> None:
        """Start the orchestrator, native source, and one managed ingress worker."""
        with self._condition:
            if self._state is not NativeIngressState.NEW:
                raise RuntimeError('native ingress can only be started once from new')
            self._state = NativeIngressState.STARTING
            self._condition.notify_all()

        orchestrator_started = False
        source_start_attempted = False
        try:
            self._orchestrator.start()
            orchestrator_started = True
            source_start_attempted = True
            self._source.start()
            self._worker = Thread(target=self._run, name='carla-native-ingress')
            self._worker.start()
        except BaseException as exception:
            self._finish_startup_failure(
                exception,
                orchestrator_started=orchestrator_started,
                source_start_attempted=source_start_attempted,
            )

        with self._condition:
            closing_requested = self._state is NativeIngressState.CLOSING
            if not closing_requested:
                self._state = NativeIngressState.RUNNING
                self._condition.notify_all()
        if closing_requested:
            self._perform_shutdown()

    def shutdown(self) -> None:
        """Stop native production, drain accepted records, then drain orchestration."""
        self._reject_owned_shutdown()
        owns_shutdown = False
        with self._condition:
            if self._state is NativeIngressState.STARTING:
                self._state = NativeIngressState.CLOSING
                self._condition.notify_all()
                while self._state is NativeIngressState.CLOSING:
                    self._condition.wait()
            elif self._state in (NativeIngressState.NEW, NativeIngressState.RUNNING):
                self._state = NativeIngressState.CLOSING
                self._condition.notify_all()
                owns_shutdown = True
            elif self._state is NativeIngressState.CLOSING:
                while self._state is NativeIngressState.CLOSING:
                    self._condition.wait()
            else:
                self._raise_shutdown_result()
                return

        if owns_shutdown:
            self._perform_shutdown()
        self._raise_shutdown_result()

    def is_current_thread_worker(self) -> bool:
        """Return whether the caller is the owned Python ingress worker."""
        with self._condition:
            return self._worker is current_thread()

    def _run(self) -> None:
        while True:
            try:
                record = self._source.take()
            except BaseException as exception:
                self._record_worker_failure(exception)
                return
            if record is None:
                return
            self._transfer(record)

    def _transfer(self, source_record: NativeFrameSourceRecord) -> None:
        with self._condition:
            self._transferred += 1

        failures: list[NativeIngressFailure] = []
        try:
            native_record = NativeFrameRecord(
                _validate_frame_id(source_record.frame_id),
                _validate_timestamp(source_record.timestamp),
            )
        except BaseException as exception:
            native_record = NativeFrameRecord(
                _frame_id_for_failure(source_record),
                _timestamp_for_failure(source_record),
            )
            failure = NativeIngressFailure(
                native_record,
                stage='conversion',
                original_exception=exception,
            )
            self._publish_outcome(NativeIngressOutcome(native_record, None, None, (failure,)))
            return

        frame = FrameData(native_record.frame_id, native_record.timestamp)
        delivery: FrameOrchestrationDelivery | None = None
        try:
            delivery = self._orchestrator.submit(frame)
        except FrameOrchestratorClosed as exception:
            delivery = exception.delivery
            failures.append(
                NativeIngressFailure(
                    native_record,
                    stage='admission',
                    original_exception=exception,
                )
            )
        except BaseException as exception:
            failures.append(
                NativeIngressFailure(
                    native_record,
                    stage='admission',
                    original_exception=exception,
                )
            )

        if delivery is not None:
            failures.extend(self._wait_for_delivery(native_record, delivery))
        outcome = NativeIngressOutcome(native_record, frame, delivery, tuple(failures))
        self._publish_outcome(outcome)

    @staticmethod
    def _wait_for_delivery(
        native_record: NativeFrameRecord,
        delivery: FrameOrchestrationDelivery,
    ) -> list[NativeIngressFailure]:
        failures: list[NativeIngressFailure] = []
        for receipt in delivery.controller_receipts.values():
            try:
                receipt.result()
            except BaseException as exception:
                failures.append(
                    NativeIngressFailure(
                        native_record,
                        stage='downstream',
                        original_exception=exception,
                    )
                )
        return failures

    def _publish_outcome(self, outcome: NativeIngressOutcome) -> None:
        with self._condition:
            self._completed += 1
            if outcome.failures:
                self._failed += 1
        try:
            self._outcome_handler(outcome)
        except BaseException as exception:
            self._record_worker_failure(exception)

    def _perform_shutdown(self) -> None:
        errors: list[BaseException] = []
        try:
            self._source.stop()
        except BaseException as exception:
            errors.append(exception)

        errors.extend(self._join_worker())
        try:
            self._orchestrator.shutdown()
        except BaseException as exception:
            errors.append(exception)

        with self._condition:
            if self._outcome_handler_error is not None:
                errors.append(self._outcome_handler_error)
            self._shutdown_errors = tuple(errors)
            self._state = NativeIngressState.CLOSED
            self._condition.notify_all()

    def _join_worker(self) -> list[BaseException]:
        worker = self._worker
        if worker is None or worker.ident is None:
            return []
        interruptions: list[BaseException] = []
        needs_join = True
        while needs_join or worker.is_alive():
            try:
                worker.join()
            except BaseException as exception:
                interruptions.append(exception)
            else:
                needs_join = False
        return interruptions

    def _finish_startup_failure(
        self,
        exception: BaseException,
        *,
        orchestrator_started: bool,
        source_start_attempted: bool,
    ) -> None:
        errors = [exception]
        if source_start_attempted:
            try:
                self._source.stop()
            except BaseException as cleanup_exception:
                errors.append(cleanup_exception)
        if self._worker is not None:
            errors.extend(self._join_worker())
        if orchestrator_started:
            try:
                self._orchestrator.shutdown()
            except BaseException as cleanup_exception:
                errors.append(cleanup_exception)

        with self._condition:
            self._shutdown_errors = tuple(errors)
            self._state = NativeIngressState.CLOSED
            self._condition.notify_all()
        if len(errors) == 1:
            raise RuntimeError('native frame ingress failed to start') from errors[0]
        raise BaseExceptionGroup('native frame ingress startup and cleanup failed', errors)

    def _record_worker_failure(self, exception: BaseException) -> None:
        with self._condition:
            self._outcome_handler_error_count += 1
            if self._outcome_handler_error is None:
                self._outcome_handler_error = exception

    def _reject_owned_shutdown(self) -> None:
        if self.is_current_thread_worker():
            raise RuntimeError('native ingress cannot shut down from its ingress worker')
        if self._orchestrator.is_current_thread_worker():
            raise RuntimeError('native ingress cannot shut down from orchestrator work')

    def _raise_shutdown_result(self) -> None:
        if not self._shutdown_errors:
            return
        if all(isinstance(error, Exception) for error in self._shutdown_errors):
            raise NativeIngressError(
                'native frame ingress failed during shutdown',
                self._shutdown_errors,
            )
        raise BaseExceptionGroup(
            'native frame ingress failed or was interrupted during shutdown',
            self._shutdown_errors,
        )


def _validate_frame_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError('native frame_id must be an integer')
    return value


def _validate_timestamp(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError('native timestamp must be a number')
    return float(value)


def _frame_id_for_failure(record: NativeFrameSourceRecord) -> int:
    try:
        value = record.frame_id
    except BaseException:
        return -1
    return value if isinstance(value, int) and not isinstance(value, bool) else -1


def _timestamp_for_failure(record: NativeFrameSourceRecord) -> float:
    try:
        value = record.timestamp
    except BaseException:
        return -1.0
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else -1.0
