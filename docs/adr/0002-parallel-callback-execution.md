# ADR-0002: Parallel Callback Execution

**Status:** Accepted
**Date:** 2026-12-31

## Context

The existing `CallbackScope` validates scope-local priorities, dependencies, and FIRST/MAIN/LAST phases, then produces a sequential `CallbackPlan`. Independent callbacks should eventually run in parallel on free-threaded CPython 3.15, without requiring CARLA hardware. A flat sequential order alone cannot tell a parallel executor which callbacks are independent.

## Decision

For the first hardware-independent parallel backend:

1. Use a finite, configurable `concurrent.futures.ThreadPoolExecutor`. It must also behave correctly when the GIL is enabled; speedup is not guaranteed.
2. Preserve the existing sequential `CallbackPlan.execute()` behavior and public API.
3. Build an **immutable, validated dependency-graph snapshot** from the same scope registrations. Separate immutable plan data from mutable per-execution state (ready queue, futures, completion and failure tracking). Do not maintain a second independent set of graph-validation rules.
4. Within each phase, submit ready callbacks in descending signed priority. Equal-priority order is unspecified. Priority does not guarantee actual start or completion order.
5. Run independent callbacks concurrently, including callbacks in the same scope. A callback becomes eligible only after all its dependencies have completed successfully.
6. Enforce strict **FIRST → MAIN → LAST** barriers: no callback in the next phase starts until every callback in the current phase completes successfully.
7. Return results in the validated sequential plan's order, regardless of actual completion order.
8. Use **fail-fast scheduling with orderly draining**: after the first failure observed by the scheduler, submit no further work; allow already-running callbacks to finish; propagate that observed exception after draining. Do not run dependents of failed callbacks. Do not forcibly terminate Python threads.
9. Keep this milestone scope-local and synchronous from the caller's perspective. Do not add asyncio, multiprocessing, cross-frame scheduling, global INITIAL/FINAL phases, controller proposal buffering, CARLA integration, or native bindings.

The parallel plan is reusable: each execution owns its own scheduling state. **Concurrent invocations of the same plan are not yet permitted**, to avoid bypassing the future per-registration `max_concurrency=1` default. Reject overlapping executions clearly; reconsider when cross-frame registration-level concurrency control exists.

## Alternatives

- **Reuse only the flattened sequential plan:** rejected because it loses independence and dependency relationships.
- **Implement native scheduling:** deferred until Python performance is measured.
- **Asyncio or multiprocessing:** deferred; neither is needed to prove thread-based DAG execution.
- **Cancel running callbacks on failure:** rejected because Python threads cannot be safely forcibly stopped.

## Consequences

- Independent callbacks can make progress concurrently; users remain responsible for thread safety of their shared mutable data.
- The executor introduces synchronization and worker-pool overhead; benchmarks must measure actual gains on free-threaded Python rather than assume them.
- Results are stable in plan order, but side effects and completion order are not deterministic.
- A failure may still be followed by side effects from work already running when the failure was observed.
- **Configurable failure policies are future work**, tracked through a GitHub Issue. Candidate policies include continuing independent branches, skipping failed dependency chains, and aggregating exceptions. Do not implement them in this milestone.
- Cross-frame overlap and global barriers remain separate architectural decisions.

## Verification

- Prove two independent callbacks overlap using `threading.Event`/barriers rather than sleep-based timing assertions.
- Verify dependencies, ready-callback priorities, and strict FIRST/MAIN/LAST barriers under concurrency.
- Verify stable result ordering despite reversed completion order.
- Verify first-observed failure stops new submissions, drains active work, and propagates the exception.
- Verify repeated sequential executions and parallel-plan reuse; reject simultaneous execution of one plan.
- Verify worker cleanup after success and failure, and no CARLA or native build requirements.
- Run Ruff, formatting checks, and pytest on CPython 3.15; include free-threaded execution in CI when available.
