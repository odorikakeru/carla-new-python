# ADR 0001: Controller proposals

**Status:** Accepted design; not implemented. This is part of an experimental
project and does not establish exact public API names.

## Context

Future vehicle control needs to combine results from multiple callbacks while
giving each controller a stable view at its invocation boundary, including under
free-threaded execution.

## Decision

- Each vehicle scope has one authoritative controller; controller scopes do not
  overlap. Multiple proposer callbacks may contribute, each belonging to exactly
  one controller.
- Each proposer has two buffers. All proposer buffers for a controller swap
  together at the controller invocation boundary.
- A single controller-level condition protects swap coordination and per-slot
  boolean write locks. Proposers compute outside publication locks. For a swap,
  the controller blocks new write admission, waits for active writers, swaps
  the buffers, and reads a stable filtered view.
- The default proposer callback returns a typed proposal value or a `NO_UPDATE`
  sentinel. An advanced callback accepts a `Proposal` publication handle and
  returns `None`, allowing early or nonblocking publication.
- Frame/version checks reject stale results. Higher-level decision persistence
  is outside the proposal layer.

## Open questions

The native buffer implementation and exact public API names remain open.
Scheduling and publication behavior still need a Python prototype and validation;
this decision does not claim an implementation or performance improvement.
