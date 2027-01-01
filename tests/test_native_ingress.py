from queue import Queue
from threading import Barrier, Event, Lock, Thread, enumerate

import pytest

from carla_new_python import (
    CallbackScope,
    ControllerRuntime,
    FrameData,
    FrameDispatcher,
    FrameDispatcherClosed,
    FrameOrchestrationError,
    FrameOrchestrator,
    NativeFrameIngress,
    NativeFrameRecord,
    NativeIngressError,
    NativeIngressOutcome,
    NativeIngressState,
)

_WAIT_TIMEOUT = 5.0


class QueueSource:
    def __init__(self, records: tuple[NativeFrameRecord, ...] = ()) -> None:
        self._queue: Queue[NativeFrameRecord | None] = Queue()
        self.started = False
        self.stopped = False
        self.start_calls = 0
        self.stop_calls = 0
        self.fail_start: BaseException | None = None
        self._queue.queue.extend(records)

    def add(self, record: NativeFrameRecord) -> None:
        self._queue.put(record)

    def start(self) -> None:
        self.start_calls += 1
        self.started = True
        if self.fail_start is not None:
            raise self.fail_start

    def stop(self) -> None:
        self.stop_calls += 1
        if self.stopped:
            return
        self.stopped = True
        self._queue.put(None)

    def take(self) -> NativeFrameRecord | None:
        return self._queue.get()


def _plan(callback):
    scope = CallbackScope()
    scope.register(callback)
    return scope.build_schedule()


def _orchestrator(callback=None) -> FrameOrchestrator:
    dispatcher = FrameDispatcher(
        {'main': _plan(callback or (lambda _frame: None))},
        queue_capacity=8,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher, delivery_capacity=8)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda frame, _proposals: frame.frame_id),
        prerequisites=['main'],
    )
    return orchestrator


def _join(thread: Thread) -> None:
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()


def test_native_records_reach_orchestrator_receipts_in_fifo_order() -> None:
    source_records = tuple(
        NativeFrameRecord(frame_id=frame_id, timestamp=frame_id / 10) for frame_id in range(5)
    )
    source = QueueSource(source_records)
    observed: list[int] = []
    outcomes: list[NativeIngressOutcome] = []
    outcomes_ready = Event()
    lock = Lock()

    def callback(frame: FrameData) -> None:
        observed.append(frame.frame_id)

    def outcome_handler(outcome: NativeIngressOutcome) -> None:
        with lock:
            outcomes.append(outcome)
            if len(outcomes) == len(source_records):
                outcomes_ready.set()

    ingress = NativeFrameIngress(
        source,
        _orchestrator(callback),
        outcome_handler=outcome_handler,
    )
    ingress.start()
    assert outcomes_ready.wait(_WAIT_TIMEOUT)
    ingress.shutdown()

    assert [outcome.native_record for outcome in outcomes] == list(source_records)
    assert [outcome.frame.frame_id for outcome in outcomes if outcome.frame] == list(range(5))
    assert all(outcome.succeeded for outcome in outcomes)
    assert [
        outcome.delivery.controller_receipts['controller'].result()
        for outcome in outcomes
        if outcome.delivery
    ] == list(range(5))
    assert observed == list(range(5))
    assert ingress.diagnostics == type(ingress.diagnostics)(
        NativeIngressState.CLOSED,
        5,
        5,
        0,
    )


def test_shutdown_while_callback_is_blocked_drains_accepted_records() -> None:
    callback_started = Event()
    release_callback = Event()
    shutdown_finished = Event()

    def callback(frame: FrameData) -> None:
        if frame.frame_id == 1:
            callback_started.set()
            assert release_callback.wait(_WAIT_TIMEOUT)

    source = QueueSource((NativeFrameRecord(1, 1.0), NativeFrameRecord(2, 2.0)))
    outcomes: list[int] = []
    ingress = NativeFrameIngress(
        source,
        _orchestrator(callback),
        outcome_handler=lambda outcome: outcomes.append(outcome.native_record.frame_id),
    )
    ingress.start()
    assert callback_started.wait(_WAIT_TIMEOUT)
    stopper = Thread(target=lambda: (ingress.shutdown(), shutdown_finished.set()))
    stopper.start()
    assert not shutdown_finished.wait(0.05)

    release_callback.set()
    _join(stopper)

    assert source.stopped
    assert outcomes == [1, 2]
    assert ingress.diagnostics.completed == 2


def test_shutdown_wakes_ingress_worker_blocked_in_native_take() -> None:
    source = QueueSource()
    ingress = NativeFrameIngress(source, _orchestrator(), outcome_handler=lambda _outcome: None)
    ingress.start()

    ingress.shutdown()

    assert source.stop_calls == 1
    assert not any(thread.name == 'carla-native-ingress' for thread in enumerate())


def test_downstream_controller_failure_has_terminal_native_outcome() -> None:
    marker = LookupError('controller failed')
    source = QueueSource((NativeFrameRecord(9, 9.0),))
    outcomes: list[NativeIngressOutcome] = []
    dispatcher = FrameDispatcher(
        {'main': _plan(lambda _frame: None)},
        queue_capacity=2,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    controller = ControllerRuntime(lambda _frame, _proposals: (_ for _ in ()).throw(marker))
    orchestrator.register_controller('controller', controller, prerequisites=['main'])
    ingress = NativeFrameIngress(source, orchestrator, outcome_handler=outcomes.append)
    ingress.start()

    with pytest.raises(NativeIngressError) as exc_info:
        ingress.shutdown()

    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert not outcome.succeeded
    assert outcome.orchestration_admitted
    assert len(outcome.failures) == 1
    assert outcome.failures[0].stage == 'downstream'
    assert outcome.failures[0].original_exception.original_exception is marker
    assert any(isinstance(error, FrameOrchestrationError) for error in exc_info.value.exceptions)


def test_downstream_prerequisite_failure_has_terminal_native_outcome() -> None:
    marker = LookupError('scope failed')
    source = QueueSource((NativeFrameRecord(4, 4.0),))
    outcomes: list[NativeIngressOutcome] = []
    dispatcher = FrameDispatcher(
        {'main': _plan(lambda _frame: (_ for _ in ()).throw(marker))},
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda _frame, _proposals: None),
        prerequisites=['main'],
    )
    ingress = NativeFrameIngress(source, orchestrator, outcome_handler=outcomes.append)
    ingress.start()

    with pytest.raises(NativeIngressError):
        ingress.shutdown()

    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert not outcome.succeeded
    assert outcome.failures[0].stage == 'downstream'
    failure = outcome.failures[0].original_exception
    assert failure.stage == 'prerequisite'
    assert failure.original_exception.original_exception is marker


def test_partial_multi_scope_admission_preserves_delivery_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcomes: list[NativeIngressOutcome] = []
    outcome_ready = Event()

    dispatcher = FrameDispatcher(
        {'fast': _plan(lambda _frame: None), 'slow': _plan(lambda _frame: None)},
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher, delivery_capacity=8)
    first_calls: list[int] = []
    second_calls: list[int] = []
    orchestrator.register_controller(
        'first',
        ControllerRuntime(lambda frame, _proposals: (first_calls.append(frame.frame_id), None)[1]),
        prerequisites=['fast'],
    )
    orchestrator.register_controller(
        'second',
        ControllerRuntime(lambda frame, _proposals: (second_calls.append(frame.frame_id), None)[1]),
        prerequisites=['slow'],
    )
    original_submit = dispatcher.submit

    def submit_with_partial_admission(frame: FrameData, *, scopes=None):
        if frame.frame_id != 3:
            return original_submit(frame, scopes=scopes)
        accepted = original_submit(frame, scopes=['fast'])
        raise FrameDispatcherClosed(
            'synthetic partial admission',
            delivery_id=accepted.delivery_id,
            frame=frame,
            failed_scope='slow',
            accepted_receipts=accepted.receipts,
        )

    def _record_outcome(outcome: NativeIngressOutcome) -> None:
        outcomes.append(outcome)
        outcome_ready.set()

    monkeypatch.setattr(dispatcher, 'submit', submit_with_partial_admission)
    source = QueueSource((NativeFrameRecord(3, 3.0),))
    ingress = NativeFrameIngress(source, orchestrator, outcome_handler=_record_outcome)
    ingress.start()
    assert outcome_ready.wait(_WAIT_TIMEOUT)

    with pytest.raises(NativeIngressError):
        ingress.shutdown()

    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.delivery is not None
    assert tuple(outcome.delivery.dispatch_receipts) == ('fast',)
    assert not outcome.orchestration_admitted
    assert outcome.delivery.controller_receipts['first'].succeeded
    assert outcome.delivery.controller_receipts['second'].failed
    assert 3 in first_calls
    assert 3 not in second_calls
    assert [failure.stage for failure in outcome.failures] == ['admission', 'downstream']


def test_partial_startup_failure_stops_attempted_source_and_orchestrator() -> None:
    marker = RuntimeError('native start failed partway')
    source = QueueSource()
    source.fail_start = marker
    ingress = NativeFrameIngress(source, _orchestrator(), outcome_handler=lambda _outcome: None)

    with pytest.raises(RuntimeError, match='failed to start') as exc_info:
        ingress.start()

    assert exc_info.value.__cause__ is marker
    assert source.stop_calls == 1
    assert source.stopped
    assert ingress.state is NativeIngressState.CLOSED
    with pytest.raises(NativeIngressError):
        ingress.shutdown()
    with pytest.raises(RuntimeError):
        ingress.start()


def test_repeated_and_concurrent_shutdown_wait_for_one_terminal_state() -> None:
    source = QueueSource((NativeFrameRecord(1, 1.0),))
    outcome_ready = Event()
    ingress = NativeFrameIngress(
        source,
        _orchestrator(),
        outcome_handler=lambda _outcome: outcome_ready.set(),
    )
    ingress.start()
    assert outcome_ready.wait(_WAIT_TIMEOUT)
    barrier = Barrier(3)
    errors: list[BaseException] = []

    def shutdown() -> None:
        barrier.wait(_WAIT_TIMEOUT)
        try:
            ingress.shutdown()
        except BaseException as exception:
            errors.append(exception)

    threads = [Thread(target=shutdown) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait(_WAIT_TIMEOUT)
    for thread in threads:
        _join(thread)

    assert errors == []
    ingress.shutdown()
    assert ingress.state is NativeIngressState.CLOSED


def test_shutdown_during_start_waits_and_cleans_without_restoring_running() -> None:
    start_entered = Event()
    release_start = Event()
    shutdown_finished = Event()

    class BlockingStartSource(QueueSource):
        def start(self) -> None:
            self.start_calls += 1
            self.started = True
            start_entered.set()
            assert release_start.wait(_WAIT_TIMEOUT)

    source = BlockingStartSource()
    ingress = NativeFrameIngress(source, _orchestrator(), outcome_handler=lambda _outcome: None)
    starting = Thread(target=ingress.start)
    starting.start()
    assert start_entered.wait(_WAIT_TIMEOUT)
    stopping = Thread(target=lambda: (ingress.shutdown(), shutdown_finished.set()))
    stopping.start()
    assert not shutdown_finished.wait(0.05)

    release_start.set()
    _join(starting)
    _join(stopping)

    assert shutdown_finished.is_set()
    assert source.stopped
    assert ingress.state is NativeIngressState.CLOSED
    with pytest.raises(RuntimeError):
        ingress.start()


def test_shutdown_is_rejected_from_ingress_and_controller_workers() -> None:
    controller_errors: list[BaseException] = []
    outcome_errors: list[BaseException] = []
    source = QueueSource((NativeFrameRecord(1, 1.0), NativeFrameRecord(2, 2.0)))
    ingress: NativeFrameIngress

    def controller(frame: FrameData, _proposals):
        try:
            ingress.shutdown()
        except BaseException as exception:
            controller_errors.append(exception)
        return frame.frame_id

    dispatcher = FrameDispatcher(
        {'main': _plan(lambda _frame: None)},
        queue_capacity=2,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(controller),
        prerequisites=['main'],
    )

    def outcome_handler(outcome: NativeIngressOutcome) -> None:
        try:
            ingress.shutdown()
        except BaseException as exception:
            outcome_errors.append(exception)
        assert outcome.succeeded

    ingress = NativeFrameIngress(source, orchestrator, outcome_handler=outcome_handler)
    ingress.start()
    ingress.shutdown()

    assert len(controller_errors) == 2
    assert len(outcome_errors) == 2
    assert all(isinstance(error, RuntimeError) for error in controller_errors)
    assert all(isinstance(error, RuntimeError) for error in outcome_errors)
    assert ingress.state is NativeIngressState.CLOSED


def test_conversion_failure_is_terminal_and_preserves_identity() -> None:
    source = QueueSource((object(),))  # type: ignore[arg-type]
    outcomes: list[NativeIngressOutcome] = []
    ingress = NativeFrameIngress(source, _orchestrator(), outcome_handler=outcomes.append)
    ingress.start()
    ingress.shutdown()

    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.native_record == NativeFrameRecord(-1, -1.0)
    assert outcome.frame is None
    assert outcome.delivery is None
    assert len(outcome.failures) == 1
    assert outcome.failures[0].stage == 'conversion'


def test_shutdown_reports_original_outcome_handler_exception() -> None:
    marker = LookupError('outcome failed')
    source = QueueSource((NativeFrameRecord(1, 1.0),))
    ingress = NativeFrameIngress(
        source,
        _orchestrator(),
        outcome_handler=lambda _outcome: (_ for _ in ()).throw(marker),
    )
    ingress.start()

    with pytest.raises(NativeIngressError) as exc_info:
        ingress.shutdown()

    assert marker in exc_info.value.exceptions
    assert ingress.diagnostics.completed == 1
