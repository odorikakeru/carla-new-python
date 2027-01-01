# Python Free-Threading and GIL Runtime Policy

**Status:** Living design specification, proposed implementation
**Scope:** All Python scheduling, dispatch, orchestration, controller, and native binding components
**Architectural decision:** See proposed ADR-0007 (when accepted)

## Purpose

The primary target is free-threaded CPython 3.15 with the GIL disabled. Parallel execution and native bindings must be correct without relying on GIL serialization. A GIL-enabled interpreter or runtime remains a compatibility mode, not the preferred execution model.

## Policy contract

| Policy | GIL disabled | GIL enabled |
| --- | --- | --- |
| `warn` (default) | Continue normally | Continue with a prominent, noninteractive warning |
| `stop` | Continue normally | Refuse initialization of the affected parallel runtime with an actionable error |
| `allow` | Continue normally | Continue without a GIL-policy warning |

Policies govern the runtime response to GIL state, not whether callbacks are thread-safe. A `warn` or `allow` setting does not guarantee CPU-bound parallel speedup.

## Detection and initialization

- Check at meaningful initialization boundaries, particularly scheduler initialization and worker-pool startup, rather than per callback or per frame.
- The runtime must expose its observed GIL state and configured policy through a documented inspection interface.
- Detect the *runtime* GIL state, not merely whether Python was compiled with free-threading support. A dependency can cause the GIL to be enabled after startup.
- Do not silently import optional dependencies simply to perform checks; avoid repeated checks or surprising import side effects.
- When `stop` is selected, fail before starting owned worker resources whenever possible; partial initialization must clean up safely.
- Under `warn`, emit a prominent warning once per meaningful initialization context, without asking for interactive confirmation. Avoid flooding logs during repeated frame execution.

**Implementation status:** The callback, dispatch, orchestration, and native-ingress
runtime does not yet implement a shared `stop` / `warn` / `allow` API, GIL-state
inspection, warnings, or initialization hooks. Native ingress deliberately does
not add a second policy. The precise public API, detection mechanism, warning
category, and shared check locations remain implementation decisions for a
separate focused follow-up.

## Concurrency and native interoperability

- Never rely on the GIL as the sole lock for shared Python/C++ state.
- Native bindings must declare and support the appropriate free-threaded nanobind behavior for the selected version.
- Use explicit synchronization and well-defined object ownership, publication, and teardown rules.
- Avoid blocking native joins while holding a GIL that another thread might need; do not hold native locks across Python calls that can block or re-enter native code.
- Treat the GIL-enabled path as a safety/compatibility requirement, not a reason to serialize the primary design.

## Verification

- Test on free-threaded CPython 3.15 with the GIL disabled as the primary configuration.
- Exercise all three policy modes with the GIL enabled, verifying continuation, warning, or initialization refusal as specified.
- Verify detection after a runtime GIL-state transition where reproducible, without introducing a dependency solely to force the transition in production.
- Verify that `stop` leaves no leaked workers or partially initialized owned resources.
- Test native lifecycle and callback concurrency in both GIL states; standard CPython tests do not substitute for free-threaded tests.
- Record interpreter version, build type, actual GIL state, nanobind version, and platform in test reports.

## Open implementation questions

1. Public configuration and inspection API names and scope (process-level versus runtime-instance policy).
2. Exact GIL detection mechanism on CPython 3.15 and how to detect a state change after initialization.
3. Warning category, deduplication scope, and diagnostic information.
4. Which runtime initialization boundaries require checks, and how `stop` interacts with partial startup cleanup.

Keep these details here rather than creating separate ADRs unless they materially change the architectural commitment.
