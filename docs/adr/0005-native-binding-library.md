# ADR-0005: Selecting a Binding Library for the First Native Prototype

**Status:** Proposed
**Date:** 2026-12-31

## Context

The project plans to bind directly to LibCarla and prefers free-threaded
CPython 3.15. Existing ADRs defer native bindings, and the project plan leaves
nanobind versus pybind11 open. Both libraries currently document free-threaded
support. A synthetic Linux proof of concept built and passed ownership,
callback, exception, import, GIL-state, and concurrent native-call checks with
both on CPython 3.15.3 free-threaded.

The evidence is sufficient to prefer one candidate for the next prototype, but
not to establish LibCarla's ownership rules, platform support, or performance.

## Decision

For the next **isolated native prototype**, prefer nanobind. Its explicit
CMake `FREE_THREADED` build option and free-threading-aware supplemental locks
fit the project's free-threaded-first target. This proposal does not accept a
production binding choice, add a runtime dependency, or authorize changes to
the scheduler.

pybind11 remains viable. Its module-level `mod_gil_not_used()` opt-in also
passed the free-threaded import and concurrency smoke tests. Revisit the
preference after a LibCarla object-lifetime and callback prototype, Windows
validation, and a packaging decision.

## Alternatives

- **pybind11 for the first prototype:** technically supported and passed the
  same Linux smoke tests. Not preferred because its opt-in is a safety promise
  without the documented free-threading-specific lock helper that influenced
  this proposal; ordinary C++ synchronization remains an option with either
  library.
- **Defer all preference until LibCarla integration:** avoids choosing from a
  synthetic API, but loses the opportunity to make the next prototype
  repeatable around one candidate. The preference remains explicitly
  provisional.

## Consequences

The next experiment can focus on nanobind while keeping the Python-facing
contract independent of the binding implementation. The choice must be
reconsidered if real LibCarla ownership, callback behavior, platform builds,
packaging, or measurements favor pybind11.

Neither library makes LibCarla thread-safe or defines its object lifetimes.
Windows, GIL-enabled builds, wheel distribution, and performance were not
tested. This Proposed ADR must not be treated as Accepted or as authorization
to add either library to production dependencies.

## Verification

- Both candidates built against CPython 3.15.3 free-threaded headers and
  passed the same standalone synthetic API checks on Linux.
- The next decision review requires LibCarla lifetime/callback evidence and a
  Windows build; performance claims require reproducible measurements.
