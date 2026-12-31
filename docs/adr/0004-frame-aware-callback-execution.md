# ADR-0004: Frame-Aware Callback Execution

**Status:** Accepted for prototype  
**Date:** 2026-12-31

## Context

The current hardware-independent scheduler registers zero-argument callbacks and executes an immutable, validated graph in parallel by default. CARLA-oriented callbacks need a consistent frame identity and time context. Supporting both zero-argument and frame-argument callbacks would complicate typing and invocation without sufficient benefit at this experimental stage.

## Decision

1. Introduce a small, immutable, typed `FrameData` value with `frame_id: int` and `timestamp: float`. It represents caller-supplied frame metadata, not a CARLA snapshot. The caller is responsible for supplying valid, monotonically increasing frame IDs within a session; the prototype does not own a session or validate cross-call monotonicity.
2. Every **frame-triggered** callback accepts exactly one positional `FrameData` argument. This applies to decorator and direct registration. Zero-argument frame callbacks are removed, without compatibility adapters or signature introspection. A callback that does not need the data may name its parameter `_frame`.
3. `CallbackPlan.execute(frame: FrameData, *, max_workers: int = 4)` passes the **same frame object** to every callback executed for that invocation. Preserve parallel-first execution, dependencies, signed priorities, FIRST/MAIN/LAST barriers, ordered results, and fail-fast orderly draining.
4. Preserve the existing immutable plan snapshot. Frame data and mutable execution state belong to the invocation, not the plan or registration handle. Do not cache a frame in a plan.
5. `execute(frame)` remains synchronous from the caller's perspective. The same plan rejects overlapping executions, as already established. Sequential calls process one frame to completion before the caller starts the next; there is no internal frame queue, frame dropping, or automatic simulation ticking.
6. Scopes remain independent. The scheduler does not grant callbacks access to another scope's mutable state; future vehicle-specific observation views can extend the frame contract separately.
7. The one-frame-argument rule applies to **frame-triggered callbacks only**. Future collision, sensor, lifecycle, or other event callbacks may use their own typed context objects.

## Alternatives

- **Retain zero-argument callbacks or support both signatures:** rejected; extra registration and invocation complexity for limited convenience.
- **Automatically inspect callback signatures:** rejected; unnecessary runtime magic and weaker API clarity.
- **Introduce frame queues and cross-frame concurrency:** deferred until explicit backpressure and registration-level concurrency policies are designed.
- **Add CARLA-specific actor/sensor state to `FrameData`:** deferred until native integration and scope-specific observation contracts are designed.

## Consequences

- This intentionally breaks the existing zero-argument prototype API; all tests and examples must be updated.
- Frame metadata is consistent within one execution, but this alone does not guarantee sensor synchronization or simulation determinism.
- Callers must provide frame metadata and invoke the plan for each frame. A future dispatcher may automate this.
- The default per-registration non-overlap objective is not fully enforced across **different plans sharing registrations**; that remains a separate future milestone.

## Verification

- Test that all callbacks in one execution receive the identical `FrameData` instance, including independent concurrent callbacks and dependent callbacks.
- Test immutable frame fields and that the plan can be reused with different frames without retaining an earlier frame.
- Test decorator and direct registration with frame-argument callbacks; update existing scheduler tests and documentation.
- Test that a zero-argument callback is not silently adapted; its invocation fails clearly under the new contract.
- Verify priorities, dependencies, phase barriers, ordered results, fail-fast draining, plan overlap rejection, and `max_workers=1` remain correct.
- Run Ruff, formatting checks and pytest without CARLA, Unreal Engine, native bindings, or a GPU.
