# carla-new-python

An experimental, open-source project exploring a redesigned asynchronous Python
client for the CARLA simulator. The aim is a strongly typed, maintainable and
readable API that minimizes what developers **need** to do without unnecessarily
limiting what they **can** do.

The project targets CPython 3.15 or newer, preferably free-threaded, and intends
to bind directly to LibCarla C++ rather than wrap CARLA's existing Python API.
The project has selected nanobind for future native bindings; the
[binding decision](docs/adr/0005-native-binding-library.md) records the
evidence and remaining integration questions.
Scheduling behavior is to be prototyped in Python before considering native
optimization.

## Status and scope

This repository implements only a small, hardware-independent Python callback
scheduling, proposal-publication, and experimental native-ingress core. There
is no production CARLA client, simulator connection, native binding, or sensor
integration. A single `CallbackPlan`
represents the validated dependency graph and executes it in parallel by
default with a runtime worker-count override. Callbacks receive immutable caller-supplied
`FrameData`, and the exact same frame object is used throughout one synchronous
execution. `max_workers=1` provides serialized execution through the same
API. It is not a drop-in replacement for CARLA's Python API, and no performance
improvements are claimed. Development and tests do not require a CARLA server.
`FrameDispatcher` can route immutable `FrameData` values through bounded,
lossless per-scope queues. Each scope processes frames in admission order while
different scopes progress independently. `shutdown()` closes admission and
drains accepted work, reporting background callback failures explicitly.
Dispatch submissions expose per-scope completion receipts, including accepted
receipts when multi-scope admission is interrupted.
`ControllerRuntime` provides a separate double-buffered proposal core for one
authoritative controller and its named proposers. `FrameOrchestrator` composes
these runtimes through public contracts, triggering each controller only after
its explicitly declared scope deliveries complete.

Frame-aware callback execution is governed by
[ADR-0004](docs/adr/0004-frame-aware-callback-execution.md). This intentionally
breaks the prototype's previous zero-argument callback API.

```python
from carla_new_python import CallbackScope, FrameData

scope = CallbackScope()


@scope.callback()
def observe(frame: FrameData) -> int:
    return frame.frame_id


plan = scope.build_schedule()
results = plan.execute(FrameData(frame_id=120, timestamp=4.0))
```

For cross-frame dispatch:

```python
from carla_new_python import FrameDispatcher

dispatcher = FrameDispatcher({'main': plan}, queue_capacity=32, max_workers=4)
dispatcher.start()
dispatcher.submit(FrameData(frame_id=121, timestamp=4.1))
dispatcher.shutdown()
```

For controller orchestration:

```python
from carla_new_python import ControllerRuntime, FrameOrchestrator

controller = ControllerRuntime(lambda frame, proposals: proposals.get('value'))
controller.register('value', lambda frame: frame.frame_id)
controller_dispatcher = FrameDispatcher({'main': plan}, queue_capacity=32)
orchestrator = FrameOrchestrator(controller_dispatcher)
orchestrator.register_controller(
    'control',
    controller,
    prerequisites=['main'],
)
orchestrator.start()
delivery = orchestrator.submit(FrameData(frame_id=122, timestamp=4.2))
delivery.controller_receipts['control'].result()
orchestrator.shutdown()
```

The orchestrator owns the dispatcher and controller runtime in this composition;
do not independently start or shut them down.

The optional native ingress experiment builds a C++20 nanobind source that feeds
plain synthetic frame records through a bounded native queue. Build it with the
instructions in
[experiments/native-ingress](experiments/native-ingress/README.md), then run
`examples/native_ingress.py` through `NativeFrameIngress`. The extension is not
part of the default Python installation and the experiment does not connect to
CARLA.

Zero-argument callbacks are no longer adapted or invoked; callbacks must accept
one `FrameData` argument.

## Development

Use CPython 3.15 or newer (a free-threaded build is preferred):

```sh
python -m pip install -e ".[dev]"
ruff check .
python -m pytest
```

These checks need no CARLA server, Unreal Engine, C++ compiler, or GPU. CI runs
them on standard CPython 3.15.

See the [callback scheduling guide](docs/callback-scheduling.md) for examples
of scheduling, dispatch, and proposal publication, and the
[callback runtime design](docs/design/callback-runtime.md) for current
behavior and explicitly deferred features. The
[native ingress design](docs/design/native-ingress.md) records the implemented
queue approach, lifecycle, GIL constraints, and remaining work.

## Roadmap

1. Refine the typed API and prototype scheduling in Python without CARLA.
2. Experiment with direct LibCarla bindings and their free-threaded behavior.
3. Integrate and validate against CARLA when suitable hardware is available.

These are future goals, not implemented features. See the
[project plan](docs/planning/project-plan.md), [native binding investigation](docs/research/native-bindings.md),
and [controller proposal decision](docs/adr/0001-controller-proposals.md).
Parallel callback execution is governed by
[ADR-0002](docs/adr/0002-parallel-callback-execution.md) and its unified
public API revision in [ADR-0003](docs/adr/0003-unified-callback-plan-api.md);
frame-aware execution is governed by
[ADR-0004](docs/adr/0004-frame-aware-callback-execution.md).
