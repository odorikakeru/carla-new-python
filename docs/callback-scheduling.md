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

## Parallel plans

Call `build_parallel_plan(max_workers=...)` to build an immutable dependency
graph snapshot from the same validated registrations used by the sequential
planner. The worker count must be a positive integer and defaults to 4.
`ParallelCallbackPlan.execute()` is synchronous: it executes the graph with a
finite `ThreadPoolExecutor` and returns after all scheduled callbacks finish.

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


plan = scope.build_parallel_plan(max_workers=2)
results = plan.execute()
```

Dependencies form a directed acyclic graph (DAG): callbacks are points, and an
`after` dependency is an arrow from prerequisite to dependent. A valid schedule
can follow these arrows without getting stuck in a loop. Plan construction
rejects unknown, cross-scope, later-phase, and circular dependencies before
execution begins. The sequential executor invokes callbacks in plan order and
propagates callback exceptions.

`CallbackPlan` freezes an immutable sequential execution order. The existing
`build_schedule().execute()` behavior remains sequential and is unchanged.
`ParallelCallbackPlan` separately freezes the validated graph, including its
dependencies and sequential result order. Later scope changes do not affect
either existing plan.

## Parallel execution guarantees

- Ready callbacks within one phase are submitted by descending signed
  priority. Equal-priority submission and callback start/completion order are
  unspecified.
- A callback becomes eligible only after every dependency completes
  successfully. Independent callbacks, including callbacks in the same scope,
  can run concurrently.
- At most `max_workers` callbacks are submitted or in flight. Eligible work is
  not eagerly queued beyond the worker capacity.
- The executor enforces strict scope-local `FIRST`, `MAIN`, then `LAST`
  barriers. No callback in a later phase starts until the current phase has
  completed successfully.
- Results are returned in the validated sequential-plan order, not completion
  order. Callback side effects do not become deterministic merely because
  results are ordered.
- One parallel plan can be executed repeatedly, with fresh scheduling state on
  each run. Overlapping executions of that same plan are rejected with
  `RuntimeError`.
- Worker threads are created for each execution and shut down after success,
  failure, or interruption.

Failure handling is fail-fast at scheduler-observed failures. After the first
observed exception, no more eligible callbacks are submitted and pending
not-started work is cancelled where possible. Callbacks already running are
allowed to finish, after which the observed exception is propagated. Python
threads are never forcibly terminated. Side effects from work already running
when the failure is observed may therefore still occur. There is currently one
failure policy and no exception aggregation.

The parallel API is hardware-independent and also works when the GIL is enabled,
although CPU-bound speedup is not guaranteed. It does not provide asyncio,
multiprocessing, cross-frame execution, controller proposal buffering,
registration-level `max_concurrency`, global `INITIAL`/`FINAL` barriers,
deadlines, or configurable failure policies. Those features, as well as CARLA
or native integration, remain deferred.
