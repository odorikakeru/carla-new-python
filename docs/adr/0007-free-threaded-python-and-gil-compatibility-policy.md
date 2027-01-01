# ADR-0007: Free-Threaded Python and GIL Compatibility Policy

**Status:** Proposed
**Date:** 2027-01-01

## Context

`carla-new-python` targets high-concurrency callback scheduling, frame orchestration, and nanobind-based native integration. A free-threaded CPython build can run with its GIL disabled, but a dependency may enable the GIL at runtime. A runtime policy is needed so developers understand when the intended concurrency model is unavailable without compromising correctness or silently changing the application's behavior.

## Decision

- Target free-threaded CPython 3.15 with the GIL disabled as the primary execution environment.
- All shared-state correctness and native lifetime guarantees must hold without GIL serialization.
- Support GIL-enabled execution as a compatibility mode, with an explicit runtime policy: `warn` (default), `stop`, or `allow`.
- `warn` continues with a prominent noninteractive warning; `stop` refuses parallel-runtime initialization; `allow` continues without a policy warning when the GIL is enabled.
- Check observed runtime GIL state at meaningful initialization boundaries rather than on every callback or frame, and expose it to developers.
- Native bindings and blocking shutdown operations must remain safe in both GIL states. GIL compatibility must not dictate the primary parallel architecture.

## Consequences

The project prioritizes genuine free-threaded execution while retaining compatibility with dependencies that enable the GIL. Developers can choose strict failure, visible warning, or explicit acceptance of the compatibility mode. This adds runtime detection, diagnostic, testing, and cleanup requirements. GIL-enabled execution may not provide CPU-bound Python parallel speedup.

Implementation details, including configuration names, detection APIs, warning deduplication, and exact check locations, are maintained in [the living GIL policy design](../design/gil-policy.md).

## Verification

- Verify free-threaded CPython 3.15 execution with the GIL disabled.
- Verify `warn`, `stop`, and `allow` behavior with the GIL enabled.
- Verify correct cleanup when `stop` refuses initialization.
- Verify thread safety and native resource lifetimes independently of GIL serialization.
- Confirm checks do not occur on every callback/frame and that runtime state is inspectable.
