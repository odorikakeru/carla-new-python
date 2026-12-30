# Experimental project plan

This project is at the scaffolding stage. No CARLA client behavior is implemented.

## Accepted direction

- Target CPython 3.15 and newer, preferring free-threaded execution.
- Design a strongly typed, maintainable, readable asynchronous API. Minimize
  what developers need to do without unnecessarily limiting what they can do.
- Bind directly to LibCarla C++ eventually, rather than wrapping CARLA's existing
  Python API.
- Prototype scheduling in Python before considering native optimization.
- Keep initial development and tests independent of a CARLA server; hardware for
  running CARLA is not currently available.
- The planned controller/proposer ownership and publication model is recorded
  in [ADR 0001](../adr/0001-controller-proposals.md).

## Future work and open decisions

- Explore the Python scheduling and callback behavior, including free-threaded
  execution, before choosing whether any part needs native optimization.
- Evaluate nanobind and pybind11; neither binding technology has been selected.
- Design and implement the typed API, direct native bindings, and simulator
  integration after their interfaces and dependencies are agreed.
- Implement and validate the controller proposal design. Native buffer
  implementation details and exact public API names remain open.
- Test against a real CARLA instance when suitable hardware is available.

There are no simulator connections, bindings, scheduling, controllers, or proposal
buffers in the current package. This plan does not authorize inventing additional
architecture or treating proposed work as implemented.
