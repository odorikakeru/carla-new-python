from threading import Barrier, Event, Lock, Thread, enumerate

import pytest

import carla_new_python.orchestration as orchestration_runtime
from carla_new_python import (
    CallbackScope,
    ControllerRuntime,
    FrameData,
    FrameDispatcher,
    FrameDispatchError,
    FrameOrchestrationError,
    FrameOrchestrationFailure,
    FrameOrchestrator,
    FrameOrchestratorClosed,
)

_WAIT_TIMEOUT = 5.0


def _frame(frame_id: int) -> FrameData:
    return FrameData(frame_id=frame_id, timestamp=float(frame_id))


def _wait(event: Event) -> None:
    assert event.wait(_WAIT_TIMEOUT)


def _join(thread: Thread) -> None:
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()


def _plan(callback):
    scope = CallbackScope()
    scope.register(callback)
    return scope.build_schedule()


def test_controllers_wait_only_for_their_declared_prerequisites() -> None:
    slow_started = Event()
    release_slow = Event()
    fast_called = Event()
    slow_called = Event()

    def slow(_frame: FrameData) -> None:
        slow_started.set()
        assert release_slow.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'fast': _plan(lambda _frame: None), 'slow': _plan(slow)},
        queue_capacity=2,
        max_workers=1,
    )
    fast_runtime = ControllerRuntime(lambda _frame, _proposals: fast_called.set() or 'fast-result')
    slow_runtime = ControllerRuntime(lambda _frame, _proposals: slow_called.set() or 'slow-result')
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller('fast', fast_runtime, prerequisites=['fast'])
    orchestrator.register_controller('slow', slow_runtime, prerequisites=['slow'])
    orchestrator.start()

    delivery = orchestrator.submit(_frame(1))
    _wait(slow_started)
    _wait(fast_called)

    assert delivery.controller_receipts['fast'].result() == 'fast-result'
    assert not delivery.controller_receipts['slow'].completed
    assert not delivery.dispatch_receipts['slow'].completed
    assert not slow_called.is_set()

    release_slow.set()
    assert delivery.controller_receipts['slow'].result() == 'slow-result'
    orchestrator.shutdown()


def test_repeated_frame_ids_trigger_each_controller_once_per_delivery() -> None:
    calls: list[int] = []
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=3,
        max_workers=1,
    )
    runtime = ControllerRuntime(
        lambda frame, _proposals: (calls.append(frame.frame_id), frame.frame_id)[1]
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller('controller', runtime, prerequisites=['scope'])
    orchestrator.start()
    frame = _frame(8)

    first = orchestrator.submit(frame)
    second = orchestrator.submit(frame)

    assert first.controller_receipts['controller'].result() == 8
    assert second.controller_receipts['controller'].result() == 8
    orchestrator.shutdown()

    assert first.frame is second.frame
    assert first.delivery_id != second.delivery_id
    assert calls == [8, 8]


def test_failed_prerequisite_suppresses_only_dependent_controller() -> None:
    marker = LookupError('scope failed')
    broken_calls = 0
    good_calls = 0

    def broken(_frame: FrameData) -> None:
        raise marker

    def broken_controller(_frame, _proposals) -> None:
        nonlocal broken_calls
        broken_calls += 1

    def good_controller(_frame, _proposals) -> str:
        nonlocal good_calls
        good_calls += 1
        return 'good'

    dispatcher = FrameDispatcher(
        {'broken': _plan(broken), 'good': _plan(lambda _frame: None)},
        queue_capacity=2,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'broken-dependent',
        ControllerRuntime(broken_controller),
        prerequisites=['broken'],
    )
    orchestrator.register_controller(
        'good-independent',
        ControllerRuntime(good_controller),
        prerequisites=['good'],
    )
    orchestrator.start()

    delivery = orchestrator.submit(_frame(1))

    with pytest.raises(FrameOrchestrationFailure) as exc_info:
        delivery.controller_receipts['broken-dependent'].result()
    assert exc_info.value.stage == 'prerequisite'
    assert exc_info.value.prerequisite_scope == 'broken'
    assert exc_info.value.original_exception.original_exception is marker
    assert delivery.controller_receipts['good-independent'].result() == 'good'
    with pytest.raises(FrameOrchestrationError) as shutdown_info:
        orchestrator.shutdown()

    assert any(isinstance(error, FrameDispatchError) for error in shutdown_info.value.exceptions)
    assert any(
        isinstance(error, FrameOrchestrationFailure) for error in shutdown_info.value.exceptions
    )
    assert broken_calls == 0
    assert good_calls == 1


def test_controller_failure_is_preserved_and_later_delivery_continues() -> None:
    marker = LookupError('proposer failed')
    controller_calls: list[int] = []
    proposal_calls = 0

    def proposer(frame: FrameData) -> int:
        nonlocal proposal_calls
        proposal_calls += 1
        if proposal_calls == 1:
            raise marker
        return frame.frame_id

    def controller(frame: FrameData, proposals) -> tuple[int, object]:
        controller_calls.append(frame.frame_id)
        return frame.frame_id, proposals.get('value')

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=2,
        max_workers=1,
    )
    runtime = ControllerRuntime(controller)
    runtime.register('value', proposer)
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller('controller', runtime, prerequisites=['scope'])
    orchestrator.start()

    first = orchestrator.submit(_frame(1))
    with pytest.raises(FrameOrchestrationFailure) as exc_info:
        first.controller_receipts['controller'].result()
    assert exc_info.value.stage == 'controller'
    assert exc_info.value.original_exception is marker

    second = orchestrator.submit(_frame(2))
    assert second.controller_receipts['controller'].result() == (2, 2)
    with pytest.raises(FrameOrchestrationError):
        orchestrator.shutdown()

    assert controller_calls == [1, 2]


def test_independent_controllers_progress_concurrently() -> None:
    barrier = Barrier(2)
    dispatcher = FrameDispatcher(
        {
            'first': _plan(lambda _frame: None),
            'second': _plan(lambda _frame: None),
        },
        queue_capacity=2,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'first',
        ControllerRuntime(lambda _frame, _proposals: barrier.wait(_WAIT_TIMEOUT)),
        prerequisites=['first'],
    )
    orchestrator.register_controller(
        'second',
        ControllerRuntime(lambda _frame, _proposals: barrier.wait(_WAIT_TIMEOUT)),
        prerequisites=['second'],
    )
    orchestrator.start()

    delivery = orchestrator.submit(_frame(1))
    assert delivery.controller_receipts['first'].wait(_WAIT_TIMEOUT)
    assert delivery.controller_receipts['second'].wait(_WAIT_TIMEOUT)

    orchestrator.shutdown()


def test_same_controller_invocations_are_serialized_in_delivery_order() -> None:
    first_started = Event()
    release_first = Event()
    calls: list[int] = []
    active = 0
    maximum_active = 0
    lock = Lock()

    def controller(frame: FrameData, _proposals) -> int:
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
            calls.append(frame.frame_id)
        if frame.frame_id == 1:
            first_started.set()
            assert release_first.wait(_WAIT_TIMEOUT)
        with lock:
            active -= 1
        return frame.frame_id

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=2,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(controller),
        prerequisites=['scope'],
    )
    orchestrator.start()
    first = orchestrator.submit(_frame(1))
    _wait(first_started)
    second = orchestrator.submit(_frame(2))

    assert not second.controller_receipts['controller'].completed
    release_first.set()
    assert first.controller_receipts['controller'].result() == 1
    assert second.controller_receipts['controller'].result() == 2
    orchestrator.shutdown()

    assert maximum_active == 1
    assert calls == [1, 2]


def test_partial_admission_keeps_eligible_controller_and_surfaces_missing_prerequisite() -> None:
    second_started = Event()
    release_second = Event()
    first_scope_started = Event()
    first_controller_called = Event()
    missing_controller_calls = 0

    def second_scope(_frame: FrameData) -> None:
        second_started.set()
        assert release_second.wait(_WAIT_TIMEOUT)

    def missing_controller(_frame, _proposals) -> None:
        nonlocal missing_controller_calls
        missing_controller_calls += 1

    dispatcher = FrameDispatcher(
        {
            'first': _plan(lambda _frame: first_scope_started.set()),
            'second': _plan(second_scope),
        },
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'first',
        ControllerRuntime(lambda _frame, _proposals: first_controller_called.set()),
        prerequisites=['first'],
    )
    orchestrator.register_controller(
        'second',
        ControllerRuntime(missing_controller),
        prerequisites=['second'],
    )
    orchestrator.start()
    dispatcher.submit(_frame(1), scopes=['second'])
    _wait(second_started)
    dispatcher.submit(_frame(2), scopes=['second'])
    submit_errors: list[FrameOrchestratorClosed] = []

    def submit_partial() -> None:
        try:
            orchestrator.submit(_frame(3))
        except FrameOrchestratorClosed as exception:
            submit_errors.append(exception)

    submitter = Thread(target=submit_partial)
    submitter.start()
    _wait(first_scope_started)
    shutdown_errors: list[BaseException] = []

    def shutdown() -> None:
        try:
            orchestrator.shutdown()
        except BaseException as exception:
            shutdown_errors.append(exception)

    shutdown_thread = Thread(target=shutdown)
    shutdown_thread.start()
    _join(submitter)
    _wait(first_controller_called)
    release_second.set()
    _join(shutdown_thread)

    assert len(submit_errors) == 1
    delivery = submit_errors[0].delivery
    assert delivery is not None
    assert delivery.delivery_id == delivery.dispatch_receipts['first'].delivery_id
    assert tuple(delivery.dispatch_receipts) == ('first',)
    assert delivery.controller_receipts['first'].succeeded
    with pytest.raises(FrameOrchestrationFailure) as exc_info:
        delivery.controller_receipts['second'].result()
    assert exc_info.value.stage == 'admission'
    assert exc_info.value.prerequisite_scope == 'second'
    assert missing_controller_calls == 0
    assert len(shutdown_errors) == 1
    assert isinstance(shutdown_errors[0], FrameOrchestrationError)


def test_pending_delivery_capacity_bounds_controller_backpressure() -> None:
    first_started = Event()
    release_first = Event()
    second_admitted = Event()

    def controller(frame: FrameData, _proposals) -> int:
        if frame.frame_id == 1:
            first_started.set()
            assert release_first.wait(_WAIT_TIMEOUT)
        else:
            second_admitted.set()
        return frame.frame_id

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher, delivery_capacity=1)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(controller),
        prerequisites=['scope'],
    )
    orchestrator.start()
    first = orchestrator.submit(_frame(1))
    _wait(first_started)
    submissions: list[object] = []
    submitter = Thread(target=lambda: submissions.append(orchestrator.submit(_frame(2))))
    submitter.start()
    assert not second_admitted.wait(0.05)
    assert orchestrator.pending_deliveries == 1
    assert submissions == []

    release_first.set()
    assert first.controller_receipts['controller'].result() == 1
    _join(submitter)
    second = submissions[0]
    assert second.controller_receipts['controller'].result() == 2
    orchestrator.shutdown()
    assert orchestrator.pending_deliveries == 0


def test_concurrent_submissions_complete_once_without_retained_pending_state() -> None:
    submission_count = 10
    barrier = Barrier(submission_count)
    calls = 0
    lock = Lock()

    def controller(frame: FrameData, _proposals) -> int:
        nonlocal calls
        with lock:
            calls += 1
        return frame.frame_id

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=submission_count,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher, delivery_capacity=submission_count)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(controller),
        prerequisites=['scope'],
    )
    orchestrator.start()
    deliveries = []

    def submit(_submission_id: int) -> None:
        barrier.wait(_WAIT_TIMEOUT)
        deliveries.append(orchestrator.submit(_frame(1)))

    submitters = [Thread(target=submit, args=(frame_id,)) for frame_id in range(submission_count)]
    for submitter in submitters:
        submitter.start()
    for submitter in submitters:
        _join(submitter)
    for delivery in deliveries:
        assert delivery.controller_receipts['controller'].result() == delivery.frame.frame_id

    orchestrator.shutdown()

    assert calls == submission_count
    assert len({delivery.delivery_id for delivery in deliveries}) == submission_count
    assert orchestrator.pending_deliveries == 0


def test_repeated_shutdown_and_post_shutdown_submission_are_safe() -> None:
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda _frame, _proposals: None),
        prerequisites=['scope'],
    )
    orchestrator.start()
    delivery = orchestrator.submit(_frame(1))
    delivery.controller_receipts['controller'].result()

    orchestrator.shutdown()
    orchestrator.shutdown()

    with pytest.raises(FrameOrchestratorClosed):
        orchestrator.submit(_frame(2))
    assert not any(thread.name.startswith('carla-orchestrator-') for thread in enumerate())
    assert not any(thread.name.startswith('carla-frame-') for thread in enumerate())


def test_shutdown_waits_for_startup_and_prevents_running_restoration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda _frame, _proposals: None),
        prerequisites=['scope'],
    )
    dispatcher_starting = Event()
    release_dispatcher_start = Event()
    shutdown_finished = Event()
    original_start = dispatcher.start
    start_errors: list[BaseException] = []
    shutdown_errors: list[BaseException] = []

    def delayed_start() -> None:
        dispatcher_starting.set()
        assert release_dispatcher_start.wait(_WAIT_TIMEOUT)
        original_start()

    monkeypatch.setattr(dispatcher, 'start', delayed_start)

    def start() -> None:
        try:
            orchestrator.start()
        except BaseException as exception:
            start_errors.append(exception)

    def shutdown() -> None:
        try:
            orchestrator.shutdown()
        except BaseException as exception:
            shutdown_errors.append(exception)
        finally:
            shutdown_finished.set()

    starting = Thread(target=start)
    starting.start()
    _wait(dispatcher_starting)
    stopping = Thread(target=shutdown)
    stopping.start()
    assert not shutdown_finished.wait(0.05)

    release_dispatcher_start.set()
    _join(starting)
    _join(stopping)

    assert start_errors == []
    assert shutdown_errors == []
    assert shutdown_finished.is_set()
    with pytest.raises(FrameOrchestratorClosed):
        orchestrator.submit(_frame(1))
    orchestrator.shutdown()
    assert not any(thread.name.startswith('carla-orchestrator-') for thread in enumerate())
    assert not any(thread.name.startswith('carla-frame-') for thread in enumerate())


def test_shutdown_before_start_reservation_prevents_later_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda _frame, _proposals: None),
        prerequisites=['scope'],
    )
    dispatcher_closing = Event()
    release_dispatcher_shutdown = Event()
    original_shutdown = dispatcher.shutdown

    def delayed_shutdown() -> None:
        dispatcher_closing.set()
        assert release_dispatcher_shutdown.wait(_WAIT_TIMEOUT)
        original_shutdown()

    monkeypatch.setattr(dispatcher, 'shutdown', delayed_shutdown)
    stopping = Thread(target=orchestrator.shutdown)
    stopping.start()
    _wait(dispatcher_closing)

    with pytest.raises(RuntimeError, match='configured while new'):
        orchestrator.start()

    release_dispatcher_shutdown.set()
    _join(stopping)
    orchestrator.shutdown()
    with pytest.raises(FrameOrchestratorClosed):
        orchestrator.submit(_frame(1))


def test_enqueue_failure_after_acceptance_drains_and_preserves_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = RuntimeError('controller task enqueue failed')
    first_called = Event()
    second_called = Event()

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    for name, called in (('first', first_called), ('second', second_called), ('third', Event())):
        orchestrator.register_controller(
            name,
            ControllerRuntime(lambda _frame, _proposals, called=called: called.set()),
            prerequisites=['scope'],
        )
    orchestrator.start()
    original_submit = orchestration_runtime._ControllerWorker.submit
    original_fail_unenqueued = orchestrator._fail_unenqueued_tasks
    receipts = []

    def fail_after_enqueue(worker, task) -> None:
        original_submit(worker, task)
        if task.controller.name == 'second':
            raise marker

    def capture_failures(tasks, exception) -> None:
        receipts.extend(task.receipt for _, task in tasks)
        original_fail_unenqueued(tasks, exception)

    monkeypatch.setattr(orchestration_runtime._ControllerWorker, 'submit', fail_after_enqueue)
    monkeypatch.setattr(orchestrator, '_fail_unenqueued_tasks', capture_failures)

    with pytest.raises(RuntimeError) as exc_info:
        orchestrator.submit(_frame(1))

    assert exc_info.value is marker
    _wait(first_called)
    _wait(second_called)
    assert orchestrator.pending_deliveries == 0
    assert len(receipts) == 3
    assert all(receipt.completed for receipt in receipts)
    assert [receipt.succeeded for receipt in receipts] == [True, True, False]
    failures = orchestrator.failures
    assert [failure.controller for failure in failures] == ['third']
    assert failures[0].stage == 'admission'
    assert failures[0].original_exception is marker

    with pytest.raises(FrameOrchestrationError) as shutdown_info:
        orchestrator.shutdown()
    assert failures[0] in shutdown_info.value.exceptions


def test_dispatcher_admission_exception_releases_submission_accounting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = KeyboardInterrupt('dispatcher admission interrupted')
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda _frame, _proposals: None),
        prerequisites=['scope'],
    )
    orchestrator.start()

    def fail_admission(*_args, **_kwargs):
        raise marker

    monkeypatch.setattr(dispatcher, 'submit', fail_admission)

    with pytest.raises(KeyboardInterrupt) as exc_info:
        orchestrator.submit(_frame(1))

    assert exc_info.value is marker
    assert orchestrator.pending_deliveries == 0
    with orchestrator._condition:
        assert orchestrator._active_submissions == 0

    shutdown_finished = Event()
    shutdown_errors: list[BaseException] = []

    def shutdown() -> None:
        try:
            orchestrator.shutdown()
        except BaseException as exception:
            shutdown_errors.append(exception)
        finally:
            shutdown_finished.set()

    shutdown_thread = Thread(target=shutdown)
    shutdown_thread.start()
    _wait(shutdown_finished)
    _join(shutdown_thread)

    assert shutdown_errors == []
    assert orchestrator.pending_deliveries == 0
    with orchestrator._condition:
        assert orchestrator._active_submissions == 0


def test_concurrent_shutdown_waiters_drain_active_controller_work() -> None:
    controller_started = Event()
    release_controller = Event()
    both_shutdowns = Barrier(3)

    def controller(_frame, _proposals) -> None:
        controller_started.set()
        assert release_controller.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(controller),
        prerequisites=['scope'],
    )
    orchestrator.start()
    orchestrator.submit(_frame(1))
    _wait(controller_started)
    errors: list[BaseException] = []

    def shutdown() -> None:
        both_shutdowns.wait(_WAIT_TIMEOUT)
        try:
            orchestrator.shutdown()
        except BaseException as exception:
            errors.append(exception)

    shutdowns = [Thread(target=shutdown) for _ in range(2)]
    for thread in shutdowns:
        thread.start()
    both_shutdowns.wait(_WAIT_TIMEOUT)
    release_controller.set()
    for thread in shutdowns:
        _join(thread)

    assert errors == []
    assert orchestrator.pending_deliveries == 0
    orchestrator.shutdown()


def test_shutdown_is_rejected_from_owned_dispatcher_callback() -> None:
    errors: list[BaseException] = []
    orchestrator: FrameOrchestrator

    def callback(_frame: FrameData) -> None:
        try:
            orchestrator.shutdown()
        except BaseException as exception:
            errors.append(exception)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(lambda _frame, _proposals: None),
        prerequisites=['scope'],
    )
    orchestrator.start()
    delivery = orchestrator.submit(_frame(1))

    delivery.controller_receipts['controller'].result()
    orchestrator.shutdown()

    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    assert 'dispatcher worker' in str(errors[0])


def test_shutdown_is_rejected_from_owned_controller_callback() -> None:
    errors: list[BaseException] = []
    orchestrator: FrameOrchestrator

    def controller(_frame, _proposals) -> None:
        with pytest.raises(RuntimeError, match='controller worker|controller callback') as exc_info:
            orchestrator.shutdown()
        errors.append(exc_info.value)

    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
        max_workers=1,
    )
    orchestrator = FrameOrchestrator(dispatcher)
    orchestrator.register_controller(
        'controller',
        ControllerRuntime(controller),
        prerequisites=['scope'],
    )
    orchestrator.start()
    delivery = orchestrator.submit(_frame(1))
    delivery.controller_receipts['controller'].result()
    orchestrator.shutdown()

    assert len(errors) == 1
