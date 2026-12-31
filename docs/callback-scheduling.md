# Callback scheduling prototype

This page is an example-oriented guide to the implemented API. The
[callback runtime design](design/callback-runtime.md) is the living
specification for current behavior, the [project plan](planning/project-plan.md) is the
long-term roadmap, and the [ADRs](adr/README.md) record architectural reasons.
GitHub Issues track bugs, TODOs, enhancements, research, and technical debt.

The hardware-independent scheduling core registers frame callbacks in
independent `CallbackScope` instances. Every callback accepts exactly one
`FrameData` argument. A callback may be registered directly or with the
decorator. A callback that does not use frame metadata can name the parameter
`_frame`.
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

## Build and execute a plan

Call `build_schedule()` to build a `CallbackPlan` backed by an immutable,
validated dependency-graph snapshot. `CallbackPlan.execute(frame)` runs that graph
in parallel by default with four workers. Each execution requires a
caller-supplied `FrameData`; its exact object identity is preserved for every
callback invoked in that execution, including worker-thread callbacks. The
synchronous execution accepts a runtime-only `max_workers` override; it must be
a positive integer, and `max_workers=1` serializes callback execution through
the same worker-pool API. The override does not mutate the plan or affect later
executions.

```python
from carla_new_python import CallbackPhase, CallbackScope, FrameData

scope = CallbackScope()


@scope.callback(phase=CallbackPhase.FIRST)
def prepare(frame: FrameData) -> None:
    print('prepare', frame.frame_id)


@scope.callback(priority=10, after=prepare)
def fast_main(frame: FrameData) -> None:
    assert frame.timestamp >= 0
    print('main, after prepare')


@scope.callback(phase=CallbackPhase.LAST, after=[prepare, fast_main])
def finish(frame: FrameData) -> None:
    print('finish')


plan = scope.build_schedule()
frame = FrameData(frame_id=120, timestamp=4.0)
results = plan.execute(frame, max_workers=2)
```

`FrameData` is frozen and slotted. The caller owns validation and reuse of its
values; the scheduler does not keep the frame on the plan or registration.
Plans can be reused sequentially with different frame objects.

Dependencies form a directed acyclic graph (DAG): callbacks are points, and an
`after` dependency is an arrow from prerequisite to dependent. A valid schedule
can follow these arrows without getting stuck in a loop. Plan construction
rejects unknown, cross-scope, later-phase, and circular dependencies before
execution begins.

`CallbackPlan` freezes the validated graph and its sequential-plan result order.
Later scope changes do not affect an existing plan. There is one public plan
type, one public plan builder, and one public execution method.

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
- One plan can be executed repeatedly, with fresh scheduling state on each run.
  Overlapping executions are rejected for the same `CallbackPlan` instance
  with `RuntimeError`. Separate plans containing the same registration are not
  protected from overlap; per-registration `max_concurrency` is future work.
- Worker threads are created for each execution and shut down after success,
  failure, or interruption.

## Breaking change

The previous zero-argument callback form is no longer supported. The scheduler
does not inspect signatures or adapt zero-argument callbacks; execution of one
fails normally when Python invokes it with the frame argument. Update direct
registrations and decorators to accept exactly one `FrameData` argument.

Failure handling is fail-fast at scheduler-observed failures. After the first
observed exception, no more eligible callbacks are submitted and pending
not-started work is cancelled where possible. Callbacks already running are
allowed to finish, after which the observed exception is propagated. Python
threads are never forcibly terminated. Side effects from work already running
when the failure is observed may therefore still occur. There is currently one
failure policy and no exception aggregation.

The scheduling API is hardware-independent and also works when the GIL is
enabled, although CPU-bound speedup is not guaranteed. It does not provide
asyncio, multiprocessing, cross-frame execution, controller proposal
buffering, registration-level `max_concurrency`, global `INITIAL`/`FINAL`
barriers, deadlines, frame dispatch queues, automatic ticking, frame skipping,
backpressure, public cancellation, or configurable failure policies. It also
does not provide runtime diagnostics. Those features, as well as CARLA state,
controllers, proposal buffers, or native integration, remain deferred; their
exact behavior is not settled by this guide.
