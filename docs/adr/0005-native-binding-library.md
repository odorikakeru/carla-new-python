# ADR-0005: Selecting Nanobind for Native Bindings

**Status:** Accepted
**Date:** 2026-12-31

## Context

The project plans to bind directly to LibCarla and prefers free-threaded
CPython 3.15. Existing ADRs defer native bindings, and the project plan leaves
nanobind versus pybind11 open. Both libraries currently document free-threaded
support. A synthetic Linux proof of concept built and passed ownership,
callback, exception, import, GIL-state, and concurrent native-call checks with
both on CPython 3.15.3 free-threaded.

The subsequent LibCarla-inspired stand-in exercised shared ownership,
invalidation, native event handoff, and shutdown coordination without CARLA.
These experiments do not establish LibCarla's ownership rules, platform
support, or performance.

## Decision

Use **nanobind** for the project's native C++/Python bindings, including
future direct LibCarla integration. Its explicit CMake `FREE_THREADED` build
option and free-threading-aware supplemental locks fit the project's
free-threaded-first target.

This decision selects a binding library; it does not add a production
dependency, implement native integration, or settle ownership, thread safety,
callback lifecycle, packaging, or supported-platform behavior. Those require
separate design and validation.

## Alternatives

- **pybind11:** technically viable and passed the same Linux smoke tests. Its
  free-threaded module opt-in is also a thread-safety promise; nanobind's
  explicit build option and documented supplemental locks were preferred.
  Ordinary C++ synchronization remains available with either library.
- **Defer selection until LibCarla integration:** avoids choosing from a
  synthetic API, but postpones a consistent basis for native development.

## Consequences

Native development can target nanobind while keeping Python-facing contracts
independent of binding implementation details. Nanobind does not make
LibCarla thread-safe or define its object lifetimes. Windows, GIL-enabled
builds, real LibCarla integration, wheel distribution, and performance have
not been tested in these experiments.

The shutdown experiment explores an admission-and-drain approach, but does
not establish a production callback shutdown contract. A later materially
different library choice requires a superseding ADR.

## Verification

- Both candidates built against CPython 3.15.3 free-threaded headers and
  passed the same standalone synthetic API checks on Linux.
- The [stand-in](../research/libcarla-standin.md) and
  [callback shutdown investigation](../research/callback-shutdown.md) test
  additional lifecycle scenarios on Linux, without CARLA.
- Real LibCarla lifetime/callback evidence and Windows validation remain
  necessary for integration; performance claims require reproducible
  measurements.
