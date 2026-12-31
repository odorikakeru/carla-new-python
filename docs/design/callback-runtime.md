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
[`scheduling.py`](../../src/carla_new_python/scheduling.py) and
[`dispatching.py`](../../src/carla_new_python/dispatching.py), with behavior
covered by [`test_scheduling.py`](../../tests/test_scheduling.py),
[`test_parallel_scheduling.py`](../../tests/test_parallel_scheduling.py), and
[`test_frame_dispatch_runtime.py`](../../tests/test_frame_dispatch_runtime.py).
The hardware-independent `ControllerRuntime` proposal core is defined by
[`proposals.py`](../../src/carla_new_python/proposals.py); it is deliberately
separate from plan and dispatcher execution. The project does not provide
CARLA, native binding, or sensor functionality. Proposal behavior is covered
by [`test_proposals.py`](../../tests/test_proposals.py). Public frame
orchestration is defined by
[`orchestration.py`](../../src/carla_new_python/orchestration.py) and covered
by [`test_frame_orchestration.py`](../../tests/test_frame_orchestration.py).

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

`CallbackPlan.is_current_thread_worker()` identifies callbacks executing in
that plan's executor. An owning composition can use this lifecycle query to
reject shutdown from nested callback threads instead of attempting to join a
worker that is waiting for that callback to return.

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

## Frame dispatch

`FrameDispatcher` adds one bounded, lossless frame queue and one dispatch
worker per named `CallbackPlan`. Each plan must be distinct. Constructing a
dispatcher does not start worker threads; `start()` starts them once. `submit()`
rejects a non-`FrameData` value and admits a frame only while the dispatcher is
running.

The plan worker dequeues one frame, runs the plan to completion, then moves to
the next frame. Consequently:

- no two executions of one dispatched scope plan overlap;
- frames execute in that scope's FIFO admission order;
- different scope workers can execute their plans concurrently; and
- callbacks inside each plan retain the existing priorities, dependencies,
  phase barriers, bounded worker submissions, result ordering, and failure
  behavior.

`queue_capacity` bounds the number of pending frames in each queue. The active
frame is already outside the queue and is not included in queue depth.
Diagnostics therefore show pending, not active-plus-pending, frames.

### Admission, backpressure, and shutdown

Admission to one scope is linearized while holding the dispatcher's condition
lock. If that scope's queue is full, `submit()` blocks until the worker frees a
slot. It never drops or overwrites a frame. Concurrent submitters have no
fairness guarantee; "admission order" is the order in which their queue
insertions become atomic, not the order in which threads begin calling
`submit()`.

`submit(frame, scopes=[...])` admits the selected scopes sequentially in the
selected iterable's order. It is **not an atomic multi-scope broadcast**:
earlier scopes may receive the frame while a later scope is blocked. If
shutdown starts before that later admission, `FrameDispatcherClosed` wakes the
blocked caller, and the already-accepted admissions remain queued for
draining. The exception exposes the delivery ID, failed scope, and receipts for
every completed admission. Unknown names, duplicate selections, and an empty selection are
validated before any admission.

Passing no `scopes` selects every configured scope in mapping insertion order.
This is convenient, but remains the same non-atomic sequence of per-scope
admissions rather than a frame-wide barrier.

`shutdown()` atomically closes admission, wakes all blocked admissions, and
waits for every previously accepted frame to finish. A blocked submit raises
`FrameDispatcherClosed`; accepted frames are not discarded. The scope workers
exit after their queues are empty, so repeated `shutdown()` calls wait for or
observe the completed drain without starting new threads. Calling `shutdown()`
from a dispatcher worker raises immediately to avoid joining the current
thread. If the shutdown caller receives an interruption while joining, the
drain still completes before that interruption is re-raised. The join helper
retries a transient interruption; persistent repeated interruptions can delay
cleanup indefinitely because shutdown remains drain-only and does not forcibly
terminate callbacks or workers.

Worker startup follows the same cleanup boundary. If creating a worker fails
partway through `start()`, every thread whose start was attempted is accounted
for: threads that actually started are joined, threads that never started are
ignored, and the dispatcher closes admission before the original startup error
is reported.

There is no forced shutdown or callback cancellation. A callback that never
returns therefore prevents graceful drain from returning, as with the
underlying synchronous plan API. Python worker threads are not forcibly
terminated.

### Failures and diagnostics

Every successful per-scope admission creates one `FrameDispatchReceipt`.
`FrameDispatchSubmission` groups the receipts returned by one `submit()` call:

- `delivery_id` is unique for that dispatcher call and is not a frame-ID alias;
- each receipt contains the same caller-supplied `FrameData`, its scope name,
  and the delivery ID;
- `wait()`, `completed`, `succeeded`, `failed`, and `failure` expose the
  delivery's own state; and
- `result()` waits and either returns `None` or re-raises the attributable
  `FrameDispatchFailure`.

Receipts are independent of cumulative diagnostics. Repeated frame IDs remain
valid and receive different delivery identities. The dispatcher retains a
receipt only while its corresponding item is pending or active; callers own
completed receipts. A completed submission is not retained in a dispatcher
history, so receipt retention is bounded by the scope queues, active workers,
and caller-held references.

If a multi-scope submission closes partway through, the raised
`FrameDispatcherClosed` contains the accepted receipt tuple and failed scope.
Callers can wait for accepted work after catching the close. This preserves
accepted work but does not claim that the unaccepted scopes received the frame.

A callback or scheduler exception for one frame is captured as a
`FrameDispatchFailure`. The scope worker remains available and continues with
the next accepted frame. The failure count is incremented and the original
exception remains available through the failure's cause and
`original_exception` attribute.

`shutdown()` reports all captured failures by raising `FrameDispatchError`,
an `ExceptionGroup`, only after accepted work has drained. The failure records
are also available from the read-only `failures` tuple before or after
shutdown. An unexamined `shutdown()` failure is therefore explicit rather than
a silent background exception.

`diagnostics` returns a mapping proxy whose values are frozen
`ScopeDispatchDiagnostics` snapshots. Each scope exposes:

- `queue_depth`: pending frames;
- `accepted`: frames admitted to that scope;
- `completed`: frames whose complete plan execution succeeded; and
- `failed`: frames whose plan execution raised.

Execution timing is deliberately omitted until it can be captured reliably and
inexpensively.

## Controller proposal publication

Create one `ControllerRuntime` per controlled entity and supply its sole
authoritative controller callable. Register uniquely named simple proposers
with `register(name, callback)` or advanced proposers with
`register(name, callback, mode='advanced')`. Every call to `run_frame(frame)`
starts the registered proposers concurrently, coordinates their publication
at one controller boundary, and invokes the controller with a
`ProposalSnapshot`. This is direct hardware-independent orchestration; it does
not alter `CallbackPlan` or `FrameDispatcher`.

- Simple callbacks return a payload or the unique `NO_UPDATE` sentinel.
  Returning `None` publishes a present `None` payload. `NO_UPDATE` leaves no
  value for that invocation.
- Advanced callbacks accept `(frame, proposal)`, call `proposal.update(value)`,
  and return `None`. The handle is valid only until its callback returns.
  Multiple updates before the publication boundary replace that slot's value;
  updates after the boundary are rejected as stale. To skip, do not call
  `update`; `NO_UPDATE` is only valid as a simple callback's return value.
- Each named slot has two buffers and at most one active write lease. One
  controller-level condition gates all leases and the atomic role flip.
  Proposer computation and controller execution happen outside that condition.
- A snapshot is an immutable mapping proxy, ordered by registration order and
  containing only values published for that invocation. Values are references;
  writable aliases held by user code are not made immutable by the snapshot.
- Controller invocations for one runtime serialize. Different runtimes have
  independent conditions and can progress concurrently. Lower frame IDs are
  rejected; repeated frame IDs are allowed but receive distinct internal
  generations.
- Registration is allowed while idle and rejected during an invocation; there
  is no removal or mutation of the registered set during active work.
- A proposer exception does not suppress successful proposals: the controller
  still receives the snapshot, then the original proposer exception is raised.
  A sole failure is re-raised unchanged; multiple callback, controller, startup,
  or cleanup failures are preserved in a `BaseExceptionGroup`.
- If starting any proposer thread fails, the controller is not invoked. Every
  attempted thread is tracked before `start()`; started threads are drained,
  never-started threads are skipped, and runtime lifecycle state is cleared
  before the startup exception is reported. Frame freshness is recorded at
  admission, so a failed startup still rejects any subsequently submitted
  lower frame ID; retrying the same frame ID is allowed.
- `shutdown()` closes admission to new registrations and `run_frame()` calls,
  then waits for work accepted before shutdown. Those invocations retain
  publication rights until their coordinated snapshot and controller callback
  finish. Shutdown is drain-only; it cannot forcibly stop Python threads.
  Repeated shutdown is safe, and calling it from the runtime's own
  callback/controller raises `RuntimeError`.

The exact public naming/type protocol is provisional. The prototype chooses
callback-scoped handles, last-update-wins before the boundary, stale rejection
after the boundary, and repeated frame IDs as the smallest workable resolution
of ADR-0001's open handle-lifetime and per-slot-version questions. There is no
nonblocking update API, registration removal, cross-frame persistence,
deadline, or forced cancellation.

## Frame orchestration

`FrameOrchestrator` composes a `FrameDispatcher` and one or more
`ControllerRuntime` instances without exposing either subsystem's mutable
internals. The orchestrator owns the supplied dispatcher and runtimes: it starts
the dispatcher and one persistent FIFO worker per registered controller, closes
admission on shutdown, and shuts down every owned component. Users must not
independently start or shut down those owned instances.

Each controller is registered with
`register_controller(name, runtime, prerequisites=[...])`. Prerequisites are
explicit dispatcher scope names. Dependencies are neither inferred from frame
IDs nor expanded to a global all-scope barrier. One submitted orchestration
delivery is enqueued on every controller worker, and that worker:

1. waits for only its declared scope receipts;
2. runs `ControllerRuntime.run_frame(frame)` exactly once if all those receipts
   succeeded; or
3. completes the controller receipt with an admission or prerequisite failure
   without invoking the controller.

`FrameOrchestrationDelivery` groups the admitted dispatcher receipts and one
`ControllerExecutionReceipt` per controller. The controller receipt exposes its
declared scope tuple and its own completion, result, and failure. Repeated
frame IDs are separate orchestrator deliveries and cannot reuse a completed
controller receipt.

The configured `delivery_capacity` bounds how many orchestration deliveries
remain owned by the runtime while any controller outcome is incomplete. A
producer blocks before dispatch admission when that capacity is full.
Consequently, controller workers have finite ordered queues without a
dispatcher-side receipt history or an unbounded watcher thread per delivery.
Concurrent `submit()` calls are serialized to preserve each controller's
delivery order; different controller workers still run independently.

No implicit global ordering is imposed on independent controller runtimes.
Within one controller worker, accepted deliveries are FIFO. This also prevents
a later frame from running first and being rejected by the controller
runtime's frame freshness rule. `ControllerRuntime` continues to perform its
own invocation serialization and proposer publication; the orchestrator never
executes proposers directly.

### Orchestration failures

`FrameOrchestrationFailure` retains the controller name, delivery ID, frame,
stage (`admission`, `prerequisite`, or `controller`), optional prerequisite
scope, and original exception:

- a prerequisite plan failure suppresses only dependent controllers;
- a controller or proposer failure suppresses no unrelated controller;
- later admitted deliveries remain eligible; and
- no fallback controller result is produced.

Controller receipts make these outcomes observable before shutdown. The
orchestrator also retains failure records until shutdown and raises
`FrameOrchestrationError` after all accepted work has drained. The group
includes dispatcher failures and dependent controller failures explicitly.
Shutdown does not reinterpret a dependent failure as successful work or remove
the original dispatcher error.

This completed-failure retention is separate from pending-delivery bounds:
`delivery_capacity` limits active delivery state, but `_failures` currently
retains each completed controller/prerequisite failure until shutdown. Callers
must therefore treat the orchestrator as having finite pending work but
potentially growing failure history during a long-running session. Selecting a
new failure-retention policy is intentionally deferred and is not implied by
the bounded-delivery guarantee.

If shutdown interrupts a multi-scope dispatch admission, the orchestrator
raises `FrameOrchestratorClosed` with the partial `FrameOrchestrationDelivery`.
Accepted controllers whose own prerequisites were admitted may still run.
Controllers requiring a missing scope complete with an admission failure.

### Orchestration shutdown

Shutdown linearizes new orchestrator admission as closed, then closes dispatcher
admission and waits for accepted scope work. The coordinator then closes each
controller worker, lets every queued delivery reach a terminal receipt, shuts
down the owned runtimes, and releases its delivery-capacity references.
Concurrent and repeated shutdown callers wait for and observe the same terminal
state.

Shutdown is rejected before state changes when invoked from an owned callback,
controller worker, or dispatcher work thread. This includes `CallbackPlan`
executor callbacks, proposer callbacks, and controller callbacks. Rejection
avoids joining a thread that cannot return until the callback completes.
The orchestrator remains drain-only: it never forcibly terminates a Python
thread and has no cancellation or deadline policy.

Lifecycle ownership starts when `start()` transitions the orchestrator from
`NEW` to `STARTING`. A concurrent shutdown then requests closure and waits for
startup to finish cleanup; startup cannot later transition the closed runtime
back to `RUNNING`. A shutdown that wins before the `NEW` reservation closes the
runtime, and a later `start()` is rejected. If controller-task enqueue fails
partway through a delivery, every accepted task continues, every unaccepted
receipt completes with the original enqueue exception, and delivery-capacity
accounting is released only after all controller receipts are terminal.

## Current limitations and open design work

The following are **not implemented**. They must not be inferred from the
current scheduling guarantees:

- automatic simulation ticking, frame dropping, overwrite/latest-value
  policies, or skip policies;
- atomic broadcast of one frame to all scopes;
- deadlines, public cancellation, or a non-draining forced shutdown;
- registration-level `max_concurrency`, including overlap protection across
  different plans that share a registration;
- thread-safe concurrent registration, unregistration, or registration
  lifecycle semantics while plans are executing;
- failure-time future cancellation is only the current internal plan drain
  behavior; dispatcher frame failures do not add a new callback failure
  policy;
- asyncio, multiprocessing, global `INITIAL`/`FINAL` barriers, or cross-scope
  dependencies;
- built-in callback timing, barrier-wait diagnostics, tracing, dropped-frame
  reporting, or profiler integration; and
- CARLA sensor or actor views and native integration.
- global `INITIAL`/`FINAL` barriers, dynamic prerequisite changes, frame
  alignment, deadlines, fallback outputs, forced shutdown, and native ingress
  for orchestration.

The [project plan](../planning/project-plan.md) and relevant accepted
[ADRs](../adr/README.md) retain architectural context, including
controller-proposal synchronization, and candidate future deadline, queue, and
concurrency concepts.
Queue bounds are currently configured once per dispatcher. Different
per-scope bounds, timed or cancellation-aware admission, automatic ticking,
frame alignment, registration concurrency, and additional backpressure
responses remain open until future Issues and accepted decisions define them.
This document records them as future work; it does not select those behaviors.
