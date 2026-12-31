# ADR-0006: Frame Orchestration and Controller Execution Boundaries

**Status:** Accepted
**Date:** 2026-12-31

## Context

The hardware-independent runtime currently provides three independent capabilities:

- `CallbackPlan` validates and executes scope-local callback graphs for a supplied `FrameData`.
- `FrameDispatcher` admits frames to bounded per-scope queues, processes each scope in admission order, and reports background failures at shutdown. Multi-scope admission is not atomic.
- `ControllerRuntime` coordinates frame-specific proposer publication and invokes one authoritative controller, with independent lifecycle and shutdown semantics.

There is not yet a public way to associate the completion of an individual dispatched frame with its participating scopes. Aggregate counters cannot establish whether a particular controller's prerequisites have completed. Directly coupling dispatcher workers to controller internals would obscure ownership, make failure handling difficult, and complicate future native ingress.

## Decision

### Ownership and composition

- Keep callback scheduling, frame dispatch, and controller proposal publication as independently usable subsystems with their existing responsibilities.
- Introduce a composition/orchestration layer that coordinates them through public contracts. Neither `FrameDispatcher` nor `CallbackPlan` knows about `ControllerRuntime`, and `ControllerRuntime` does not own dispatcher queues or callback graphs.
- Each controller declares the scope results it requires for a given frame. Controller readiness is determined from those explicit prerequisites, not from an implicit all-scope or global frame barrier.
- Unrelated scopes and controllers may progress independently. One controller runtime continues to serialize its own invocations and retains ownership of its proposer publication boundary.

### Frame completion and triggering

- Frame dispatch exposes an explicit per-submission completion record/receipt for each successfully admitted scope. It identifies the relevant frame and scope, and makes success or failure observable without interpreting aggregate diagnostics.
- Preserve the dispatcher's existing non-atomic multi-scope admission semantics. A partially admitted submission must identify which scopes accepted the frame; it must not be represented as a successful all-scope broadcast. The implementation must define how receipts remain accessible when admission is interrupted or rejected partway through.
- The orchestrator triggers a controller once for each eligible, accepted orchestration delivery after all of that controller's declared prerequisites for the frame complete successfully. It must not run the controller's proposer callbacks separately and then run them again through `ControllerRuntime.run_frame()`.
- A frame identifier alone is not a globally unique delivery key: the existing controller runtime permits repeated frame IDs. Delivery identity and duplicate-trigger prevention must therefore be explicit within the orchestration lifecycle.

### Failures and lifecycle

- If a declared prerequisite fails, do not invoke the dependent controller for that delivery. Record and surface the failure explicitly. Unrelated controllers continue, and later frames remain eligible unless shutdown or another explicit policy prevents them.
- A controller/proposer failure is likewise surfaced without implicitly stopping unrelated controllers. Do not silently discard failures or manufacture fallback control outputs.
- Shutdown first closes new orchestration admission and stops upstream producers, then drains accepted scope work and any eligible controller work, and finally releases owned resources. Existing subsystem shutdown contracts remain authoritative; orchestration must not forcibly terminate running Python callbacks.
- Future native ingress must respect this ownership and shutdown sequence, including stopping native event production before releasing resources used by Python dispatch.

## Consequences

This establishes a reusable frame-completion contract and an explicit controller-readiness model. Controllers need not wait for unrelated scopes, and the three runtimes remain independently testable and usable. The tradeoff is additional orchestration state for delivery identity, partial admissions, prerequisites, failure propagation, and orderly shutdown.

This ADR governs the architecture across multiple Issues and PRs. Public class names, receipt implementation (`Future`, `Event`, or another mechanism), storage/retention, worker ownership, and detailed exception types belong in the living design specification and implementation reviews.

## Deferred

- Native LibCarla ingress and sensor-frame alignment.
- Global `INITIAL`/`FINAL` barriers, dynamic prerequisite changes, deadlines, controller fallback, frame skipping, and cancellation/forced shutdown.
- Atomic multi-scope broadcast, automatic worker sizing, persistent callback pools, and cross-frame proposal persistence.

## Verification

Hardware-independent tests using synthetic `FrameData` must demonstrate:

- Per-scope completion and failure are attributable to the correct admitted delivery, including partial multi-scope admission.
- A controller starts only after its declared successful prerequisites and is triggered no more than once for that delivery.
- A failed prerequisite suppresses only dependent controller execution; unrelated controllers and later eligible frames continue.
- Distinct controllers progress independently while each `ControllerRuntime` retains its serialization and proposal-publication guarantees.
- Shutdown rejects new work, drains accepted work in dependency order, reports failures, and does not leak workers or resources.

No CARLA server, native binding, or GPU is required for this verification.
