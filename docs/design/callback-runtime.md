# Callback runtime design

**Status:** Living design specification<br>
**Scope:** Current hardware-independent callback registration and scheduling
runtime

This specification describes behavior that is implemented today. Accepted
ADRs explain the lasting architectural commitments behind that behavior and
remain historical records; the [project plan](../planning/project-plan.md)
contains the long-term roadmap. GitHub Issues and pull requests track
implementation work.

The current runtime is defined by
[`scheduling.py`](../../src/carla_new_python/scheduling.py), with behavior
covered by [`test_scheduling.py`](../../tests/test_scheduling.py) and
[`test_parallel_scheduling.py`](../../tests/test_parallel_scheduling.py). It
does not provide CARLA, native binding, controller, sensor, or proposal-buffer
functionality.

## Registration

- A `CallbackScope` owns an independent registration list. `register()` adds a
  callback directly; `callback()` is a decorator that installs a callable
  registration handle under the decorated name.
- Every frame-triggered callback accepts one positional `FrameData` argument.
  Registration does not inspect or adapt callback signatures. A wrong-arity
  callback fails when invoked.
- Each explicit registration creates a distinct handle, even when the same
  callable is registered more than once. Dependencies name handles, not
  underlying callables.
- `priority` is a signed integer and defaults to zero. Booleans and other types
  are rejected. `phase` must be `CallbackPhase.FIRST`, `MAIN`, or `LAST` and
  defaults to `MAIN`.
- `after` accepts one registration handle or an iterable of handles. Invalid
  shapes fail during registration. `add_dependency()` can add dependencies
  after registration when a prerequisite handle was not available earlier.

## Plan construction

`CallbackScope.build_schedule()` validates the registrations and returns a
reusable `CallbackPlan` containing an immutable graph snapshot. Later
registrations or dependency changes in the scope do not mutate an existing
plan.

Validation rejects:

- unknown or unregistered dependency handles;
- dependencies on callbacks owned by another scope;
- dependencies on a callback in a later phase; and
- cycles within a phase.

Repeated references to the same prerequisite are deduplicated. The plan stores
one validated sequential result order, resolved per phase from the dependency
graph and ready-callback priorities. Equal-priority order is not part of the
public contract.

## FrameData

`FrameData` is a frozen, slotted value containing `frame_id: int` and
`timestamp: float`. It represents caller-supplied metadata, not a CARLA
snapshot.

`CallbackPlan.execute(frame, ...)` passes the identical `FrameData` object to
every callback in that invocation. The plan does not retain the frame.
The runtime does not validate field values, require monotonic frame IDs across
calls, or synchronize sensors and simulator state. The caller supplies a frame
for each synchronous execution.

## Priorities, dependencies, and phases

Scheduling is scope-local:

- Ready callbacks within a phase are considered in descending priority.
- A callback becomes ready only after every prerequisite in its phase completes
  successfully.
- References to the same or an earlier phase are allowed; a later-phase
  prerequisite is invalid.
- A strict `FIRST -> MAIN -> LAST` barrier prevents work in the next phase from
  starting until the current phase completes successfully.

Priority affects submission among callbacks that are ready. It does not
guarantee callback start order, completion order, or deterministic side
effects.

## Parallel execution and results

Execution is synchronous from the caller's perspective. It uses one
`ThreadPoolExecutor` per plan execution and defaults to four workers. A
positive integer `max_workers` override applies only to that execution;
`max_workers=1` serializes execution through the same worker-pool path.

At most `max_workers` callbacks are active or submitted at once. The executor
does not eagerly queue all eligible work beyond that capacity. Independent
callbacks in the same scope may run concurrently.

Results are returned as a tuple in the validated sequential-plan order, not in
completion order. A plan can be reused sequentially with fresh scheduling state.
The same plan rejects an overlapping `execute()` call. Worker threads are shut
down after success, callback failure, or scheduler interruption.

The runtime works with an enabled GIL, but CPU-bound speedup is not guaranteed.
Callback authors remain responsible for the thread safety of shared mutable
state.

## Failure handling

Failure handling is fail-fast at scheduler-observed failures:

1. A callback exception, including a worker callback's `BaseException`, is
   captured from its future.
2. The scheduler submits no further eligible work after observing the failure.
3. Pending not-started futures are cancelled where possible, and active work is
   allowed to finish.
4. The first observed exception is propagated after active work is drained.

Python threads are never forcibly terminated. Work that was already running
when the failure was observed can still produce side effects. Dependents of
failed callbacks are not started. There is currently no exception aggregation
or configurable failure policy.

## Current limitations and open design work

The following are **not implemented**. They must not be inferred from the
current scheduling guarantees:

- automatic or asynchronous **frame dispatch**, simulation ticking, frame
  queues, and frame skipping;
- bounded cross-frame queues and their overflow or **backpressure** policies;
- registration-level `max_concurrency`, including overlap protection across
  different plans that share a registration;
- thread-safe concurrent registration, unregistration, or registration
  lifecycle semantics while plans are executing;
- public cancellation or deadline behavior for callback work; failure-time
  future cancellation is only the current internal drain behavior;
- asyncio, multiprocessing, global `INITIAL`/`FINAL` barriers, or cross-scope
  dependencies;
- built-in callback timing, queue metrics, barrier-wait diagnostics, dropped
  frame reporting, tracing, or profiler integration; and
- controller proposal buffering, CARLA sensor or actor views, and native
  integration.

The [project plan](../planning/project-plan.md) and relevant accepted
[ADRs](../adr/README.md) retain candidate directions, including controller
proposal synchronization and future deadline, queue, and concurrency concepts.
Exact dispatch APIs, queue bounds, registration concurrency, backpressure
responses, cancellation, and diagnostics remain open until future Issues and
accepted decisions define them. This document records them as future work; it
does not select those behaviors.
