from threading import Barrier, Event, Lock, Thread

import pytest

import carla_new_python.proposals as proposal_runtime
from carla_new_python import (
    NO_UPDATE,
    ControllerRuntime,
    FrameData,
    Proposal,
    ProposalRuntimeClosed,
    StaleProposalError,
)
from carla_new_python.proposals import _Cell

_WAIT_TIMEOUT = 5.0


def _frame(frame_id: int) -> FrameData:
    return FrameData(frame_id=frame_id, timestamp=float(frame_id))


def _wait(event: Event) -> None:
    assert event.wait(_WAIT_TIMEOUT)


def _join(thread: Thread) -> None:
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()


def test_simple_publication_and_no_update_are_frame_scoped() -> None:
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))
    runtime.register('value', lambda frame: frame.frame_id)
    runtime.register('skip', lambda _frame: NO_UPDATE)

    assert runtime.run_frame(_frame(1)) == {'value': 1}
    assert runtime.run_frame(_frame(2)) == {'value': 2}


def test_none_payload_is_distinct_from_no_update() -> None:
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))
    runtime.register('none', lambda _frame: None)
    runtime.register('missing', lambda _frame: NO_UPDATE)

    result = runtime.run_frame(_frame(1))

    assert result == {'none': None}
    assert 'none' in result
    assert 'missing' not in result


def test_independent_proposers_publish_one_deterministic_snapshot() -> None:
    barrier = Barrier(2)
    runtime = ControllerRuntime(lambda _frame, proposals: tuple(proposals.items()))
    runtime.register('first', lambda _frame: (barrier.wait(_WAIT_TIMEOUT), 1)[1])
    runtime.register('second', lambda _frame: (barrier.wait(_WAIT_TIMEOUT), 2)[1])

    assert runtime.run_frame(_frame(4)) == (('first', 1), ('second', 2))


def test_snapshot_is_immutable() -> None:
    snapshots = []
    runtime = ControllerRuntime(lambda _frame, proposals: snapshots.append(proposals) or None)
    runtime.register('proposal', lambda _frame: 3)

    runtime.run_frame(_frame(1))

    with pytest.raises(TypeError):
        snapshots[0]._values['proposal'] = 4


def test_advanced_proposer_can_publish_before_finishing() -> None:
    proposer_finished = Event()
    release_proposer = Event()
    controller_ran = Event()
    runtime = ControllerRuntime(
        lambda _frame, proposals: (controller_ran.set(), dict(proposals))[1]
    )

    def advanced(_frame: FrameData, proposal: Proposal[str]) -> None:
        proposal.update('ready')
        _wait(controller_ran)
        assert not proposer_finished.is_set()
        assert release_proposer.wait(_WAIT_TIMEOUT)
        proposer_finished.set()

    runtime.register('advanced', advanced, mode='advanced')
    results: list[object] = []
    runner = Thread(target=lambda: results.append(runtime.run_frame(_frame(1))))
    runner.start()
    _wait(controller_ran)
    assert results == []
    release_proposer.set()
    _join(runner)

    assert results == [{'advanced': 'ready'}]
    assert proposer_finished.is_set()


def test_advanced_handle_rejects_update_after_publication_boundary() -> None:
    allow_late_update = Event()
    controller_started = Event()

    def controller(_frame: FrameData, proposals) -> dict[str, object]:
        controller_started.set()
        assert allow_late_update.wait(_WAIT_TIMEOUT)
        return dict(proposals)

    runtime = ControllerRuntime(controller)

    def advanced(_frame: FrameData, proposal: Proposal[str]) -> None:
        proposal.update('current')
        _wait(controller_started)
        with pytest.raises(StaleProposalError):
            proposal.update('late')
        allow_late_update.set()

    runtime.register('p', advanced, mode='advanced')

    assert runtime.run_frame(_frame(1)) == {'p': 'current'}


def test_advanced_handle_is_invalid_after_callback_returns() -> None:
    handles: list[Proposal[int]] = []
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))
    runtime.register('p', lambda _frame, proposal: handles.append(proposal), mode='advanced')

    assert runtime.run_frame(_frame(1)) == {}
    with pytest.raises(RuntimeError, match='no longer valid'):
        handles[0].update(1)


def test_advanced_path_skips_by_not_updating() -> None:
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))
    runtime.register('p', lambda _frame, proposal: proposal.update(NO_UPDATE), mode='advanced')

    with pytest.raises(TypeError, match='simple proposer return value'):
        runtime.run_frame(_frame(1))


def test_active_write_lease_blocks_atomic_swap_and_new_writes() -> None:
    lease_active = Event()
    release_lease = Event()
    gate_started = Event()
    open_boundary = Event()
    controller_called = Event()
    runtime = ControllerRuntime(
        lambda _frame, proposals: (controller_called.set(), dict(proposals))[1]
    )

    def advanced(_frame: FrameData, proposal: Proposal[str]) -> None:
        proposal.update('initial')
        proposal.update('published')

    runtime.register('p', advanced, mode='advanced')

    def gate(_frame: FrameData):
        gate_started.set()
        assert open_boundary.wait(_WAIT_TIMEOUT)
        return NO_UPDATE

    runtime.register('gate', gate)
    slot = runtime._slots[0]
    original_publish = runtime._publish

    def hold_lease(target_slot, generation, value, proposal) -> None:
        if value != 'published':
            original_publish(target_slot, generation, value, proposal)
            return
        original_publish(target_slot, generation, value, proposal)
        with runtime._condition:
            target_slot.write_lease = True
        proposal._ready.set()
        lease_active.set()
        assert release_lease.wait(_WAIT_TIMEOUT)
        with runtime._condition:
            target_slot.write_lease = False
            runtime._condition.notify_all()

    runtime._publish = hold_lease

    results: list[object] = []
    runner = Thread(target=lambda: results.append(runtime.run_frame(_frame(1))))
    runner.start()
    _wait(lease_active)
    _wait(gate_started)
    open_boundary.set()
    with runtime._condition:
        while not runtime._swapping:
            runtime._condition.wait(_WAIT_TIMEOUT)
    assert not controller_called.is_set()
    release_lease.set()
    _wait(controller_called)
    _join(runner)

    assert results == [{'p': 'published'}]
    assert slot.buffers[slot.read_index].value == 'published'


def test_proposer_exception_releases_slot_for_later_frames() -> None:
    expected = ValueError('proposer failed')
    should_fail = True
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))

    def proposer(_frame: FrameData) -> int:
        nonlocal should_fail
        if should_fail:
            should_fail = False
            raise expected
        return 2

    runtime.register('p', proposer)
    with pytest.raises(ValueError) as exc_info:
        runtime.run_frame(_frame(1))
    assert exc_info.value is expected
    assert runtime.run_frame(_frame(2)) == {'p': 2}


def test_same_controller_invocations_serialize() -> None:
    first_started = Event()
    release_first = Event()
    active = 0
    maximum_active = 0

    def controller(_frame: FrameData, _proposals) -> None:
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        if not first_started.is_set():
            first_started.set()
            assert release_first.wait(_WAIT_TIMEOUT)
        active -= 1

    runtime = ControllerRuntime(controller)
    outcomes: list[object] = []
    first = Thread(target=lambda: outcomes.append(runtime.run_frame(_frame(1))))
    second = Thread(target=lambda: outcomes.append(runtime.run_frame(_frame(2))))
    first.start()
    _wait(first_started)
    second.start()
    release_first.set()
    _join(first)
    _join(second)

    assert maximum_active == 1
    assert len(outcomes) == 2


def test_independent_controllers_progress_independently() -> None:
    barrier = Barrier(2)
    first = ControllerRuntime(lambda _frame, _proposals: barrier.wait(_WAIT_TIMEOUT))
    second = ControllerRuntime(lambda _frame, _proposals: barrier.wait(_WAIT_TIMEOUT))
    first_thread = Thread(target=lambda: first.run_frame(_frame(1)))
    second_thread = Thread(target=lambda: second.run_frame(_frame(1)))
    first_thread.start()
    second_thread.start()
    _join(first_thread)
    _join(second_thread)


def test_repeated_frame_ids_have_distinct_proposal_generations() -> None:
    values = iter((1, NO_UPDATE))
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))
    runtime.register('p', lambda _frame: next(values))

    assert runtime.run_frame(_frame(7)) == {'p': 1}
    assert runtime.run_frame(_frame(7)) == {}


def test_stale_controller_frame_is_rejected() -> None:
    runtime = ControllerRuntime(lambda _frame, _proposals: None)

    runtime.run_frame(_frame(10))
    with pytest.raises(StaleProposalError):
        runtime.run_frame(_frame(9))


def test_shutdown_waits_for_active_work_and_closes_runtime() -> None:
    proposer_started = Event()
    release_proposer = Event()
    shutdown_finished = Event()
    runtime = ControllerRuntime(lambda _frame, proposals: dict(proposals))

    def advanced(_frame: FrameData, proposal: Proposal[int]) -> None:
        proposal.update(1)

    runtime.register('p', advanced, mode='advanced')
    slot = runtime._slots[0]

    def hold_active_write(target_slot, generation, value, proposal) -> None:
        with runtime._condition:
            target_slot.write_lease = True
        proposer_started.set()
        assert release_proposer.wait(_WAIT_TIMEOUT)
        target_slot.buffers[1 - target_slot.read_index] = _Cell(generation, 1, value)
        with runtime._condition:
            target_slot.write_lease = False
            runtime._condition.notify_all()

    runtime._publish = hold_active_write
    errors: list[BaseException] = []

    def invoke() -> None:
        try:
            runtime.run_frame(_frame(1))
        except BaseException as exception:
            errors.append(exception)

    runner = Thread(target=invoke)
    runner.start()
    _wait(proposer_started)
    shutdown_thread = Thread(target=lambda: (runtime.shutdown(), shutdown_finished.set()))
    shutdown_thread.start()
    with runtime._condition:
        while not runtime._closed or not slot.write_lease:
            runtime._condition.wait(_WAIT_TIMEOUT)
    assert not shutdown_finished.is_set()
    release_proposer.set()
    _join(runner)
    _join(shutdown_thread)

    assert shutdown_finished.is_set()
    assert errors == []
    assert slot.buffers[slot.read_index].value == 1
    with pytest.raises(ProposalRuntimeClosed):
        runtime.run_frame(_frame(2))


def test_start_failure_before_thread_start_drains_and_resets(monkeypatch) -> None:
    original_thread = Thread
    callback_started = Event()
    release_callback = Event()
    controller_calls: list[int] = []
    startup_error = RuntimeError('start failed before starting')

    class FailingStartThread(original_thread):
        count = 0

        def __init__(self, *args, **kwargs) -> None:
            type(self).count += 1
            self.ordinal = type(self).count
            super().__init__(*args, **kwargs)

        def start(self) -> None:
            if self.ordinal == 2:
                raise startup_error
            super().start()

    monkeypatch.setattr(proposal_runtime, 'Thread', FailingStartThread)
    runtime = ControllerRuntime(
        lambda _frame, proposals: (controller_calls.append(1), dict(proposals))[1]
    )

    def first(_frame: FrameData) -> int:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)
        return 1

    runtime.register('first', first)
    runtime.register('second', lambda _frame: 2)
    invocation_errors: list[BaseException] = []

    def invoke() -> None:
        try:
            runtime.run_frame(_frame(7))
        except BaseException as exception:
            invocation_errors.append(exception)

    runner = original_thread(target=invoke)
    runner.start()
    _wait(callback_started)
    release_callback.set()
    _join(runner)

    assert invocation_errors == [startup_error]
    assert controller_calls == []
    assert not runtime._active_invocation
    assert runtime._active_threads == set()
    assert all(not slot.write_lease for slot in runtime._slots)
    with pytest.raises(StaleProposalError):
        runtime.run_frame(_frame(1))
    assert runtime.run_frame(_frame(7)) == {'first': 1, 'second': 2}


def test_start_failure_after_thread_start_drains_started_threads(monkeypatch) -> None:
    original_thread = Thread
    callbacks_started = Event()
    callbacks_started_count = 0
    callbacks_started_lock = Lock()
    release_callbacks = Event()
    controller_calls: list[int] = []
    startup_error = RuntimeError('start raised after starting')

    class StartThenFailThread(original_thread):
        count = 0

        def __init__(self, *args, **kwargs) -> None:
            type(self).count += 1
            self.ordinal = type(self).count
            super().__init__(*args, **kwargs)

        def start(self) -> None:
            super().start()
            if self.ordinal == 2:
                raise startup_error

    monkeypatch.setattr(proposal_runtime, 'Thread', StartThenFailThread)
    runtime = ControllerRuntime(
        lambda _frame, proposals: (controller_calls.append(1), dict(proposals))[1]
    )

    def proposer(value: int):
        def callback(_frame: FrameData) -> int:
            nonlocal callbacks_started_count
            with callbacks_started_lock:
                callbacks_started_count += 1
                if callbacks_started_count == 2:
                    callbacks_started.set()
            assert release_callbacks.wait(_WAIT_TIMEOUT)
            return value

        return callback

    runtime.register('first', proposer(1))
    runtime.register('second', proposer(2))
    invocation_errors: list[BaseException] = []

    def invoke() -> None:
        try:
            runtime.run_frame(_frame(7))
        except BaseException as exception:
            invocation_errors.append(exception)

    runner = original_thread(target=invoke)
    runner.start()
    _wait(callbacks_started)
    release_callbacks.set()
    _join(runner)

    assert invocation_errors == [startup_error]
    assert controller_calls == []
    assert not runtime._active_invocation
    assert runtime._active_threads == set()
    assert all(not slot.write_lease for slot in runtime._slots)
    with pytest.raises(StaleProposalError):
        runtime.run_frame(_frame(1))
    assert runtime.run_frame(_frame(7)) == {'first': 1, 'second': 2}


def test_shutdown_drains_accepted_publication_and_rejects_new_admissions() -> None:
    publication_entered = Event()
    release_publication = Event()
    shutdown_finished = Event()
    controller_calls: list[int] = []
    runtime = ControllerRuntime(
        lambda _frame, proposals: (controller_calls.append(1), dict(proposals))[1]
    )
    original_publish = runtime._publish

    def paused_publish(slot, generation, value, proposal) -> None:
        publication_entered.set()
        assert release_publication.wait(_WAIT_TIMEOUT)
        original_publish(slot, generation, value, proposal)

    runtime._publish = paused_publish
    runtime.register('p', lambda _frame: 1)
    results: list[object] = []
    invocation_errors: list[BaseException] = []

    def invoke() -> None:
        try:
            results.append(runtime.run_frame(_frame(1)))
        except BaseException as exception:
            invocation_errors.append(exception)

    runner = Thread(target=invoke)
    runner.start()
    _wait(publication_entered)
    shutdown_thread = Thread(target=lambda: (runtime.shutdown(), shutdown_finished.set()))
    shutdown_thread.start()
    with runtime._condition:
        while not runtime._closed:
            runtime._condition.wait(_WAIT_TIMEOUT)

    with pytest.raises(ProposalRuntimeClosed):
        runtime.run_frame(_frame(2))
    with pytest.raises(ProposalRuntimeClosed):
        runtime.register('later', lambda _frame: 3)
    assert not shutdown_finished.is_set()

    release_publication.set()
    _join(runner)
    _join(shutdown_thread)
    runtime.shutdown()

    assert results == [{'p': 1}]
    assert invocation_errors == []
    assert controller_calls == [1]
    assert shutdown_finished.is_set()
    with pytest.raises(ProposalRuntimeClosed):
        runtime.run_frame(_frame(2))
    with pytest.raises(ProposalRuntimeClosed):
        runtime.register('later', lambda _frame: 3)


def test_callback_controller_and_cleanup_failures_are_all_preserved(monkeypatch) -> None:
    original_thread = Thread
    callback_error = ValueError('callback failed')
    controller_error = LookupError('controller failed')
    cleanup_error = RuntimeError('join interrupted')

    class InterruptedJoinThread(original_thread):
        failed_join = False

        def join(self, timeout=None) -> None:
            if self.name.startswith('carla-proposer-') and not type(self).failed_join:
                type(self).failed_join = True
                raise cleanup_error
            super().join(timeout)

    monkeypatch.setattr(proposal_runtime, 'Thread', InterruptedJoinThread)
    runtime = ControllerRuntime(lambda _frame, _proposals: (_ for _ in ()).throw(controller_error))
    runtime.register('p', lambda _frame: (_ for _ in ()).throw(callback_error))

    with pytest.raises(ExceptionGroup) as exc_info:
        runtime.run_frame(_frame(1))

    assert exc_info.value.exceptions == (controller_error, cleanup_error, callback_error)
    assert not runtime._active_invocation
    assert runtime._active_threads == set()
    runtime.shutdown()


def test_teardown_reports_but_does_not_clear_active_write_lease() -> None:
    runtime = ControllerRuntime(lambda _frame, _proposals: None)
    runtime.register('p', lambda _frame: NO_UPDATE)
    generation = runtime._begin_invocation(_frame(1))
    slot = runtime._slots[0]
    slot.write_lease = True

    with pytest.raises(RuntimeError, match='active write leases'):
        runtime._end_invocation()

    assert slot.write_lease
    assert not runtime._active_invocation
    slot.write_lease = False
    assert generation == runtime._generation
