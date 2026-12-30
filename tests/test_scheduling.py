import pytest

from carla_new_python import CallbackGraphError, CallbackPhase, CallbackScope


def test_registration_and_execution() -> None:
    scope = CallbackScope()
    calls: list[str] = []

    @scope.callback()
    def first() -> str:
        calls.append('first')
        return 'result'

    assert first() == 'result'
    assert scope.build_schedule().execute() == ('result',)
    assert calls == ['first', 'first']


def test_higher_priority_runs_before_lower_priority() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda: calls.append('low'), priority=-3)
    scope.register(lambda: calls.append('high'), priority=7)
    scope.register(lambda: calls.append('default'))

    scope.build_schedule().execute()

    assert calls == ['high', 'default', 'low']


def test_equal_priority_order_is_not_part_of_contract() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda: calls.append('one'), priority=4)
    scope.register(lambda: calls.append('two'), priority=4)

    scope.build_schedule().execute()

    assert sorted(calls) == ['one', 'two']


def test_phase_barriers_precede_priority() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    scope.register(lambda: calls.append('last'), priority=100, phase=CallbackPhase.LAST)
    scope.register(lambda: calls.append('main'), priority=100, phase=CallbackPhase.MAIN)
    scope.register(lambda: calls.append('first'), priority=-100, phase=CallbackPhase.FIRST)

    scope.build_schedule().execute()

    assert calls == ['first', 'main', 'last']


def test_single_dependency_precedes_dependent_despite_priority() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    prerequisite = scope.register(lambda: calls.append('prerequisite'), priority=-10)
    scope.register(lambda: calls.append('dependent'), priority=10, after=prerequisite)

    scope.build_schedule().execute()

    assert calls == ['prerequisite', 'dependent']


def test_multiple_dependencies_complete_before_dependent() -> None:
    scope = CallbackScope()
    calls: list[str] = []
    first = scope.register(lambda: calls.append('first'))
    second = scope.register(lambda: calls.append('second'))
    scope.register(lambda: calls.append('dependent'), after=[first, second])

    scope.build_schedule().execute()

    assert calls.index('first') < calls.index('dependent')
    assert calls.index('second') < calls.index('dependent')


@pytest.mark.parametrize('cycle_length', [1, 3])
def test_circular_dependency_is_rejected(cycle_length: int) -> None:
    scope = CallbackScope()
    callbacks = [scope.register(lambda: None) for _ in range(cycle_length)]
    for index, callback in enumerate(callbacks):
        scope.add_dependency(callback, after=callbacks[(index + 1) % cycle_length])

    with pytest.raises(CallbackGraphError, match='circular'):
        scope.build_schedule()


def test_dependencies_on_callbacks_from_another_scope_are_rejected() -> None:
    first_scope = CallbackScope()
    second_scope = CallbackScope()
    dependency = first_scope.register(lambda: None)
    second_scope.register(lambda: None, after=dependency)

    with pytest.raises(CallbackGraphError, match='another scope'):
        second_scope.build_schedule()


def test_dependency_on_later_phase_is_rejected() -> None:
    scope = CallbackScope()
    later = scope.register(lambda: None, phase=CallbackPhase.LAST)
    scope.register(lambda: None, phase=CallbackPhase.FIRST, after=later)

    with pytest.raises(CallbackGraphError, match='later phase'):
        scope.build_schedule()


def test_unknown_or_unregistered_dependency_is_rejected() -> None:
    scope = CallbackScope()

    def not_registered() -> None:
        pass

    scope.register(lambda: None, after=not_registered)  # type: ignore[arg-type]

    with pytest.raises(CallbackGraphError, match='unknown or unregistered'):
        scope.build_schedule()


def test_scopes_have_independent_scheduling_state() -> None:
    first_scope = CallbackScope()
    second_scope = CallbackScope()
    first_calls: list[str] = []
    second_calls: list[str] = []
    first_scope.register(lambda: first_calls.append('first'))
    second_scope.register(lambda: second_calls.append('second'))

    first_scope.build_schedule().execute()

    assert first_calls == ['first']
    assert second_calls == []
    second_scope.build_schedule().execute()
    assert second_calls == ['second']


def test_callback_exceptions_propagate() -> None:
    scope = CallbackScope()

    def fail() -> None:
        raise RuntimeError('callback failed')

    scope.register(fail)

    with pytest.raises(RuntimeError, match='callback failed'):
        scope.build_schedule().execute()
