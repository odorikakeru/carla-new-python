# ADR-0001: Controller Proposal Publication and Double-Buffered Synchronization

**Status:** Accepted for prototype  
**Date:** 2026-12-16  
**Related plan:** [Project Planning Document](..\planning\project-plan.md)
**Scope:** Vehicle/control-scope proposal publication, controller invocation and synchronization

## Context

The new CARLA client must allow multiple low-level control functions to run concurrently while ensuring a vehicle has only one authoritative controller. Developers should not manage locks, buffer indices or proposal collection themselves. The system must scale across vehicles and free-threaded Python without allowing outdated or partially written proposals to reach controllers.

A queue per proposer could accumulate obsolete outputs. A single mutable value per proposer is bounded but risks mutation during controller execution. We discussed immutable reference snapshots, per-slot locks, double/triple buffering, and finally settled on **controller-coordinated double buffering with a short synchronized publication phase**.

## Decision

### 1. Ownership and scope

- One authoritative controller per vehicle/control scope; controller callbacks **never overlap**.
- Multiple proposer callbacks may be registered to that controller; each proposer is attached to **exactly one controller**.
- Each proposer has one logical slot with **two physical buffers** (read and write roles). A proposer never sees physical buffer identity.
- Controller scopes are independent. No cross-vehicle controller/proposer dependencies or mutable actor access through vehicle-scoped callbacks.

### 2. Two explicit proposer interfaces

**Simple/default mode:**

```python
@vehicle.proposer()
def simple_proposer(frame: FrameData) -> ProposalValue | NoUpdateType:
    return calculate(frame)
```

The scheduler publishes the callback's return value **after the callback finishes**. Returning the unique `NO_UPDATE` sentinel leaves the slot unchanged; `None` is not implicitly equivalent to `NO_UPDATE` because `None` might be a legitimate value for some proposal types. Exact typing and names are provisional.

**Advanced mode:**

```python
@vehicle.proposer(mode="advanced")
def advanced_proposer(frame: FrameData, proposal: Proposal[ProposalValue]) -> None:
    value = calculate(frame)
    proposal.update(value)
    log_result(value)
```

The `Proposal` parameter is a **publication handle**, not unrestricted access to a physical buffer. It can eventually offer nonblocking publication (`try_update`, discard if busy) and early publication followed by further work. The callback returns `None`. The two modes must be registered distinctly; a callback must not publish through a handle and also return a second proposal. Advanced handle lifetime, multiple updates in one invocation, and the exact `NO_UPDATE` behavior of `update()` are implementation details to validate.

### 3. Controller-level write admission and atomic swap

Use **one controller-level `threading.Condition`** (or equivalent) to protect:

- `swapping: bool` (new write admissions paused),
- `write_locks: list[bool]` (one active write lease per proposer slot),
- the current buffer-role mapping and per-slot frame/version metadata.

Proposer publication:

1. Perform expensive calculation **outside** any write lease.
2. Request write access to the logical proposer slot.
3. Under the controller condition, wait until `not swapping and not write_locks[slot]`, then atomically set that slot's write flag.
4. Publish to the currently writable buffer, rejecting any result that would overwrite a newer accepted frame/version.
5. Clear the slot's write flag and notify waiting threads, including on exceptions.

Controller invocation:

1. Under the same condition, set `swapping=True` **before waiting**, preventing new write leases.
2. Wait until **all** slot write flags are false (`not any(write_locks)`). The controller does not need to track how many writers are waiting; waiting writers simply receive whichever buffer is writable after the swap.
3. Flip **all** slots' buffer roles as one coordinated boundary and form a filtered read-only proposal view for the intended frame.
4. Set `swapping=False`, notify waiting proposers, and invoke the controller with the frozen read side. The controller's next invocation cannot begin until this one completes.

A `Condition` is necessary: testing and setting boolean flags must be atomic with respect to other threads on free-threaded CPython. Holding the condition lock during calculation or controller execution is prohibited. Write leases are short; the controller waits for **publication**, not the whole proposer callback.

### 4. Freshness and immutability

- Every published proposal carries a source frame/version identifier.
- An older invocation must not overwrite a newer published proposal, even when `max_concurrency>1`.
- The controller receives only eligible proposals for its invocation. **Scheduler-side late/stale result rejection is a prototype guarantee.** This does not prevent user-authored controller code from independently retaining old state.
- Controller reads a stable view while running; the next swap waits until that controller returns. Writers publish only to the other buffer.
- Initially use read-only views/immutable metadata and reference replacement where feasible. **A read-only view is not absolute protection against mutation through external writable aliases.** This is an acknowledged prototype limitation; stronger native ownership/lease controls may be added later.
- Frame-specific low-level outputs belong here; persistence of high-level decisions belongs to upstream code, not proposal buffers. No multi-frame proposal-lifetime API in the prototype.

### 5. Concurrency constraints

- Default `max_concurrency=1` per proposer registration; positive values >1 or `-1` allow self-overlap, subject to finite global workers; `0` invalid.
- Concurrent calculations for the same proposer are allowed when configured, but only one publication lease per slot at a time.
- Different proposer slots can hold write leases simultaneously.
- Only one controller invocation can run at once for a scope.
- Per-slot independent swaps and incremental controller consumption are **out of scope** for the prototype.

## Why this design

- **Need/Can:** simple proposers return values; advanced users opt into a publication handle without managing physical buffers.
- **Bounded storage:** fixed slots avoid proposal queues growing with callback throughput.
- **Minimal copies:** swap roles or references rather than copying large payloads into controller input.
- **Encapsulation:** controller-level synchronization is independent for each vehicle/control scope.
- **Predictable snapshot:** the controller sees one coordinated read-side view, not a stream of partial arrivals.
- **Parallelism:** expensive calculation occurs outside the critical section; separate proposers may publish concurrently.

## Trade-offs and accepted limitations

1. One long-held write lease delays the entire controller swap. This is acceptable initially; profile contention before considering per-slot swapping.
2. Two buffers suffice because swaps occur only at controller invocation boundaries and controller invocations do not overlap. A controller must not retain its read-side buffer references for asynchronous use beyond its invocation unless a future explicit lease mechanism supports that.
3. An advanced proposer may publish and then continue logging; its callback may still be active when the controller runs. Only the published value is part of that controller snapshot. Lifecycle and failure semantics need tests.
4. A callback returning `NO_UPDATE` does not clear the old physical buffer. The frame filter determines whether that old value is eligible.
5. No automatic data-lifetime policy for higher-level instructions. Developer responsibility for now.
6. No promise that read-only Python views defeat all writable aliases in the prototype.
7. No opt-out from stale-result filtering initially; reconsider only if measured cost warrants it.

## Rejected or deferred alternatives

- **Unbounded proposal queues:** risk stale backlogs and memory growth.
- **Per-proposer independent swaps/locks as the main controller model:** more complex controller semantics; future advanced optimization only.
- **Triple buffering/buffer pools:** unnecessary under nonoverlapping controller execution and synchronized swaps; reconsider if ownership/lifetime needs change.
- **Mandatory copying:** too expensive for large native payloads; optional explicit writable copies remain possible.
- **Multi-frame proposal validity:** belongs upstream, not in the low-level proposal store.
- **Complex IPC/ZeroMQ:** unrelated to the first local prototype.

## Prototype acceptance tests

1. Two proposers publish simultaneously to different slots; both complete without unnecessary serialization.
2. Two invocations of one proposer contend for the same slot; only one holds its lease at a time.
3. The controller requests a swap while a writer is active; new write requests wait, active writer finishes, swap occurs, and waiting writer then receives the newly writable buffer.
4. `not any(write_locks)` is evaluated under synchronization; no writer can slip between the check and role flip.
5. Controller runs with stable read-side values while producers write to the opposite buffers.
6. A second controller invocation never starts before the previous invocation finishes.
7. Frame 102 publication followed by late frame 101 publication does not replace the newer value.
8. A `NO_UPDATE` return leaves storage unchanged and does not expose stale data for a new frame.
9. Advanced callback publishes early, then continues work; controller sees only a completed published value.
10. Exceptions and cancellation always release write leases; shutdown with waiting writers does not deadlock.
11. GIL-disabled stress tests exercise admission, swapping and stale filtering under concurrent workers.
12. Controller scopes for different vehicles operate independently.

## Open implementation details (not blockers to accepting this ADR)

- Exact `ProposalValue` type protocol, `NoUpdateType` export and decorator mode naming.
- Whether `proposal.value = x` is supported in addition to `proposal.update(x)`; both should share publication semantics.
- Advanced nonblocking write API and outcome reporting; avoid a silent failure that users mistake for publication.
- Per-slot version comparison when multiple updates target the same frame.
- Memory alias/ownership protections in native bindings.
- Failure and cancellation behavior for advanced callbacks after early publication.
- Controller deadline and fallback behavior (separate roadmap item).

## Consequences

This ADR is the **first accepted architectural decision** for the prototype. It defines the contract between proposers, the scheduler's publication mechanism, and the authoritative controller. Future optimization may replace the internal storage or synchronization mechanism **without changing the simple return-value API or the observable freshness/snapshot guarantees**.
