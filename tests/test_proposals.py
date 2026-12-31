from threading import Barrier, Event, Thread

import pytest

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
        with runtime._condition:
            target_slot.write_lease = True
        lease_active.set()
        assert release_lease.wait(_WAIT_TIMEOUT)
        write_index = 1 - target_slot.read_index
        target_slot.buffers[write_index] = _Cell(generation, 2, value)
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
