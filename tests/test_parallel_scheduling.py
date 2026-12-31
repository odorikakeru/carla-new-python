from threading import Barrier, Event, Lock, Thread
from threading import enumerate as enumerate_threads

import pytest

import carla_new_python.scheduling as scheduling
from carla_new_python import CallbackPhase, CallbackScope

_WAIT_TIMEOUT = 5.0


def _wait(event: Event) -> None:
    assert event.wait(_WAIT_TIMEOUT)


def _join(thread: Thread) -> None:
    thread.join(_WAIT_TIMEOUT)
    assert not thread.is_alive()


def test_independent_callbacks_overlap() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    scope.register(lambda: barrier.wait(_WAIT_TIMEOUT))
    scope.register(lambda: barrier.wait(_WAIT_TIMEOUT))

    results = scope.build_parallel_plan(max_workers=2).execute()

    assert results == (0, 1) or results == (1, 0)


def test_single_dependency_runs_before_dependent() -> None:
    scope = CallbackScope()
    prerequisite_finished = Event()

    def prerequisite() -> str:
        prerequisite_finished.set()
        return 'prerequisite'

    prerequisite_callback = scope.register(prerequisite)

    def dependent() -> str:
        assert prerequisite_finished.is_set()
        return 'dependent'

    scope.register(dependent, after=prerequisite_callback)

    assert scope.build_parallel_plan(max_workers=2).execute() == (
        'prerequisite',
        'dependent',
    )


def test_multiple_dependencies_run_before_dependent() -> None:
    scope = CallbackScope()
    barrier = Barrier(2)
    completed = [Event(), Event()]

    def prerequisite(index: int) -> str:
        barrier.wait(_WAIT_TIMEOUT)
        completed[index].set()
        return f'prerequisite-{index}'

    first = scope.register(lambda: prerequisite(0))
    second = scope.register(lambda: prerequisite(1))

    def dependent() -> str:
        assert all(event.is_set() for event in completed)
        return 'dependent'

    scope.register(dependent, after=[first, second])

    assert scope.build_parallel_plan(max_workers=2).execute() == (
        'prerequisite-0',
        'prerequisite-1',
        'dependent',
    )


def test_priority_is_applied_to_currently_ready_callbacks() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    prerequisite = scope.register(lambda: calls.append('prerequisite'), priority=0)
    scope.register(lambda: calls.append('independent'), priority=-10)
    scope.register(lambda: calls.append('dependent'), priority=10, after=prerequisite)
    scope.register(lambda: calls.append('highest-ready'), priority=5)

    scope.build_parallel_plan(max_workers=1).execute()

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

    def blocking_first() -> str:
        first_started.wait(_WAIT_TIMEOUT)
        assert release_first.wait(_WAIT_TIMEOUT)
        first_finished.set()
        return 'first-blocking'

    def completing_first() -> str:
        first_started.wait(_WAIT_TIMEOUT)
        return 'first-completing'

    def blocking_main() -> str:
        assert first_finished.is_set()
        main_started.set()
        assert release_main.wait(_WAIT_TIMEOUT)
        main_finished.set()
        return 'main-blocking'

    def last() -> str:
        assert main_finished.is_set()
        last_started.set()
        return 'last'

    scope.register(blocking_first, phase=CallbackPhase.FIRST)
    scope.register(completing_first, phase=CallbackPhase.FIRST)
    scope.register(blocking_main, phase=CallbackPhase.MAIN)
    scope.register(last, phase=CallbackPhase.LAST)
    plan = scope.build_parallel_plan(max_workers=2)
    runner = Thread(target=plan.execute)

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

    def first() -> str:
        assert second_finished.wait(_WAIT_TIMEOUT)
        return 'first'

    def second() -> str:
        second_finished.set()
        return 'second'

    first_callback = scope.register(first, priority=10)
    second_callback = scope.register(second, priority=0)
    plan = scope.build_parallel_plan(max_workers=2)

    assert plan.callbacks == (first_callback, second_callback)
    assert plan.execute() == ('first', 'second')


def test_failure_stops_submissions_drains_workers_and_propagates() -> None:
    scope = CallbackScope()
    blocker_started = Event()
    release_blocker = Event()
    blocker_finished = Event()
    failure_raised = Event()
    unsubmitted_started = Event()
    marker = RuntimeError('callback failed')

    def fail() -> None:
        assert blocker_started.wait(_WAIT_TIMEOUT)
        failure_raised.set()
        raise marker

    def blocker() -> None:
        blocker_started.set()
        assert release_blocker.wait(_WAIT_TIMEOUT)
        blocker_finished.set()

    def unsubmitted() -> None:
        unsubmitted_started.set()

    scope.register(fail, priority=2)
    scope.register(blocker, priority=1)
    scope.register(unsubmitted, priority=0)
    plan = scope.build_parallel_plan(max_workers=2)
    execution_finished = Event()
    errors: list[BaseException] = []

    def execute() -> None:
        try:
            plan.execute()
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


def test_parallel_plan_is_reusable_for_sequential_runs() -> None:
    scope = CallbackScope()
    call_count = 0
    lock = Lock()

    def callback() -> int:
        nonlocal call_count
        with lock:
            call_count += 1
            return call_count

    scope.register(callback)
    plan = scope.build_parallel_plan(max_workers=2)

    assert plan.execute() == (1,)
    assert plan.execute() == (2,)


def test_parallel_plan_rejects_an_overlapping_run() -> None:
    scope = CallbackScope()
    callback_started = Event()
    release_callback = Event()

    def callback() -> str:
        callback_started.set()
        assert release_callback.wait(_WAIT_TIMEOUT)
        return 'result'

    scope.register(callback)
    plan = scope.build_parallel_plan(max_workers=1)
    first_run = Thread(target=plan.execute)
    first_run.start()
    _wait(callback_started)

    try:
        with pytest.raises(RuntimeError, match='already executing'):
            plan.execute()
    finally:
        release_callback.set()
        _join(first_run)

    assert plan.execute() == ('result',)


def test_parallel_plan_preserves_its_graph_snapshot() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    first = scope.register(lambda: calls.append('first'), priority=0)
    second = scope.register(lambda: calls.append('second'), priority=10)
    plan = scope.build_parallel_plan(max_workers=1)

    scope.add_dependency(second, after=first)
    scope.register(lambda: calls.append('new'), priority=20)

    plan.execute()

    assert calls == ['second', 'first']
    assert plan.callbacks == (second, first)


def test_empty_plan_executes_repeatedly() -> None:
    plan = CallbackScope().build_parallel_plan(max_workers=2)

    assert plan.callbacks == ()
    assert plan.execute() == ()
    assert plan.execute() == ()


@pytest.mark.parametrize('max_workers', [0, -1])
def test_nonpositive_worker_counts_are_rejected(max_workers: int) -> None:
    with pytest.raises(ValueError, match='greater than zero'):
        CallbackScope().build_parallel_plan(max_workers=max_workers)


@pytest.mark.parametrize('max_workers', [True, 1.5, '2'])
def test_noninteger_worker_counts_are_rejected(max_workers: object) -> None:
    with pytest.raises(TypeError, match='integer'):
        CallbackScope().build_parallel_plan(max_workers=max_workers)  # type: ignore[arg-type]


def test_workers_are_cleaned_up_after_success_and_callback_failure() -> None:
    successful_scope = CallbackScope()
    successful_scope.register(lambda: None)
    successful_scope.build_parallel_plan(max_workers=1).execute()
    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())

    failing_scope = CallbackScope()

    def fail() -> None:
        raise KeyboardInterrupt('interrupted')

    failing_scope.register(fail)
    with pytest.raises(KeyboardInterrupt, match='interrupted'):
        failing_scope.build_parallel_plan(max_workers=1).execute()

    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())


def test_workers_are_cleaned_up_after_scheduler_interruption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = CallbackScope()
    callback_started = Event()
    release_callback = Event()
    callback_finished = Event()

    def callback() -> None:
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
        scope.build_parallel_plan(max_workers=1).execute()

    assert callback_finished.is_set()
    assert not any(thread.name.startswith('carla-callback') for thread in enumerate_threads())
