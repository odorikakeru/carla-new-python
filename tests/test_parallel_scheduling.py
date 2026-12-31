from concurrent.futures import ALL_COMPLETED, Future
from concurrent.futures import wait as wait_for_futures
from threading import Barrier, Event, Lock, Thread
from threading import enumerate as enumerate_threads

import pytest

import carla_new_python.scheduling as scheduling
from carla_new_python import CallbackPhase, CallbackScope, FrameData

_WAIT_TIMEOUT = 5.0
FRAME = FrameData(frame_id=7, timestamp=1.5)


def _wait(event: Event) -> None:
    assert event.wait(_WAIT_TIMEOUT)


def _join(thread: Thread) -> None:
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()


def test_independent_callbacks_overlap() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    scope.register(lambda _frame: barrier.wait(_WAIT_TIMEOUT))
    scope.register(lambda _frame: barrier.wait(_WAIT_TIMEOUT))

    results = scope.build_schedule().execute(FRAME, max_workers=2)

    assert results == (0, 1) or results == (1, 0)


def test_parallel_execution_is_the_default() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    scope.register(lambda _frame: barrier.wait(_WAIT_TIMEOUT))
    scope.register(lambda _frame: barrier.wait(_WAIT_TIMEOUT))

    scope.build_schedule().execute(FRAME)


def test_single_worker_serializes_callbacks_through_the_unified_api() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda _frame: calls.append('high'), priority=10)
    scope.register(lambda _frame: calls.append('low'), priority=-10)

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls == ['high', 'low']


def test_single_dependency_runs_before_dependent() -> None:
    scope = CallbackScope()
    prerequisite_finished = Event()

    def prerequisite(_frame: FrameData) -> str:
        prerequisite_finished.set()
        return 'prerequisite'

    prerequisite_callback = scope.register(prerequisite)

    def dependent(_frame: FrameData) -> str:
        assert prerequisite_finished.is_set()
        return 'dependent'

    scope.register(dependent, after=prerequisite_callback)

    assert scope.build_schedule().execute(FRAME, max_workers=2) == (
        'prerequisite',
        'dependent',
    )


def test_multiple_dependencies_run_before_dependent() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    completed = [Event(), Event()]

    def prerequisite(frame: FrameData, index: int) -> str:
        assert frame is FRAME
        barrier.wait(_WAIT_TIMEOUT)
        completed[index].set()
        return f'prerequisite-{index}'

    first = scope.register(lambda frame: prerequisite(frame, 0))
    second = scope.register(lambda frame: prerequisite(frame, 1))

    def dependent(frame: FrameData) -> str:
        assert frame is FRAME
        assert all(event.is_set() for event in completed)
        return 'dependent'

    scope.register(dependent, after=[first, second])

    assert scope.build_schedule().execute(FRAME, max_workers=2) == (
        'prerequisite-0',
        'prerequisite-1',
        'dependent',
    )


def test_priority_is_applied_to_currently_ready_callbacks() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    prerequisite = scope.register(
        lambda _frame: calls.append('prerequisite'),
        priority=0,
    )
    scope.register(lambda _frame: calls.append('independent'), priority=-10)
    scope.register(lambda _frame: calls.append('dependent'), priority=10, after=prerequisite)
    scope.register(lambda _frame: calls.append('highest-ready'), priority=5)

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls == ['highest-ready', 'prerequisite', 'dependent', 'independent']


def test_phase_barriers_prevent_later_callback_start() -> None:
    scope = CallbackScope()
    first_started = Barrier(3)
    release_first = Event()
    first_finished = Event()
    main_started = Event()
    release_main = Event()
    main_finished = Event()
    last_started = Event()

    def blocking_first(_frame: FrameData) -> str:
        first_started.wait(_WAIT_TIMEOUT)
        assert release_first.wait(_WAIT_TIMEOUT)
        first_finished.set()
        return 'first-blocking'

    def completing_first(_frame: FrameData) -> str:
        first_started.wait(_WAIT_TIMEOUT)
        return 'first-completing'

    def blocking_main(_frame: FrameData) -> str:
        assert first_finished.is_set()
        main_started.set()
        assert release_main.wait(_WAIT_TIMEOUT)
        main_finished.set()
        return 'main-blocking'

    def last(_frame: FrameData) -> str:
        assert main_finished.is_set()
        last_started.set()
        return 'last'

    scope.register(blocking_first, phase=CallbackPhase.FIRST)
    scope.register(completing_first, phase=CallbackPhase.FIRST)
    scope.register(blocking_main, phase=CallbackPhase.MAIN)
    scope.register(last, phase=CallbackPhase.LAST)
    plan = scope.build_schedule()
    runner = Thread(target=lambda: plan.execute(FRAME, max_workers=2))

    runner.start()
    first_started.wait(_WAIT_TIMEOUT)
    assert not main_started.wait(0.05)
    release_first.set()
    _wait(main_started)
    assert not last_started.wait(0.05)
    release_main.set()
    _join(runner)

    assert last_started.is_set()


def test_results_follow_plan_order_not_completion_order() -> None:
    scope = CallbackScope()
    second_finished = Event()

    def first(_frame: FrameData) -> str:
        assert second_finished.wait(_WAIT_TIMEOUT)
        return 'first'

    def second(_frame: FrameData) -> str:
        second_finished.set()
        return 'second'

    first_callback = scope.register(first, priority=10)
    second_callback = scope.register(second, priority=0)
    plan = scope.build_schedule()

    assert plan.callbacks == (first_callback, second_callback)
    assert plan.execute(FRAME, max_workers=2) == ('first', 'second')


def test_failure_stops_submissions_drains_workers_and_propagates() -> None:
    scope = CallbackScope()
    blocker_started = Event()
    release_blocker = Event()
    blocker_finished = Event()
    failure_raised = Event()
    unsubmitted_started = Event()
    marker = RuntimeError('callback failed')

    def fail(_frame: FrameData) -> None:
        assert blocker_started.wait(_WAIT_TIMEOUT)
        failure_raised.set()
        raise marker

    def blocker(_frame: FrameData) -> None:
        blocker_started.set()
        assert release_blocker.wait(_WAIT_TIMEOUT)
        blocker_finished.set()

    def unsubmitted(_frame: FrameData) -> None:
        unsubmitted_started.set()

    scope.register(fail, priority=2)
    scope.register(blocker, priority=1)
    scope.register(unsubmitted, priority=0)
    plan = scope.build_schedule()
    execution_finished = Event()
    errors: list[BaseException] = []

    def execute() -> None:
        try:
            plan.execute(FRAME, max_workers=2)
        except BaseException as exception:
            errors.append(exception)
        finally:
            execution_finished.set()

    runner = Thread(target=execute)
    runner.start()
    _wait(failure_raised)

    assert not unsubmitted_started.wait(0.05)
    assert not execution_finished.wait(0.05)
    release_blocker.set()
    _join(runner)

    assert blocker_finished.is_set()
    assert errors == [marker]
    assert not unsubmitted_started.is_set()
    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())


def test_success_and_failure_in_one_completion_batch_fail_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = CallbackScope()
    callbacks_started = Barrier(2)
    blocker_started = Event()
    release_blocker = Event()
    blocker_finished = Event()
    dependent_started = Event()
    unsubmitted_started = Event()
    draining_started = Event()
    marker = RuntimeError('callback failed')

    def fail(_frame: FrameData) -> None:
        callbacks_started.wait(_WAIT_TIMEOUT)
        raise marker

    def succeed(_frame: FrameData) -> str:
        callbacks_started.wait(_WAIT_TIMEOUT)
        return 'success'

    def blocker(_frame: FrameData) -> None:
        blocker_started.set()
        assert release_blocker.wait(_WAIT_TIMEOUT)
        blocker_finished.set()

    def unsubmitted(_frame: FrameData) -> None:
        unsubmitted_started.set()

    def dependent(_frame: FrameData) -> None:
        dependent_started.set()

    failed_callback = scope.register(fail, priority=4)
    successful_callback = scope.register(succeed, priority=3)
    blocking_callback = scope.register(blocker, priority=2)
    scope.register(unsubmitted, priority=1)
    scope.register(dependent, priority=100, after=successful_callback)
    plan = scope.build_schedule()
    batch_indices = {
        plan.callbacks.index(failed_callback),
        plan.callbacks.index(successful_callback),
    }
    blocker_index = plan.callbacks.index(blocking_callback)
    batch_observed = False

    def controlled_wait(
        futures: dict[Future[object], int],
        *,
        return_when: str = ALL_COMPLETED,
    ) -> tuple[set[Future[object]], set[Future[object]]]:
        nonlocal batch_observed
        future_set = set(futures)
        if not batch_observed:
            batch_observed = True
            batch = {future for future, index in futures.items() if index in batch_indices}
            done, not_done = wait_for_futures(batch, return_when=ALL_COMPLETED)
            _wait(blocker_started)
            return done, not_done | (future_set - batch)

        assert set(futures.values()) == {blocker_index}
        draining_started.set()
        assert not blocker_finished.is_set()
        release_blocker.set()
        return wait_for_futures(futures, return_when=return_when)

    monkeypatch.setattr(scheduling, 'wait', controlled_wait)

    with pytest.raises(RuntimeError, match='callback failed') as exc_info:
        plan.execute(FRAME, max_workers=3)

    assert exc_info.value is marker
    assert batch_observed
    assert draining_started.is_set()
    assert blocker_finished.is_set()
    assert not dependent_started.is_set()
    assert not unsubmitted_started.is_set()


def test_plan_is_reusable_for_sequential_runs() -> None:
    scope = CallbackScope()
    call_count = 0
    lock = Lock()

    def callback(frame: FrameData) -> int:
        nonlocal call_count
        assert frame is FRAME
        with lock:
            call_count += 1
            return call_count

    scope.register(callback)
    plan = scope.build_schedule()

    assert plan.execute(FRAME, max_workers=2) == (1,)
    assert plan.execute(FRAME, max_workers=2) == (2,)


def test_plan_rejects_an_overlapping_run() -> None:
    scope = CallbackScope()
    callback_started = Event()
    release_callback = Event()

    def callback(_frame: FrameData) -> str:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)
        return 'result'

    scope.register(callback)
    plan = scope.build_schedule()
    first_run = Thread(target=lambda: plan.execute(FRAME, max_workers=1))
    first_run.start()
    _wait(callback_started)

    try:
        with pytest.raises(RuntimeError, match='already executing'):
            plan.execute(FRAME, max_workers=1)
    finally:
        release_callback.set()
        _join(first_run)

    assert plan.execute(FRAME, max_workers=1) == ('result',)


def test_plan_preserves_its_graph_snapshot() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    first = scope.register(lambda _frame: calls.append('first'), priority=0)
    second = scope.register(lambda _frame: calls.append('second'), priority=10)
    plan = scope.build_schedule()

    scope.add_dependency(second, after=first)
    scope.register(lambda _frame: calls.append('new'), priority=20)

    plan.execute(FRAME, max_workers=1)

    assert calls == ['second', 'first']
    assert plan.callbacks == (second, first)


def test_empty_plan_executes_repeatedly() -> None:
    plan = CallbackScope().build_schedule()

    assert plan.callbacks == ()
    assert plan.execute(FRAME) == ()
    assert plan.execute(FRAME) == ()


@pytest.mark.parametrize('max_workers', [0, -1])
def test_nonpositive_worker_counts_are_rejected(max_workers: int) -> None:
    with pytest.raises(ValueError, match='greater than zero'):
        CallbackScope().build_schedule().execute(FRAME, max_workers=max_workers)


@pytest.mark.parametrize('max_workers', [True, 1.5, '2'])
def test_noninteger_worker_counts_are_rejected(max_workers: object) -> None:
    with pytest.raises(TypeError, match='integer'):
        CallbackScope().build_schedule().execute(
            FRAME,
            max_workers=max_workers,  # type: ignore[arg-type]
        )


def test_workers_are_cleaned_up_after_success_and_callback_failure() -> None:
    successful_scope = CallbackScope()
    successful_scope.register(lambda _frame: None)
    successful_scope.build_schedule().execute(FRAME, max_workers=1)
    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())

    failing_scope = CallbackScope()

    def fail(_frame: FrameData) -> None:
        raise KeyboardInterrupt('interrupted')

    failing_scope.register(fail)
    with pytest.raises(KeyboardInterrupt, match='interrupted'):
        failing_scope.build_schedule().execute(FRAME, max_workers=1)

    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())


def test_workers_are_cleaned_up_after_scheduler_interruption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = CallbackScope()
    callback_started = Event()
    release_callback = Event()
    callback_finished = Event()

    def callback(_frame: FrameData) -> None:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)
        callback_finished.set()

    def interrupt_wait(*_args: object, **_kwargs: object) -> set[object]:
        _wait(callback_started)
        release_callback.set()
        raise KeyboardInterrupt

    scope.register(callback)
    monkeypatch.setattr(scheduling, 'wait', interrupt_wait)

    with pytest.raises(KeyboardInterrupt):
        scope.build_schedule().execute(FRAME, max_workers=1)

    assert callback_finished.is_set()
    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())


def test_worker_override_does_not_mutate_plan_or_later_executions() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    calls = 0

    def callback(frame: FrameData) -> int:
        nonlocal calls
        assert frame is FRAME
        calls += 1
        if calls > 2:
            return barrier.wait(_WAIT_TIMEOUT)
        return calls

    first = scope.register(callback)
    second = scope.register(callback)
    plan = scope.build_schedule()

    assert plan.execute(FRAME, max_workers=1) == (1, 2)
    assert plan.callbacks == (first, second)

    results = plan.execute(FRAME)

    assert sorted(results) == [0, 1]
    assert plan.callbacks == (first, second)


def test_all_callbacks_receive_identical_frame_object() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    received: list[FrameData] = []
    prerequisite_finished = Event()

    def independent(frame: FrameData) -> None:
        received.append(frame)
        barrier.wait(_WAIT_TIMEOUT)

    first = scope.register(independent)
    second = scope.register(independent)

    def dependent(frame: FrameData) -> None:
        assert first is not second
        assert prerequisite_finished.is_set()
        received.append(frame)

    dependent_callback = scope.register(dependent, after=[first, second])

    def mark_finished(frame: FrameData) -> None:
        assert frame is FRAME
        prerequisite_finished.set()

    finished = scope.register(mark_finished, after=[first, second], priority=10)
    scope.add_dependency(dependent_callback, after=finished)
    scope.build_schedule().execute(FRAME, max_workers=2)

    assert received == [FRAME, FRAME, FRAME]
    assert all(frame is FRAME for frame in received)


def test_plan_reuse_with_different_frame_objects() -> None:
    scope = CallbackScope()
    received: list[FrameData] = []

    def callback(frame: FrameData) -> int:
        received.append(frame)
        return frame.frame_id

    scope.register(callback)
    plan = scope.build_schedule()
    first = FrameData(frame_id=10, timestamp=1.0)
    second = FrameData(frame_id=11, timestamp=1.1)

    assert plan.execute(first, max_workers=1) == (10,)
    assert plan.execute(second, max_workers=1) == (11,)
    assert received == [first, second]
    assert received[0] is first
    assert received[1] is second
