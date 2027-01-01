# Native Ingress Runtime Design

**Status:** Living design specification, experimental implementation
**Target:** Free-threaded CPython 3.15, nanobind, synthetic C++ source first
**Related decisions:** [ADR-0005](../adr/0005-native-binding-library.md),
[ADR-0006](../adr/0006-frame-orchestration-and-controller-execution-boundaries.md)
**Related design:** [Callback runtime](callback-runtime.md), [GIL policy](gil-policy.md)

## Purpose and scope

The native ingress prototype connects a CARLA-independent C++ frame producer
to the existing public `FrameOrchestrator` contract. It does not bind LibCarla,
model sensors or payloads, or implement a network protocol.

The selected path is a bounded native FIFO consumed by one managed Python
worker. Native producer threads create only plain `FrameRecord` values
containing a frame ID and timestamp. They do not invoke callback plans,
controllers, or arbitrary application Python.

`experiments/native-ingress/` contains the C++20 nanobind module and build
instructions. `carla_new_python.native_ingress` contains the managed Python
adapter. The native extension remains an experiment rather than an
automatically built production package dependency.

## Established architectural boundaries

- ADR-0005 selects nanobind. The module is built with nanobind's explicit
  `FREE_THREADED` option and uses C++ synchronization rather than relying on
  the Python GIL.
- ADR-0006 remains authoritative: ingress converts records into `FrameData`
  and submits them through `FrameOrchestrator`. It does not access dispatcher,
  scheduler, controller, or proposal-buffer private state.
- Native handoff admission and downstream orchestration success are separate
  observations. A native record is accepted when the C++ queue takes ownership
  of its value. Orchestration may later succeed, partially admit scopes, or
  fail.
- There is no sensor alignment, global barrier, frame dropping, overwrite
  policy, deadline, or simulator-tick behavior.

## Implemented ownership

| Component | Owns | Public terminal behavior |
| --- | --- | --- |
| `SyntheticFrameSource` | Producer threads, bounded C++ FIFO, stop/quiescence | `start`, blocking `take`, interruptible `stop`, diagnostics |
| `NativeFrameIngress` | Source lifecycle, one Python ingress worker, orchestrator lifecycle | `start`, drain-only `shutdown`, state and counters |
| `outcome_handler` | Application observation of each terminal outcome | Receives each taken record's `NativeIngressOutcome` exactly once |
| `FrameOrchestrator` | Dispatcher, controller workers, downstream receipts and drain | Continues to expose admitted and partially admitted deliveries |

`NativeFrameIngress` owns the supplied source and `FrameOrchestrator` from
startup onward. They must not be independently started or stopped. The
ownership rule is enforced by the shutdown ordering, while direct misuse of
another public method remains visible rather than silently repaired.

## Native handoff experiment

`SyntheticFrameSource` assigns the frame ID and appends the timestamp/value
while holding the queue mutex. Consequently, the queue's FIFO admission order
also has monotonically increasing IDs, including with concurrent native
producers. A single bounded `std::deque` stores no more than the configured
capacity. A producer waits while the queue is full. Stop changes the state to
closing, wakes blocked producers, rejects the interrupted admission, and joins
every producer before returning. Already accepted records remain available to
`take()`.

`take()` releases the Python thread state around its blocking native wait. It
returns accepted records while the source is stopping, then returns `None`
only when the queue has drained. The destructor also stops the source, but
explicit lifecycle management is required for predictable Python shutdown.
Deterministic `wait_for_blocked_admission()` and `wait_for_quiescence()`
operations support race tests.

### Queue versus direct callback bridge

The native queue is the selected experimental path. It keeps producer lifetime,
backpressure, and record ownership independent from Python callback
reentrancy. The source never holds its native queue lock while executing
Python. The tradeoff is one plain-record copy and one managed-worker stage.

`direct_callback_probe` is a separate bounded experiment. A native producer
thread reacquires Python thread state for every callback and the caller joins
that producer before returning. The probe confirms that the callback executes
on the native producer thread in the tested free-threaded build. It demonstrates
the added thread-state/lifetime coupling; it is not used by ingress and is not
a timing or throughput claim.

## Managed Python ingress

The Python worker performs one bounded transfer at a time:

1. block in the source's public `take()` operation;
2. validate and copy the native values into immutable `FrameData`;
3. call the public `FrameOrchestrator.submit(frame)` method;
4. wait for every controller receipt in the returned delivery; and
5. report a terminal `NativeIngressOutcome`.

There is no per-frame thread or retained completed-outcome history in
`NativeFrameIngress`. The ingress worker keeps at most one actively converting
or waiting record. Native and downstream queues provide the remaining explicit
bounds.

An outcome contains:

- an immutable `NativeFrameRecord` snapshot;
- the converted `FrameData`, if conversion succeeded;
- the complete or partial `FrameOrchestrationDelivery`, if orchestration
  exposed one; and
- attributed conversion, admission, or downstream failures.

`FrameOrchestratorClosed.delivery` is retained during a partial multi-scope
admission. The eligible admitted controller receipts still complete and a
missing prerequisite receives an admission failure. A prerequisite or
controller failure appears on its existing controller receipt and is copied
into the terminal ingress outcome. Outcome-handler errors are reported during
shutdown without replacing the original callback exception.

The required `outcome_handler` is a streaming observation boundary. The
application may retain, forward, or aggregate outcomes under a policy it owns;
the ingress runtime does not retain an unbounded completed-frame history.

## Lifecycle and shutdown

The observable state is:

`new -> starting -> running -> closing -> closed`.

Startup reserves the state before starting the orchestrator, source, and Python
worker. A source startup failure triggers source/orchestrator cleanup. A
concurrent shutdown requested during startup waits for startup's single
cleanup owner; startup cannot restore a running state afterward.

Shutdown, when initiated outside owned work, performs:

1. reject self-join attempts from the ingress worker or orchestrator-owned
   callbacks/controllers;
2. close native production admission and wake blocked producers;
3. join native producers while retaining accepted queue records;
4. wait for the Python ingress worker to transfer every accepted record and
   observe terminal controller receipts; and
5. close and drain the orchestrator, then release the owned native source.

The adapter intentionally does not close orchestrator admission before the
ingress worker has finished transferring accepted records. Repeated and
concurrent shutdown calls wait for or observe the same terminal state. Join
interruptions are retried while draining and preserved for reporting. No
Python thread is forcibly terminated, and a callback that never returns still
prevents graceful shutdown from finishing.

Queued records necessarily continue through Python orchestration after native
production has stopped. This is accepted-work draining, not a new native
callback after source teardown: the native source has no Python callback
subscription and cannot invoke Python after stop returns.

## GIL and Python 3.15 policy

Native ingress does not implement a second GIL policy. The project-wide
`warn` / `stop` / `allow` contract and any implementation status are maintained
in [the GIL policy design](gil-policy.md) and proposed ADR-0007. The inspected
callback, dispatch, orchestration, and ingress code currently has no project-wide
runtime implementation of that policy; adding one is a separate focused
follow-up rather than part of native ingress.

The queue and lifecycle implementation uses explicit Python and C++ thread
synchronization. Blocking native `take`, stop, and join operations release
Python thread state in a GIL-enabled interpreter. The free-threaded nanobind
module declaration keeps imports from enabling the GIL merely because the
module is imported.

## Experimental validation

The implementation has been exercised with:

- Linux/WSL2 x86-64, CPython 3.15.3 free-threaded with
  `sys._is_gil_enabled() == False`;
- the same CPython 3.15.3 free-threaded build and extension with
  `PYTHON_GIL=1` / `sys._is_gil_enabled() == True`;
- GCC 13.3.0, CMake 4.1.2, nanobind 3.1.0, pytest 9.2.0; and
- Windows x86-64 CPython 3.15.2 GIL-enabled for Python compatibility.

Focused tests cover FIFO identity, concurrent producers, bounded queue
capacity, blocked take/admission, stop wakeups, partial startup, concurrent
shutdown, native quiescence, direct bridge object lifetime, end-to-end
controller receipts, prerequisite/controller failures, partial multi-scope
admission, self-join rejection, and worker cleanup. They use deterministic
events, barriers, and native condition waits; any repeated scheduling stress is
supplementary.

The Linux native and Python tests are the primary evidence for this milestone.
The Windows CPython 3.15 native extension build was investigated but could not
link because the available Visual Studio installation lacks a configured
Windows SDK (`kernel32.lib`). It remains untested and must not be confused
with either Linux result.

## Remaining open work

- A production packaging decision for nanobind extensions and platform wheels.
- Real LibCarla subscriptions, ownership rules, object invalidation, payload
  transport, and source-specific stop semantics.
- Windows native build validation with a complete Visual Studio C++/SDK setup.
- Benchmarks sufficient to compare native queue copies, Python conversion, and
  downstream dispatch without making performance claims from this prototype.
- Review of a bounded failure-retention policy for long-running sessions; the
  existing orchestrator retains cumulative failures and is not made bounded by
  this ingress layer.
- A separate implementation issue for the project-wide GIL policy if ADR-0007
  is accepted.

Real LibCarla connections, sensors, actor state, zero-copy optimization,
simulator ticking, global phases, deadlines, fallback control, dropping,
multiprocessing, asyncio, and automatic worker sizing remain excluded.
