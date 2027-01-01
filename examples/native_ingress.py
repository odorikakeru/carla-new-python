"""Run synthetic C++ frame ingress through the public orchestration API."""

from threading import Event, Lock

import carla_native_ingress as native

from carla_new_python import (
    CallbackScope,
    ControllerRuntime,
    FrameDispatcher,
    FrameOrchestrator,
    NativeFrameIngress,
    NativeIngressOutcome,
)

_FRAME_COUNT = 12


def main() -> None:
    """Produce and fully observe a small synthetic native frame sequence."""
    scope = CallbackScope()
    callback_frames: list[int] = []
    scope.register(lambda frame: callback_frames.append(frame.frame_id))
    dispatcher = FrameDispatcher(
        {'main': scope.build_schedule()},
        queue_capacity=4,
        max_workers=2,
    )
    controller = ControllerRuntime(lambda frame, _proposals: (frame.frame_id, frame.timestamp))
    orchestrator = FrameOrchestrator(dispatcher, delivery_capacity=4)
    orchestrator.register_controller(
        'controller',
        controller,
        prerequisites=['main'],
    )

    outcomes: list[NativeIngressOutcome] = []
    outcomes_complete = Event()
    outcome_lock = Lock()

    def collect(outcome: NativeIngressOutcome) -> None:
        with outcome_lock:
            outcomes.append(outcome)
            if len(outcomes) == _FRAME_COUNT:
                outcomes_complete.set()

    source = native.SyntheticFrameSource(
        capacity=4,
        producer_count=2,
        frames_per_producer=_FRAME_COUNT // 2,
    )
    ingress = NativeFrameIngress(source, orchestrator, outcome_handler=collect)
    ingress.start()
    if not outcomes_complete.wait(10):
        raise TimeoutError('synthetic frame ingress did not complete')
    ingress.shutdown()

    if callback_frames != list(range(_FRAME_COUNT)):
        raise RuntimeError(f'unexpected frame order: {callback_frames!r}')
    if not all(outcome.succeeded for outcome in outcomes):
        raise RuntimeError('one or more synthetic frames failed')
    last_delivery = outcomes[-1].delivery
    if last_delivery is None:
        raise RuntimeError('last synthetic frame was not admitted')
    last_result = last_delivery.controller_receipts['controller'].result()
    print(f'completed {len(outcomes)} native frames; last controller receipt={last_result}')


if __name__ == '__main__':
    main()
