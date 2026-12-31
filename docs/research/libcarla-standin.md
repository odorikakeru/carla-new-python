# LibCarla-inspired nanobind lifecycle investigation

**Status:** Experiment; no production architecture decision
**Date:** 2026-12-31

This follows the [binding comparison](native-bindings.md) using nanobind only.
It does not bind or install CARLA, model its network protocol, or integrate with
the Python scheduler. The [standalone experiment](../../experiments/libcarla-standin/)
contains all source, reproduction instructions, and tests.

## Upstream evidence and assumptions

The project targets CARLA 0.10.0. The source inspected was tag `0.10.0`, commit
`ada75f920642e18cace0a9f85ecf9d4077ddb531`:

- [`Sensor.h`](https://github.com/carla-simulator/carla/blob/ada75f920642e18cace0a9f85ecf9d4077ddb531/LibCarla/source/carla/client/Sensor.h#L17-L32)
  defines `Listen`, `Stop`, and a C++ callback receiving shared sensor data.
- [`EpisodeProxy.h`](https://github.com/carla-simulator/carla/blob/ada75f920642e18cace0a9f85ecf9d4077ddb531/LibCarla/source/carla/client/detail/EpisodeProxy.h#L19-L26)
  defines strong and weak simulator references and documents failure after an
  episode ends; `Lock()` can throw.
- [`Simulator.cpp`](https://github.com/carla-simulator/carla/blob/ada75f920642e18cace0a9f85ecf9d4077ddb531/LibCarla/source/carla/client/detail/Simulator.cpp#L392-L407)
  registers a stream callback, deserializes shared sensor data, and captures a
  weak episode proxy. The reviewed excerpt does not itself establish callback
  thread identity or unsubscribe/draining guarantees.
- [`ServerSideSensor.cpp`](https://github.com/carla-simulator/carla/blob/ada75f920642e18cace0a9f85ecf9d4077ddb531/LibCarla/source/carla/client/ServerSideSensor.cpp#L19-L55)
  attempts to stop listening during destruction when the episode is valid;
  [`Destroy`](https://github.com/carla-simulator/carla/blob/ada75f920642e18cace0a9f85ecf9d4077ddb531/LibCarla/source/carla/client/ServerSideSensor.cpp#L95-L105)
  stops listening first.

The stand-in intentionally simplifies these shapes. Its episode owns one
actor, Python and the episode share the actor, and the actor holds a weak
episode reference. Its sensor has a native producer thread, shared measurement
objects, and explicit bounded buffering. The worker-thread origin, precise
ownership, queue policy, and stronger synchronized stop semantics are
**experiment assumptions**, not assertions about LibCarla. In particular,
the sensor is independent of the episode in this stand-in.

## What was exercised

The nanobind module uses `FREE_THREADED`, C++ mutexes for shared mutable state,
and shared-pointer conversion for actors and measurements. A native worker
marks preallocated slots holding shared measurements ready without touching
Python. A caller retrieves a measurement and delivers it to a Python callback;
no callback or Python reference is retained on the worker. This respects the
project plan's restriction on native event threads calling arbitrary Python
directly.

The standalone tests cover:

- Import with the GIL disabled; shared actor lifetime; invalidation after
  actor destruction, episode closure, or episode expiration.
- Four Python threads incrementing a shared actor and concurrent actor
  operations versus episode closure.
- Native-worker event handoff, caller-thread callback execution, Python
  callback exception propagation, and retained measurement lifetime.
- A bounded queue with explicit full/stopped errors, discard-on-stop, waiting
  and concurrent idempotent stop, producer/consumer/stop races, in-flight
  callback behavior, and repeated worker creation and teardown.

`stop` joins the native producer and discards items still in its queues. It
does **not** prevent a Python caller that already removed an item from invoking
its callback later. A real integration needs an independently designed
admission/draining protocol, reentrancy rules, cancellation, and interpreter
shutdown ordering before promising no callbacks after teardown. Explicit
`stop` avoids relying on the blocking C++ destructor.

A separate [callback shutdown investigation](callback-shutdown.md) explores
an admission and drain boundary around this stand-in; it is not integrated
with production scheduling.

## Recorded results and limits

On Ubuntu 24.04 with GCC 13.3.0, CMake 4.1.2, nanobind 3.1.0 and CPython
3.15.3 free-threaded, the module compiled and imported; the GIL remained
disabled, and all 11 standalone lifecycle tests passed, including 10
additional repeated runs. These tests run independently of the production
project suite. The default project suite passed all 50 tests, and Ruff lint
and formatting checks passed for the repository and experiment Python files.

The tests demonstrate observable behavior of this synchronized synthetic
implementation, not a proof of thread safety, fairness, CPU-bound
parallelism, LibCarla ABI compatibility, or real CARLA ownership and callback
semantics. Windows/MSVC, standard GIL-enabled Python, real LibCarla, sanitizer
instrumentation, wheel packaging, and performance were not tested. No
pybind11 comparison was needed for the observed nanobind results.

## Remaining work

Before production integration, investigate actual LibCarla callback threading,
unsubscribe and in-flight callback behavior, object invalidation, shared
ownership and native library lifetimes against the target release. Design
bounded admission, shutdown/draining, reentrancy, and exception handling for
the real managed-dispatch boundary, then validate Linux and Windows builds
with real LibCarla and free-threaded CPython. Nanobind is selected for native
bindings in the accepted [ADR-0005](../adr/0005-native-binding-library.md);
the lifecycle questions remain open.
