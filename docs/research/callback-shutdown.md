# Callback shutdown investigation

**Status:** Experiment; no production API or architectural decision
**Date:** 2026-12-31

## Scope and model

The [LibCarla-inspired stand-in](libcarla-standin.md) demonstrated that
stopping its native producer does not drain an already removed event or its
Python callback. To investigate that gap, `shutdown.py` adds a separate,
caller-driven `DrainingDispatch`. It wraps the existing synthetic sensor; it
does not modify the scheduler, integrate real LibCarla, retain user callbacks,
or call Python from a native thread.

The experiment uses one condition to coordinate event removal, admission, and
closure. It counts admitted callbacks by calling thread and never holds the
condition while running user code or stopping the native producer:

1. `dispatch_one` checks that admission is open, takes a ready event, and
   records an active callback under the same condition. It calls the callback
   on the caller's thread, decrementing the count in `finally`.
2. `stop` closes admission, stops and joins the synthetic producer, discards
   queued events via the sensor, then waits for all admitted callbacks.
   Concurrent callers share the stop and each waits for the drain.
3. A callback calling `stop` on its own dispatcher receives `RuntimeError`,
   including when another thread is already stopping. It cannot synchronously
   wait for itself. Nested dispatch is counted correctly.
4. If the underlying `stop` raises, the exception propagates, admission stays
   closed, and another `stop` can retry. Callback exceptions likewise
   propagate to the dispatch caller without leaking admission.

These are **experimental semantics**, not a recommendation to expose this
particular API. The guarantee depends on every consumer and stop operation
using this wrapper: direct access to the sensor bypasses its accounting. A
callback may start after closure begins if it was admitted before closure, but
every admitted callback must finish before a successful `stop` returns.

## Results

On Ubuntu 24.04 with CPython 3.15.3 free-threaded, nanobind 3.1.0, GCC 13.3.0
and CMake 4.1.2, the standalone tests exercised:

- A blocked callback, rejection of new deliveries after closure, and a
  successful drain before `stop` returns.
- A controlled race between event removal and stop, callback exceptions,
  nested dispatch, self-stop, and self-stop concurrent with external stop.
- Concurrent stop callers and retry after a synthetic native-stop failure.
- A fresh subprocess with an active callback, explicit external stop, callback
  release, thread joins, retained no-GIL state, and normal interpreter exit.

All 21 stand-in and shutdown tests passed, including 10 additional runs of the
10 shutdown tests. The default project suite passed 50 tests; Ruff lint and
format checks passed, including the experiment files. These are bounded tests,
not proofs against races or deadlock. No CPU speedup is claimed.

## Trade-offs and open questions

Draining necessarily waits for callbacks to finish. A hung callback or a
callback waiting on the stopping thread can block shutdown indefinitely;
Python cannot safely force-stop a running thread. The experiment has no
timeout, cancellation, queue policy choice, or independent worker pool. A
production design must decide how to report incomplete draining and what
resources remain valid when shutdown cannot complete.

Rejecting self-stop is one possible policy. Alternatives include a nonblocking
request-stop operation followed by a separate external join, or deferred
shutdown managed by an owner. They need explicit rules for concurrent calls,
exception reporting, reentrancy, and callback lifetimes before selection.

The subprocess test covers **explicit shutdown before interpreter exit only**.
It does not establish safety if shutdown is omitted, if callbacks or native
threads survive into finalization, or if Python objects are released from
LibCarla threads. Windows/MSVC, sanitizers, real LibCarla unsubscribe and
in-flight delivery behavior, asynchronous callbacks, multiple interpreters,
and integration with production dispatch were not tested. Resolve these
before claiming a production shutdown guarantee or changing an accepted ADR.
