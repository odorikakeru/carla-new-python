import sys
import threading

import pytest

from carla_new_python import (
    CallbackScope,
    ControllerRuntime,
    FrameDispatcher,
    FrameOrchestrator,
    NativeFrameIngress,
    NativeIngressOutcome,
)

_INITIAL_GIL_STATE = sys._is_gil_enabled()
native = pytest.importorskip('carla_native_ingress')

_WAIT_TIMEOUT_MS = 5_000


def _source(
    capacity: int,
    producers: int,
    frames_per_producer: int,
    *,
    startup_failure_after: int = -1,
):
    return native.SyntheticFrameSource(
        capacity,
        producers,
        frames_per_producer,
        startup_failure_after,
    )


def test_single_producer_preserves_fifo_frame_identity() -> None:
    source = _source(2, 1, 6)
    source.start()

    records = [source.take() for _ in range(6)]
    assert [record.frame_id for record in records] == list(range(6))
    assert all(record.timestamp >= 0.0 for record in records)
    assert source.wait_for_quiescence(_WAIT_TIMEOUT_MS)
    source.stop()

    diagnostics = source.diagnostics()
    assert diagnostics.accepted == diagnostics.transferred == 6
    assert diagnostics.queue_depth == 0
    assert diagnostics.active_producers == 0
    assert diagnostics.state == 'stopped'


def test_concurrent_producers_are_bounded_and_globally_ordered() -> None:
    producer_count = 4
    frames_per_producer = 20
    total = producer_count * frames_per_producer
    source = _source(3, producer_count, frames_per_producer)
    source.start()

    records = [source.take() for _ in range(total)]

    assert [record.frame_id for record in records] == list(range(total))
    assert source.wait_for_quiescence(_WAIT_TIMEOUT_MS)
    diagnostics = source.diagnostics()
    assert diagnostics.peak_waiting_admissions > 0
    source.stop()
    assert source.diagnostics().active_producers == 0


def test_stop_wakes_blocked_admission_and_retains_accepted_records() -> None:
    source = _source(2, 1, 5)
    source.start()
    assert source.wait_for_blocked_admission(_WAIT_TIMEOUT_MS)
    accepted_before_stop = source.diagnostics().accepted

    source.stop()

    remaining = []
    while (record := source.take()) is not None:
        remaining.append(record)
    diagnostics = source.diagnostics()
    assert accepted_before_stop == 2
    assert len(remaining) == accepted_before_stop
    assert diagnostics.accepted == diagnostics.transferred == accepted_before_stop
    assert diagnostics.rejected == 1
    assert diagnostics.waiting_admissions == 0


def test_stop_wakes_a_blocked_take_after_queue_drains() -> None:
    source = _source(1, 1, 0)
    source.start()
    took: list[object] = []
    taking = threading.Event()

    def take() -> None:
        taking.set()
        took.append(source.take())

    worker = threading.Thread(target=take)
    worker.start()
    assert taking.wait(5)
    source.stop()
    worker.join(5)

    assert not worker.is_alive()
    assert took == [None]


def test_partial_native_startup_failure_cleans_started_producers() -> None:
    source = _source(1, 3, 4, startup_failure_after=1)

    with pytest.raises(RuntimeError, match='synthetic producer startup failure'):
        source.start()

    source.stop()
    diagnostics = source.diagnostics()
    assert diagnostics.state == 'stopped'
    assert diagnostics.active_producers == 0
    assert diagnostics.waiting_admissions == 0


def test_concurrent_stop_calls_share_one_native_shutdown() -> None:
    source = _source(1, 2, 100)
    source.start()
    errors: list[BaseException] = []
    barrier = threading.Barrier(3)

    def stop() -> None:
        barrier.wait(5)
        try:
            source.stop()
        except BaseException as exception:
            errors.append(exception)

    stoppers = [threading.Thread(target=stop) for _ in range(2)]
    for stopper in stoppers:
        stopper.start()
    barrier.wait(5)
    for stopper in stoppers:
        stopper.join(5)
        assert not stopper.is_alive()

    assert errors == []
    assert source.diagnostics().active_producers == 0


def test_direct_callback_probe_uses_a_native_producer_thread() -> None:
    caller_thread = threading.get_ident()
    callback_threads: list[int] = []
    values: list[int] = []

    native.direct_callback_probe(
        4,
        lambda value: (callback_threads.append(threading.get_ident()), values.append(value)),
    )

    assert values == [0, 1, 2, 3]
    assert callback_threads == [callback_threads[0]] * 4
    assert callback_threads[0] != caller_thread


def test_direct_callback_probe_preserves_callback_exception() -> None:
    marker = LookupError('direct callback failed')
    called: list[int] = []

    def fail(value: int) -> None:
        called.append(value)
        raise marker

    with pytest.raises(LookupError) as exc_info:
        native.direct_callback_probe(3, fail)

    assert exc_info.value is marker
    assert called == [0]


def test_import_preserves_the_observed_gil_state() -> None:
    assert sys._is_gil_enabled() is _INITIAL_GIL_STATE


def test_synthetic_native_frames_reach_controller_receipts() -> None:
    source = _source(3, 1, 8)
    scope = CallbackScope()
    callback_frames: list[int] = []
    scope.register(lambda frame: callback_frames.append(frame.frame_id))
    dispatcher = FrameDispatcher(
        {'main': scope.build_schedule()},
        queue_capacity=2,
        max_workers=1,
    )
    controller = ControllerRuntime(lambda frame, _proposals: frame.frame_id * 2)
    orchestrator = FrameOrchestrator(dispatcher, delivery_capacity=3)
    orchestrator.register_controller('controller', controller, prerequisites=['main'])
    outcomes: list[NativeIngressOutcome] = []
    complete = threading.Event()

    def collect(outcome: NativeIngressOutcome) -> None:
        outcomes.append(outcome)
        if len(outcomes) == 8:
            complete.set()

    ingress = NativeFrameIngress(source, orchestrator, outcome_handler=collect)
    ingress.start()
    assert complete.wait(5)
    ingress.shutdown()

    assert [outcome.native_record.frame_id for outcome in outcomes] == list(range(8))
    assert callback_frames == list(range(8))
    assert all(outcome.succeeded for outcome in outcomes)
    assert [
        outcome.delivery.controller_receipts['controller'].result()
        for outcome in outcomes
        if outcome.delivery
    ] == [frame_id * 2 for frame_id in range(8)]
