# CARLA Native Python Client: Project Planning Document

**Status:** Official living project plan (design phase)  
**Updated:** 2026-12-31<br>
**Initial target:** CARLA 0.10.0 / LibCarla, CPython 3.15 (prefer free-threaded build)  
**Current callback behavior:** [Callback runtime design](../design/callback-runtime.md)<br>
**Architecture decisions:** [ADR index](../adr/README.md)

> This document records decisions and distinguishes prototype commitments from later options. API snippets are design sketches, not implemented interfaces.

This is the long-term roadmap, not an implementation tracker. Accepted ADRs
explain significant, lasting architectural commitments; living design
specifications describe current behavior and evolving design. GitHub Issues are
the home for bugs, TODOs, enhancements, research, and technical debt, while
pull requests carry the resulting implementation work.

## 1. Vision and design philosophy

Create a strongly typed, readable, performant, async-capable Python client for CARLA, binding directly to LibCarla C++ rather than layering on the existing Boost.Python API. Reuse CARLA's RPC and streaming machinery, not a new Unreal integration or network protocol.

**Need / Can:** Minimize what developers **need** to do while maximizing what they **can** do. Hide threading, synchronization, lifecycle and memory-management boilerplate, but document observable semantics.

Motivation: experience with CARLA around 2018/Python 3.5 suggested Python-heavy workloads could slow simulation despite 10–20% overall CPU utilization. GIL contention is plausible, not proven; benchmark RPC, native bindings, copies, callbacks and simulator timing separately.

## 2. Technology and runtime decisions

- **Python 3.15:** Target the free-threaded build; do not assume JIT performance gains without measurement.
- **Native layer:** Direct LibCarla C++ bindings using **nanobind**, as selected in [ADR-0005](../adr/0005-native-binding-library.md). Investigate Windows/Linux builds, Python 3.15 wheels, thread safety and ownership.
- **Scheduler:** Prototype in Python. Move measured bottlenecks to C/C++ only if justified; LibCarla already uses C++.
- **Concurrency:** Normal `def` callbacks use a managed thread pool; `async def` callbacks run on asyncio and must offload CPU-intensive work; process execution is an optional later backend.
- **Data:** Prefer frame-consistent immutable observations, contiguous native buffers and minimal copies; don't duplicate CARLA's authoritative state unnecessarily.
- **Advanced IPC:** ZeroMQ, distributed processing and shared-memory process transport are out of scope for the first prototype.

### GIL startup policy

`gil_policy` has three values:

| Value | Behavior |
| -- | -- |
| `stop` | Refuse scheduler startup if GIL is enabled. |
| `warn` (default) | Prominent noninteractive warning **every** scheduler start. |
| `allow` | No GIL warning or startup refusal. |

Default warning should clearly state that CPU-bound callbacks may not run in parallel, and point to `gil_policy="stop"` and `gil_policy="allow"`. No interactive prompt. Check actual GIL state at **scheduler initialization** and **worker-pool startup/reconfiguration**, and expose a readable `runtime.gil_enabled` property. No per-callback checks. Deferred/lazy imports can change the state after checks: discourage them in documentation; responsibility remains with developers. GIL-enabled operation normally reduces parallelism rather than automatically making execution incorrect. Features genuinely requiring GIL-free operation must fail clearly; inherently unsafe behavior must fail preemptively.

Test exact CPython 3.15 free-threaded builds of NumPy, SciPy, OpenCV, Pydantic/pydantic-core, PyArrow, PyTorch and nanobind. Import compatibility and thread safety are distinct tests.

## 3. Scheduler and callbacks

### Execution model

- `max_concurrency=1` by default **per registered callback**: no self-overlap, but unrelated callbacks (including within one vehicle scope) can run simultaneously.
- Positive integers >1 permit that many simultaneous invocations; `-1` removes the **per-registration** limit but not the finite global worker-pool limit; `0` is invalid (`ValueError`).
- Each callback belongs to an execution **scope** (initially simulation, environment and/or vehicle, as implemented). Dependencies, phase ordering and control ownership remain scope-local; cross-scope callback dependencies are disallowed in the prototype.
- A vehicle-scoped callback observes its own state and sensor-derived perceptions, **not** direct mutable access to another vehicle's actual state. An observed object corresponding to Vehicle B is not Vehicle B's live actor. Global ground truth can be exposed to appropriately scoped monitoring/orchestration callbacks.
- Other vehicles' decisions become visible only through subsequent simulation/sensor observations, not shared callback state. Precise sensor/frame timing needs implementation tests.

### Priorities and dependencies

- Signed integer `priority`, default `0`. Higher numbers are considered before lower numbers **among ready callbacks**.
- Equal-priority scheduling order is **not guaranteed** (even if initially registration ordered); completion order is not guaranteed by priority.
- `after=callback` and `after=[a, b]` mean wait for all named dependencies to complete under a documented success/error policy.
- Preprocess and validate dependency relationships as a **directed acyclic graph (DAG)**; reject cycles, impossible phase dependencies and invalid references before running. Add a beginner-friendly DAG explanation to developer documentation.

### Phases and barriers

Within a scope: **FIRST → MAIN → LAST**. Priorities and dependencies apply within phases; references may point to callbacks in the same or earlier phase, never later. `phase=FIRST` / `phase=LAST` is preferable to overloading `after=FIRST/LAST`.

At global scope: **INITIAL → participating scoped work → FINAL**. INITIAL blocks the beginning of scoped FIRST phases; FINAL waits for all participating scoped LAST phases. Scope-local FIRST/MAIN/LAST progress independently: Vehicle A's LAST need not wait for Vehicle B's MAIN. Document that global barriers can be substantial synchronization bottlenecks, particularly FINAL waiting for the slowest scope. This is a deliberate tool for deterministic work, not something the library should prevent. A future profiler should show barrier wait and blocking scopes. Exact barrier participation/scope registration semantics remain to be defined.

### Event backpressure

Use bounded queues with explicit policies, potentially `latest`, `all` (with bounded overflow handling), `skip` and `block`. No unbounded backlog. A designated owner controls synchronous world ticking. Sensor frames require alignment with frame identifiers. Cancellation, exceptions and dynamic registration semantics remain to be specified.

The hardware-independent frame dispatcher currently implements the lossless
`block` behavior with one bounded FIFO queue per scope. Admission is atomic per
scope, not as an all-scope broadcast. Later event types can evaluate separate
policies once their delivery and lifecycle contracts are defined.

### Cross-frame callback concurrency (prototype)

Default `max_concurrency=1` serializes invocations of the **same registration** across frames. Other registrations may run concurrently. `max_concurrency>1` or `-1` opts into overlap; the queue policy determines what happens to pending frames. The exact default pending-frame policy is still open and should not be conflated with the concurrency limit.

## 4. Controllers and proposals

**Normative design record:** [ADR-0001](../adr/0001-controller-proposals.md).
The ADR governs the detailed prototype contract; this section is a summary.

- One **authoritative controller** per vehicle/control scope, with nonoverlapping invocations (effectively `max_concurrency=1`); multiple low-level proposer callbacks may contribute.
- Each proposer belongs to **exactly one** controller and owns one logical proposal slot, backed by **two physical buffers**.
- Proposers compute outside the critical section; publication uses the controller's synchronized write-admission mechanism. A proposer requests access to **a writable slot**, not to physical buffer A/B.
- Controller-wide condition/state includes `swapping` and a boolean write-lock/lease per slot. Different proposers may publish simultaneously, but only one writer per slot. The swap gate blocks new write grants, waits until no slot has an active writer, flips all buffers, reopens admission, and invokes the controller against the frozen read side. Controller invocations never overlap.
- Controller receives a stable, filtered, read-only view of accepted frame-specific proposals. Reject older-frame publication overwriting newer-frame publication; do not deliver stale proposals. Stable view must remain valid throughout the controller invocation. Exact alias/mutability guarantees are limited in the prototype.
- **Default proposer API:** callback returns a value, or the unique `NO_UPDATE` sentinel to skip publication.
- **Advanced proposer API:** callback receives a `Proposal` publication handle and returns `None`; its `update(...)` / `value` publication can support opt-in behavior such as nonblocking `try_update`/drop-on-contention and early publication before further logging. The two signatures are distinct registration modes; do not mix return-value publication and handle publication.
- Higher-level decision persistence is **outside** proposal buffers and managed by developers/upstream functions. Future helpers may simplify it; no multi-frame validity scheme in the prototype.
- **Late-result rejection:** Scheduler/message-passer must not deliver stale proposals to the controller. Filtering by frame metadata is the initial guarantee; it does not govern a developer controller's separately saved state. Consider disabling filtering only if later profiling demonstrates a meaningful bottleneck.
- Advanced per-slot independent buffer swaps, incremental consumption and native leased buffer pools are **out of scope** initially.

Illustrative (not runnable) callback shapes:

```python
@vehicle.proposer()  # default: return-value mode
def steering(frame: FrameData) -> SteeringProposal | NoUpdateType:
    return NO_UPDATE if not frame.ready else SteeringProposal(angle=0.2)


@vehicle.proposer(mode='advanced')
def brake(frame: FrameData, proposal: Proposal[BrakeProposal]) -> None:
    result = calculate_brake(frame)
    proposal.update(result)  # scheduler handles synchronized publication
    log_result(result)  # can continue after publishing
```

`NO_UPDATE` is a **sentinel**, not `None` or a falsy value. The concrete typing, decorator names, nonblocking API and publication-handle lifecycle need implementation decisions.

## 5. Controller timing and deadlines: roadmap

**Prototype:** Controllers may wait for required proposal callbacks indefinitely, until interrupted/cancelled. Reliable `KeyboardInterrupt`/shutdown handling is essential. Deadline enforcement is **not** required in the first prototype.

**Later design proposal:** Each proposer can request a wall-clock deadline (e.g. 40, 50, 100 ms). With controller `deadline="auto"`, effective deadline is the **maximum** requested value (100 ms); with a controller cap of 80 ms, effective deadline is 80 ms and warn at registration/configuration about the 100 ms request. With `auto` and no requests, default to unlimited waiting. Clarify the deadline clock origin, whether synchronous mode ignores deadlines by default or opts into enforcement, and fallback behavior for real-time mode. Late-running proposer results must not be applied to subsequent frames. Arbitrary running Python threads cannot safely be forcibly killed.

## 6. Memory, safety, profiling and CI

- Native event/stream threads **must never invoke arbitrary user Python callbacks directly**; route via managed dispatch.
- On shutdown, stop native event delivery, cancel/drain callback work, and release resources in a safe order. Never allow callbacks after teardown.
- Prototype proposal storage may swap Python object references with read-only views. A read-only view does **not** necessarily prevent mutation via an existing writable alias; document this limitation. Future native leases/locks or buffer pools can strengthen guarantees without changing the high-level API.
- Buffer swaps should wait only for actual publication/write leases, not expensive calculation performed before publication. One slow writer may delay a controller-wide swap: document, benchmark and consider per-slot swaps only later.
- CI: repeated startup/shutdown with active sensors; cancellation; races in callback registration/destruction; GIL policies; free-threaded stress; dependency-cycle rejection; atomic write admission and swaps; stale frame rejection; overlapping proposer completions; one controller invocation at a time.
- Future profiler/debug console: simulation FPS, frame age, callback queue wait/runtime, worker saturation, skipped/dropped frames, deadline misses, per-scope barrier wait, buffer contention, GIL state, CPU/core usage and native copy costs.

## 7. Proposed milestones

1. Native LibCarla proof of concept using nanobind on free-threaded Python 3.15; benchmark representative binding calls, bulk snapshots and official API overhead.
2. Python scheduler prototype: managed worker pool, asyncio integration, scoped registrations, bounded queues, priority/phase/DAG validation and concurrency controls.
3. Implement **ADR-0001**: default/advanced proposer modes, `NO_UPDATE`, per-controller synchronized double-buffering, immutable filtered controller view and stale-result checks.
4. Lifecycle and concurrency CI integration tests; benchmark callback throughput across cores and under many vehicles.
5. Introduce controlled deadlines and fallback semantics; evaluate shared-memory multiprocessing and advanced IPC only if justified.
6. Polish typed public API, docs, diagnostics/profiler and packaging.

## 8. Open questions and future decisions

- LibCarla object ownership, callback lifetimes and shutdown integration.
- Scope hierarchy and explicit membership in global barriers.
- DAG registration timing, callback failure propagation, cancellation and phase transitions.
- Default pending-frame policy and cross-frame state/sensor alignment.
- Controller replacement policy, proposal types, publication handle semantics and `NO_UPDATE` type export.
- Deadline enforcement, real-time fallback and handling long-running callbacks.
- Memory alias safety, eventual buffer lease/pool optimization, IPC/ZeroMQ if needed.
- Native scheduler migration only after profiling.

## 9. Reference pointers

- [CPython free-threading](https://docs.python.org/3/howto/free-threading-python.html)
- [Free-threading package compatibility](https://py-free-threading.github.io/)
- [nanobind free-threading](https://nanobind.readthedocs.io/en/latest/free_threaded.html)
- [CARLA documentation](https://carla.readthedocs.io/)
- [Native binding investigation](../research/native-bindings.md) — synthetic
  free-threaded CPython 3.15 comparison and the basis for ADR-0005.
- [LibCarla-inspired stand-in](../research/libcarla-standin.md) and
  [callback shutdown investigation](../research/callback-shutdown.md) —
  synthetic lifecycle evidence, not production behavior.

### Decision record index

- **ADR-0001 (Accepted for prototype):** [Controller proposal publication and double-buffered synchronization](../adr/0001-controller-proposals.md)
- **ADR-0002 (Accepted):** [Parallel callback execution](../adr/0002-parallel-callback-execution.md)
- **ADR-0003 (Accepted):** [Unified parallel-first callback plan API](../adr/0003-unified-callback-plan-api.md)
- **ADR-0004 (Accepted for prototype):** [Frame-aware callback execution](../adr/0004-frame-aware-callback-execution.md)
- **ADR-0005 (Accepted):** [Selecting nanobind for native bindings](../adr/0005-native-binding-library.md)
