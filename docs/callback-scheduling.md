# Callback scheduling prototype

The hardware-independent scheduling core registers zero-argument callbacks in
independent `CallbackScope` instances; callbacks do not yet receive frame or
context arguments. A callback may be registered directly or with the decorator.
Each explicit registration creates a distinct, callable registration handle,
even when the same function is registered repeatedly. Dependencies always name
these handles rather than the underlying callable. Decorator registration
returns the handle as the decorated name; it does not return the original
function object.
Higher signed integer priorities run first among callbacks that are ready;
equal-priority ordering is unspecified. `FIRST`, `MAIN`, and `LAST` are
scope-local barriers, and `after` declares one or more callbacks that must
complete before the dependent callback begins execution.
`scope.add_dependency(callback, after=...)` can add a dependency
after registration when a callback handle is not available earlier.

```python
from carla_new_python import CallbackPhase, CallbackScope

scope = CallbackScope()


@scope.callback(phase=CallbackPhase.FIRST)
def prepare() -> None:
    print('prepare')


@scope.callback(priority=10, after=prepare)
def fast_main() -> None:
    print('main, after prepare')


@scope.callback(phase=CallbackPhase.LAST, after=[prepare, fast_main])
def finish() -> None:
    print('finish')


scope.build_schedule().execute()
```

Dependencies form a directed acyclic graph (DAG): callbacks are points, and an
`after` dependency is an arrow from prerequisite to dependent. A valid schedule
can follow these arrows without getting stuck in a loop. Plan construction
rejects unknown, cross-scope, later-phase, and circular dependencies before
execution begins. The sequential executor invokes callbacks in plan order and
propagates callback exceptions.

`CallbackPlan` freezes an immutable sequential execution order. It is not yet a
frozen dependency graph: changing a scope and building another plan does not
modify an existing plan, while later parallel executors may still need
additional dependency-graph snapshots.

This prototype implements scope-local registration, priority selection,
`FIRST`/`MAIN`/`LAST` barriers, dependency validation, and sequential execution.
It does not implement global `INITIAL`/`FINAL` barriers, parallel or asyncio
execution, frame scheduling, event queues, controller deadlines, proposal
buffers, or native bindings. Those behaviors remain future work; no simulator
connection is required.
