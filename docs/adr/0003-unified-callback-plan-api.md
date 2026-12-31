# ADR-0003: Unified Parallel-First Callback Plan API

**Status:** Accepted
**Date:** 2026-12-31
**Supersedes:** The public API portion of ADR-0002

## Context

ADR-0002 preserved the existing sequential `CallbackPlan.execute()` API while
introducing a separate parallel plan. That split exposes two plan types and two
builders for the same validated graph. The project is still experimental and
has no stable external API, so the prototype interface can be simplified
without a compatibility migration.

## Decision

- Expose one `CallbackPlan` backed by the immutable validated dependency graph.
- Make `CallbackScope.build_schedule()` return that plan.
- Make `CallbackPlan.execute()` parallel by default with a provisional
  `max_workers=4`.
- Accept a positive integer `max_workers` override for each execution, including
  `1` for serialized worker-pool execution. The override is runtime state and
  does not mutate the immutable plan.
- Remove `ParallelCallbackPlan` and `build_parallel_plan()` from the public API.
- Preserve ADR-0002's graph validation, phase barriers, dependency rules,
  priority handling, bounded submissions, stable result ordering, failure
  handling, resource cleanup, and prohibition on overlapping runs.

## Consequences

Users need to learn only one plan builder and one execution method. Parallel
execution becomes the default behavior, while a single-worker override keeps a
simple serialized execution path. This intentionally breaks the prototype's
sequential-by-default and parallel-plan APIs.

Automatic worker selection is deferred. The initial explicit default remains
four workers until workload and runtime-capacity behavior is designed.

## Verification

Tests cover parallel execution without an override, `max_workers=1`, invalid
worker counts, non-mutating overrides, graph validation, scheduling guarantees,
fail-fast draining, repeated execution, and overlap rejection.
