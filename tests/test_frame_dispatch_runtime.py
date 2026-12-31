import gc
import weakref
from threading import Barrier, Event, Lock, Thread, current_thread, enumerate

import pytest

from carla_new_python import (
    CallbackScope,
    FrameData,
    FrameDispatcher,
    FrameDispatcherClosed,
    FrameDispatchError,
    FrameDispatchFailure,
)

_WAIT_TIMEOUT = 5.0


def _frame(frame_id: int) -> FrameData:
    return FrameData(frame_id=frame_id, timestamp=frame_id / 10)


def _wait(event: Event) -> None:
    assert event.wait(_WAIT_TIMEOUT)


def _join(thread: Thread) -> None:
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()


def _plan(callback):
    scope = CallbackScope()
    scope.register(callback)
    return scope.build_schedule()


def test_saturated_queue_applies_lossless_blocking_backpressure() -> None:
    started = [Event(), Event(), Event()]
    release = [Event(), Event(), Event()]

    def callback(frame: FrameData) -> None:
        started[frame.frame_id].set()
        assert release[frame.frame_id].wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(0))
    _wait(started[0])
    dispatcher.submit(_frame(1))

    submitting = Event()
    admitted = Event()

    def submit_third() -> None:
        submitting.set()
        dispatcher.submit(_frame(2))
        admitted.set()

    submitter = Thread(target=submit_third)
    submitter.start()
    _wait(submitting)
    assert not admitted.is_set()
    assert dispatcher.diagnostics['scope'].accepted == 2

    release[0].set()
    _wait(started[1])
    _wait(admitted)
    _join(submitter)
    release[1].set()
    _wait(started[2])
    release[2].set()
    dispatcher.shutdown()

    assert dispatcher.diagnostics['scope'].queue_depth == 0
    assert dispatcher.diagnostics['scope'].accepted == 3
    assert dispatcher.diagnostics['scope'].completed == 3


def test_each_scope_processes_frames_in_admission_order() -> None:
    received: list[FrameData] = []
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda frame: received.append(frame))},
        queue_capacity=3,
        max_workers=1,
    )
    frames = tuple(_frame(frame_id) for frame_id in range(3))

    dispatcher.start()
    for frame in frames:
        dispatcher.submit(frame)
    dispatcher.shutdown()

    assert received == list(frames)


def test_different_scopes_progress_independently() -> None:
    slow_started = Event()
    release_slow = Event()
    fast_finished = Event()

    def slow(_frame: FrameData) -> None:
        slow_started.set()
        assert release_slow.wait(_WAIT_TIMEOUT)

    def fast(_frame: FrameData) -> None:
        fast_finished.set()

    dispatcher = FrameDispatcher(
        {'slow': _plan(slow), 'fast': _plan(fast)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1), scopes=['slow'])
    _wait(slow_started)
    dispatcher.submit(_frame(2), scopes=['fast'])

    _wait(fast_finished)
    assert not release_slow.is_set()

    release_slow.set()
    dispatcher.shutdown()


def test_concurrent_submissions_are_all_admitted_once() -> None:
    submission_count = 12
    start_submitting = Barrier(submission_count)
    received: set[int] = set()
    lock = Lock()

    def callback(frame: FrameData) -> None:
        with lock:
            received.add(frame.frame_id)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=submission_count,
        max_workers=1,
    )
    dispatcher.start()
    submitters = [
        Thread(
            target=lambda frame_id=frame_id: (
                start_submitting.wait(_WAIT_TIMEOUT),
                dispatcher.submit(_frame(frame_id)),
            )
        )
        for frame_id in range(submission_count)
    ]

    for submitter in submitters:
        submitter.start()
    for submitter in submitters:
        _join(submitter)
    dispatcher.shutdown()

    diagnostics = dispatcher.diagnostics['scope']
    assert received == set(range(submission_count))
    assert diagnostics.accepted == submission_count
    assert diagnostics.completed == submission_count
    assert diagnostics.failed == 0


def test_shutdown_drains_accepted_work_before_returning() -> None:
    callback_started = Event()
    release_callback = Event()
    shutdown_requested = Event()
    shutdown_finished = Event()

    def callback(_frame: FrameData) -> None:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1))
    _wait(callback_started)

    def shutdown() -> None:
        shutdown_requested.set()
        dispatcher.shutdown()
        shutdown_finished.set()

    shutdown_thread = Thread(target=shutdown)
    shutdown_thread.start()
    _wait(shutdown_requested)
    assert not shutdown_finished.is_set()

    release_callback.set()
    _join(shutdown_thread)

    assert dispatcher.diagnostics['scope'].completed == 1


def test_callback_failures_are_reported_after_other_frames_drain() -> None:
    marker = RuntimeError('callback failed')
    processed: list[int] = []

    def callback(frame: FrameData) -> None:
        processed.append(frame.frame_id)
        if frame.frame_id == 1:
            raise marker

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=2,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1))
    dispatcher.submit(_frame(2))

    with pytest.raises(FrameDispatchError) as exc_info:
        dispatcher.shutdown()

    assert processed == [1, 2]
    assert len(exc_info.value.exceptions) == 1
    failure = exc_info.value.exceptions[0]
    assert failure.scope == 'scope'
    assert failure.frame.frame_id == 1
    assert failure.original_exception is marker
    assert dispatcher.diagnostics['scope'].completed == 1
    assert dispatcher.diagnostics['scope'].failed == 1
    assert dispatcher.failures == (failure,)


def test_shutdown_wakes_blocked_admission_without_dropping_accepted_frames() -> None:
    callback_started = Event()
    release_callback = Event()
    processed: list[int] = []

    def callback(frame: FrameData) -> None:
        processed.append(frame.frame_id)
        if frame.frame_id == 1:
            callback_started.set()
            assert release_callback.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1))
    _wait(callback_started)
    dispatcher.submit(_frame(2))
    admission_errors: list[BaseException] = []
    submit_started = Event()

    def blocked_submit() -> None:
        submit_started.set()
        try:
            dispatcher.submit(_frame(3))
        except BaseException as exception:
            admission_errors.append(exception)

    submitter = Thread(target=blocked_submit)
    submitter.start()
    _wait(submit_started)

    shutdown_thread = Thread(target=dispatcher.shutdown)
    shutdown_thread.start()
    _join(submitter)
    assert len(admission_errors) == 1
    assert isinstance(admission_errors[0], FrameDispatcherClosed)
    assert dispatcher.diagnostics['scope'].accepted == 2

    release_callback.set()
    _join(shutdown_thread)

    assert processed == [1, 2]
    assert dispatcher.diagnostics['scope'].completed == 2
    with pytest.raises(FrameDispatcherClosed):
        dispatcher.submit(_frame(4))


def test_multi_scope_admission_is_not_atomic_under_backpressure() -> None:
    first_started = Event()
    second_started = Event()
    release_first = Event()
    release_second = Event()
    first_received: list[int] = []

    def first_callback(frame: FrameData) -> None:
        first_started.set()
        first_received.append(frame.frame_id)
        if frame.frame_id == 1:
            assert release_first.wait(_WAIT_TIMEOUT)

    def second_callback(_frame: FrameData) -> None:
        second_started.set()
        assert release_second.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'first': _plan(first_callback), 'second': _plan(second_callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1), scopes=['second'])
    _wait(second_started)
    dispatcher.submit(_frame(2), scopes=['second'])
    admission_errors: list[BaseException] = []

    def submit_to_both() -> None:
        try:
            dispatcher.submit(_frame(3), scopes=['first', 'second'])
        except BaseException as exception:
            admission_errors.append(exception)

    submitter = Thread(target=submit_to_both)
    submitter.start()
    _wait(first_started)

    shutdown_thread = Thread(target=dispatcher.shutdown)
    shutdown_thread.start()
    _join(submitter)

    assert isinstance(admission_errors[0], FrameDispatcherClosed)
    assert dispatcher.diagnostics['first'].accepted == 1
    assert dispatcher.diagnostics['second'].accepted == 2
    release_first.set()
    release_second.set()
    _join(shutdown_thread)

    assert 3 in first_received


def test_shutdown_leaves_no_dispatch_workers() -> None:
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1))
    dispatcher.shutdown()

    assert not any(thread.name.startswith('carla-frame-') for thread in enumerate())


def test_shutdown_is_rejected_from_plan_callback_thread() -> None:
    errors: list[BaseException] = []
    dispatcher: FrameDispatcher

    def callback(_frame: FrameData) -> None:
        try:
            dispatcher.shutdown()
        except BaseException as exception:
            errors.append(exception)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    receipt = dispatcher.submit(_frame(1)).receipts[0]

    assert receipt.wait(_WAIT_TIMEOUT)
    dispatcher.shutdown()

    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    assert 'own worker' in str(errors[0])


def test_transient_join_interruption_retries_before_reporting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callback_started = Event()
    callback_finished = Event()
    release_callback = Event()
    join_interrupted = Event()
    shutdown_finished = Event()
    marker = KeyboardInterrupt('join interrupted')
    errors: list[BaseException] = []
    original_join = Thread.join
    interrupted = False

    def callback(_frame: FrameData) -> None:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)
        callback_finished.set()

    def interrupt_once(thread: Thread, timeout: float | None = None) -> None:
        nonlocal interrupted
        if thread.name.startswith('carla-frame-') and not interrupted:
            interrupted = True
            join_interrupted.set()
            raise marker
        original_join(thread, timeout)

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1))
    _wait(callback_started)
    monkeypatch.setattr(Thread, 'join', interrupt_once)

    def shutdown() -> None:
        try:
            dispatcher.shutdown()
        except BaseException as exception:
            errors.append(exception)
        finally:
            shutdown_finished.set()

    shutdown_thread = Thread(target=shutdown)
    shutdown_thread.start()
    _wait(join_interrupted)
    assert not shutdown_finished.is_set()

    release_callback.set()
    original_join(shutdown_thread, _WAIT_TIMEOUT)
    assert not shutdown_thread.is_alive()

    assert errors == [marker]
    assert callback_finished.is_set()
    assert dispatcher.diagnostics['scope'].completed == 1
    assert not any(thread.name.startswith('carla-frame-') for thread in enumerate())


def test_concurrent_shutdown_waiter_observes_completed_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callback_started = Event()
    callback_finished = Event()
    release_callback = Event()
    owner_joining = Event()
    release_join = Event()
    follower_waiting = Event()
    owner_finished = Event()
    follower_finished = Event()
    owner_errors: list[BaseException] = []
    follower_errors: list[BaseException] = []
    original_join = Thread.join
    owner_shutdown: Thread
    follower_shutdown: Thread

    def callback(_frame: FrameData) -> None:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)
        callback_finished.set()

    dispatcher = FrameDispatcher(
        {'scope': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1))
    _wait(callback_started)

    def hold_owner_join(thread: Thread, timeout: float | None = None) -> None:
        if thread.name.startswith('carla-frame-') and current_thread() is owner_shutdown:
            owner_joining.set()
            assert release_join.wait(_WAIT_TIMEOUT)
        original_join(thread, timeout)

    original_wait = dispatcher._condition.wait

    def observe_follower_wait(timeout: float | None = None) -> bool:
        if current_thread() is follower_shutdown:
            follower_waiting.set()
        return original_wait(timeout)

    monkeypatch.setattr(Thread, 'join', hold_owner_join)
    monkeypatch.setattr(dispatcher._condition, 'wait', observe_follower_wait)

    def owner() -> None:
        try:
            dispatcher.shutdown()
        except BaseException as exception:
            owner_errors.append(exception)
        finally:
            owner_finished.set()

    def follower() -> None:
        try:
            dispatcher.shutdown()
        except BaseException as exception:
            follower_errors.append(exception)
        finally:
            follower_finished.set()

    owner_shutdown = Thread(target=owner)
    follower_shutdown = Thread(target=follower)
    owner_shutdown.start()
    _wait(owner_joining)
    follower_shutdown.start()
    _wait(follower_waiting)
    assert not owner_finished.is_set()
    assert not follower_finished.is_set()

    release_callback.set()
    _wait(callback_finished)
    release_join.set()
    original_join(owner_shutdown, _WAIT_TIMEOUT)
    original_join(follower_shutdown, _WAIT_TIMEOUT)

    assert not owner_shutdown.is_alive()
    assert not follower_shutdown.is_alive()
    assert owner_errors == []
    assert follower_errors == []
    assert dispatcher.diagnostics['scope'].completed == 1


def test_partial_startup_failure_joins_every_started_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = RuntimeError('second worker failed to start')
    original_start = Thread.start
    original_join = Thread.join
    started: list[Thread] = []
    joined: list[Thread] = []

    def start_then_fail(thread: Thread) -> None:
        original_start(thread)
        if thread.name.startswith('carla-frame-'):
            started.append(thread)
            if len(started) == 2:
                raise marker

    def record_join(thread: Thread, timeout: float | None = None) -> None:
        if thread.name.startswith('carla-frame-'):
            joined.append(thread)
        original_join(thread, timeout)

    dispatcher = FrameDispatcher(
        {
            'first': _plan(lambda _frame: None),
            'second': _plan(lambda _frame: None),
        },
        queue_capacity=1,
        max_workers=1,
    )
    monkeypatch.setattr(Thread, 'start', start_then_fail)
    monkeypatch.setattr(Thread, 'join', record_join)

    with pytest.raises(RuntimeError, match='failed to start') as exc_info:
        dispatcher.start()

    assert exc_info.value.__cause__ is marker
    assert len(started) == 2
    assert joined == started
    assert all(not thread.is_alive() for thread in started)
    assert not any(thread.name.startswith('carla-frame-') for thread in enumerate())
    dispatcher.shutdown()
    with pytest.raises(FrameDispatcherClosed):
        dispatcher.submit(_frame(1))


def test_submission_receipts_attribute_scope_and_complete_after_execution() -> None:
    callback_started = Event()
    release_callback = Event()

    def callback(_frame: FrameData) -> None:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {'first': _plan(callback), 'second': _plan(lambda _frame: None)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    submission = dispatcher.submit(_frame(7), scopes=['first', 'second'])

    assert submission.delivery_id == 1
    first, second = submission.receipts
    assert first.delivery_id == second.delivery_id == 1
    assert first.scope == 'first'
    assert second.scope == 'second'
    assert first.frame is second.frame is submission.frame
    _wait(callback_started)
    assert not first.completed
    assert second.wait(_WAIT_TIMEOUT)
    release_callback.set()
    assert first.wait(_WAIT_TIMEOUT)

    dispatcher.shutdown()

    first.result()
    second.result()
    assert first.succeeded and second.succeeded


def test_receipt_exposes_attributed_scope_failure() -> None:
    marker = LookupError('plan failed')

    def callback(_frame: FrameData) -> None:
        raise marker

    dispatcher = FrameDispatcher(
        {'broken': _plan(callback)},
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    receipt = dispatcher.submit(_frame(4)).receipts[0]

    assert receipt.wait(_WAIT_TIMEOUT)
    assert receipt.failed
    assert isinstance(receipt.failure, FrameDispatchFailure)
    with pytest.raises(FrameDispatchFailure) as exc_info:
        receipt.result()
    assert exc_info.value is receipt.failure
    assert exc_info.value.delivery_id == receipt.delivery_id
    assert exc_info.value.original_exception is marker
    with pytest.raises(ExceptionGroup):
        dispatcher.shutdown()


def test_partial_admission_exception_exposes_only_accepted_receipts() -> None:
    blocked = Event()
    release = Event()
    first_accepted = Event()

    def second_callback(_frame: FrameData) -> None:
        blocked.set()
        assert release.wait(_WAIT_TIMEOUT)

    dispatcher = FrameDispatcher(
        {
            'first': _plan(lambda _frame: first_accepted.set()),
            'second': _plan(second_callback),
        },
        queue_capacity=1,
        max_workers=1,
    )
    dispatcher.start()
    dispatcher.submit(_frame(1), scopes=['second'])
    _wait(blocked)
    dispatcher.submit(_frame(2), scopes=['second'])
    errors: list[FrameDispatcherClosed] = []

    submitter = Thread(
        target=lambda: _capture_dispatch_close(
            dispatcher,
            _frame(3),
            ['first', 'second'],
            errors,
        )
    )
    submitter.start()
    _wait(first_accepted)

    shutdown = Thread(target=dispatcher.shutdown)
    shutdown.start()
    _join(submitter)

    assert len(errors) == 1
    assert errors[0].failed_scope == 'second'
    assert [receipt.scope for receipt in errors[0].accepted_receipts] == ['first']
    assert errors[0].accepted_receipts[0].delivery_id == errors[0].delivery_id
    assert errors[0].accepted_receipts[0].frame.frame_id == 3
    release.set()
    _join(shutdown)
    assert errors[0].accepted_receipts[0].wait(_WAIT_TIMEOUT)


def test_repeated_frame_ids_have_distinct_receipt_delivery_identities() -> None:
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=2,
        max_workers=1,
    )
    dispatcher.start()
    frame = _frame(9)
    first = dispatcher.submit(frame)
    second = dispatcher.submit(frame)
    dispatcher.shutdown()

    assert first.frame is second.frame
    assert first.frame.frame_id == second.frame.frame_id == 9
    assert first.delivery_id != second.delivery_id
    assert first.receipts[0].delivery_id == first.delivery_id
    assert second.receipts[0].delivery_id == second.delivery_id


def test_dispatcher_does_not_retain_completed_receipts() -> None:
    dispatcher = FrameDispatcher(
        {'scope': _plan(lambda _frame: None)},
        queue_capacity=1,
    )
    dispatcher.start()
    submission = dispatcher.submit(_frame(1))
    receipt = submission.receipts[0]
    receipt_ref = weakref.ref(receipt)
    assert receipt.wait(_WAIT_TIMEOUT)
    del submission
    del receipt
    gc.collect()

    dispatcher.shutdown()

    assert receipt_ref() is None


def _capture_dispatch_close(
    dispatcher: FrameDispatcher,
    frame: FrameData,
    scopes: list[str],
    errors: list[FrameDispatcherClosed],
) -> None:
    try:
        dispatcher.submit(frame, scopes=scopes)
    except FrameDispatcherClosed as exception:
        errors.append(exception)
