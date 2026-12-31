import pytest

from carla_new_python import (
    CallbackGraphError,
    CallbackPhase,
    CallbackScope,
    FrameData,
    RegisteredCallback,
)

FRAME = FrameData(frame_id=7, timestamp=1.5)


def test_registration_and_execution() -> None:
    scope = CallbackScope()
    calls: list[str] = []

    @scope.callback()
    def first(_frame: FrameData) -> str:
        calls.append('first')
        return 'result'

    assert first(FRAME) == 'result'
    assert scope.build_schedule().execute(FRAME, max_workers=1) == ('result',)
    assert calls == ['first', 'first']


def test_higher_priority_runs_before_lower_priority() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda _frame: calls.append('low'), priority=-3)
    scope.register(lambda _frame: calls.append('high'), priority=7)
    scope.register(lambda _frame: calls.append('default'))

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls == ['high', 'default', 'low']


def test_same_function_can_be_registered_more_than_once() -> None:
    scope = CallbackScope()
    calls: list[str] = []

    def callback(_frame: FrameData) -> None:
        calls.append('callback')

    first = scope.register(callback)
    second = scope.register(callback)
    scope.add_dependency(second, after=first)

    plan = scope.build_schedule()
    plan.execute(FRAME, max_workers=1)

    assert first is not second
    assert plan.callbacks == (first, second)
    assert calls == ['callback', 'callback']


def test_same_function_registrations_keep_independent_options() -> None:
    scope = CallbackScope()
    calls: list[str] = []

    def callback(_frame: FrameData) -> None:
        calls.append('callback')

    first = scope.register(callback, priority=-5, phase=CallbackPhase.FIRST)
    second = scope.register(callback, priority=8, phase=CallbackPhase.MAIN)
    plan = scope.build_schedule()
    plan.execute(FRAME, max_workers=1)

    assert plan.callbacks == (first, second)
    assert first.priority == -5
    assert second.priority == 8
    assert calls == ['callback', 'callback']


def test_bound_methods_from_different_instances_are_independent() -> None:
    scope = CallbackScope()
    calls: list[str] = []

    class Recorder:
        def __init__(self, name: str) -> None:
            self.name = name

        def record(self, _frame: FrameData) -> None:
            calls.append(self.name)

    first = scope.register(Recorder('first').record)
    second = scope.register(Recorder('second').record)
    scope.add_dependency(second, after=first)

    plan = scope.build_schedule()
    plan.execute(FRAME, max_workers=1)

    assert first is not second
    assert plan.callbacks == (first, second)
    assert calls == ['first', 'second']


def test_equal_priority_order_is_not_part_of_contract() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda _frame: calls.append('one'), priority=4)
    scope.register(lambda _frame: calls.append('two'), priority=4)

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert sorted(calls) == ['one', 'two']


def test_phase_barriers_precede_priority() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda _frame: calls.append('last'), priority=100, phase=CallbackPhase.LAST)
    scope.register(lambda _frame: calls.append('main'), priority=100, phase=CallbackPhase.MAIN)
    scope.register(lambda _frame: calls.append('first'), priority=-100, phase=CallbackPhase.FIRST)

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls == ['first', 'main', 'last']


def test_single_dependency_precedes_dependent_despite_priority() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    prerequisite = scope.register(
        lambda _frame: calls.append('prerequisite'),
        priority=-10,
    )
    scope.register(lambda _frame: calls.append('dependent'), priority=10, after=prerequisite)

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls == ['prerequisite', 'dependent']


def test_priority_only_applies_to_currently_ready_callbacks() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    prerequisite = scope.register(
        lambda _frame: calls.append('prerequisite'),
        priority=-10,
    )
    scope.register(lambda _frame: calls.append('independent'), priority=0)
    scope.register(lambda _frame: calls.append('dependent'), priority=10, after=prerequisite)

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls == ['independent', 'prerequisite', 'dependent']


def test_multiple_dependencies_complete_before_dependent() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    first = scope.register(lambda _frame: calls.append('first'))
    second = scope.register(lambda _frame: calls.append('second'))
    scope.register(lambda _frame: calls.append('dependent'), after=[first, second])

    scope.build_schedule().execute(FRAME, max_workers=1)

    assert calls.index('first') < calls.index('dependent')
    assert calls.index('second') < calls.index('dependent')


@pytest.mark.parametrize('cycle_length', [1, 3])
def test_circular_dependency_is_rejected(cycle_length: int) -> None:
    scope = CallbackScope()
    callbacks = [scope.register(lambda _frame: None) for _ in range(cycle_length)]
    for index, callback in enumerate(callbacks):
        scope.add_dependency(callback, after=callbacks[(index + 1) % cycle_length])

    with pytest.raises(CallbackGraphError, match='circular'):
        scope.build_schedule()


def test_dependencies_on_callbacks_from_another_scope_are_rejected() -> None:
    first_scope = CallbackScope()
    second_scope = CallbackScope()
    dependency = first_scope.register(lambda _frame: None)
    second_scope.register(lambda _frame: None, after=dependency)

    with pytest.raises(CallbackGraphError, match='another scope'):
        second_scope.build_schedule()


def test_dependency_on_later_phase_is_rejected() -> None:
    scope = CallbackScope()
    later = scope.register(lambda _frame: None, phase=CallbackPhase.LAST)
    scope.register(lambda _frame: None, phase=CallbackPhase.FIRST, after=later)

    with pytest.raises(CallbackGraphError, match='later phase'):
        scope.build_schedule()


def test_dependency_on_unregistered_handle_is_rejected_during_plan_build() -> None:
    scope = CallbackScope()
    unregistered = RegisteredCallback(lambda _frame: None, 0, CallbackPhase.MAIN, scope)
    scope.register(lambda _frame: None, after=unregistered)

    with pytest.raises(CallbackGraphError, match='unregistered'):
        scope.build_schedule()


@pytest.mark.parametrize('invalid', ['callback', 42, object()])
def test_malformed_after_is_rejected_during_registration(invalid: object) -> None:
    scope = CallbackScope()

    with pytest.raises(TypeError, match='after.*registration handle'):
        scope.register(lambda _frame: None, after=invalid)  # type: ignore[arg-type]


def test_malformed_after_item_is_rejected_during_registration() -> None:
    scope = CallbackScope()

    with pytest.raises(TypeError, match=r'item 1 has type str'):
        scope.register(
            lambda _frame: None,
            after=[scope.register(lambda _frame: None), 'callback'],  # type: ignore[list-item]
        )


def test_decorator_validates_after_when_created() -> None:
    scope = CallbackScope()

    with pytest.raises(TypeError, match='after.*registration handle'):
        scope.callback(after='callback')  # type: ignore[arg-type]


def test_scopes_have_independent_scheduling_state() -> None:
    first_scope = CallbackScope()
    second_scope = CallbackScope()
    first_calls: list[str] = []
    second_calls: list[str] = []
    first_scope.register(lambda _frame: first_calls.append('first'))
    second_scope.register(lambda _frame: second_calls.append('second'))

    first_scope.build_schedule().execute(FRAME, max_workers=1)

    assert first_calls == ['first']
    assert second_calls == []
    second_scope.build_schedule().execute(FRAME, max_workers=1)
    assert second_calls == ['second']


def test_callback_exceptions_propagate() -> None:
    scope = CallbackScope()

    def fail(_frame: FrameData) -> None:
        raise RuntimeError('callback failed')

    scope.register(fail)

    with pytest.raises(RuntimeError, match='callback failed'):
        scope.build_schedule().execute(FRAME, max_workers=1)


def test_existing_plan_preserves_order_after_graph_changes() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    first = scope.register(lambda _frame: calls.append('first'), priority=0)
    second = scope.register(lambda _frame: calls.append('second'), priority=10)
    original_plan = scope.build_schedule()

    scope.register(lambda _frame: calls.append('new'), priority=20)
    scope.add_dependency(second, after=first)
    updated_plan = scope.build_schedule()

    original_plan.execute(FRAME, max_workers=1)
    assert calls == ['second', 'first']

    calls.clear()
    updated_plan.execute(FRAME, max_workers=1)
    assert calls == ['new', 'first', 'second']


def test_frame_data_is_frozen_and_slotted() -> None:
    frame = FrameData(frame_id=12, timestamp=3.5)

    with pytest.raises(AttributeError):
        frame.frame_id = 13  # type: ignore[misc]
    with pytest.raises(AttributeError):
        frame.extra = 'value'  # type: ignore[attr-defined]


def test_zero_argument_callback_is_not_adapted() -> None:
    scope = CallbackScope()

    def callback() -> None:
        raise AssertionError('zero-argument callback should not run')

    scope.register(callback)  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        scope.build_schedule().execute(FRAME, max_workers=1)
