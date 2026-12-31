# LibCarla-inspired nanobind stand-in

This is a standalone synthetic C++ experiment, not LibCarla, a CARLA client,
or a network-protocol mock. It is not imported by the production package or
the default project test suite. Its assumptions and evidence are described in
the [investigation](../../docs/research/libcarla-standin.md).

## Requirements

Use CPython 3.15 free-threaded with matching headers, a C++17 compiler,
CMake 3.15+, nanobind 3.1.0, and pytest 9.2.0. The recorded Linux run used
CPython 3.15.3t, GCC 13.3.0 and CMake 4.1.2. A CPython built without pip can
use a tool such as `uv` to install packages into its virtual environment.

On Linux, use GCC or Clang and Python development headers matching the selected
interpreter. On Windows, use an architecture-matched free-threaded CPython
installation, its development headers, CMake, and Visual Studio 2022 with the
C++ workload. The PowerShell instructions below are untested on Windows.

Run from this directory. Install the build and test dependencies into a
disposable environment, not into the project:

```sh
python3.15t -m venv .venv
. .venv/bin/activate
python -m pip install cmake==4.1.2 nanobind==3.1.0 pytest==9.2.0
cmake -S . -B build \
  -DPython_EXECUTABLE="$(python -c 'import sys; print(sys.executable)')" \
  -Dnanobind_DIR="$(python -m nanobind --cmake_dir)"
cmake --build build --config Release
PYTHONPATH=build python -m pytest -v verify_standin.py
PYTHONPATH=build python -m pytest -v verify_shutdown.py
```

In PowerShell, create and activate a virtual environment using the installed
free-threaded CPython executable and install the same pinned packages, then:

```powershell
$python = (python -c "import sys; print(sys.executable)")
$nanobind = (python -m nanobind --cmake_dir)
cmake -S . -B build "-DPython_EXECUTABLE=$python" "-Dnanobind_DIR=$nanobind"
cmake --build build --config Release
$env:PYTHONPATH = (Resolve-Path build).Path
python -m pytest -v verify_standin.py
python -m pytest -v verify_shutdown.py
```

The verifier requires a free-threaded build and checks that the GIL is
disabled both before and after extension import. Run it in a fresh process;
another extension may enable the GIL during import.

## Deliberate experiment semantics

- An episode owns an actor through `std::shared_ptr`. Python receives a shared
  handle; the actor refers weakly to the episode state. Destroying the actor or
  closing/losing the episode invalidates operations.
- A sensor starts a native worker. `emit` submits synthetic sequence numbers;
  pending and ready items together have a fixed capacity. A full or stopped
  sensor raises `RuntimeError` rather than silently dropping a submission.
- The worker marks preallocated slots containing shared immutable measurements
  ready and **never touches Python**. `dispatch_one` takes an item and invokes
  the supplied callback on its calling Python thread; callback exceptions
  propagate to that caller.
- `stop` is idempotent and thread-safe: it prevents new submissions, discards
  pending and ready items, wakes waiters, and joins the native worker. Explicit
  `stop` and waits release the Python thread state around blocking native work.
  A measurement already removed by a caller can still be delivered after
  `stop`; coordinating in-flight callback draining is not implemented.
- `Sensor` destruction also joins the worker, so callers should explicitly stop
  it rather than rely on finalization timing. `stop` is not a production
  callback-draining or interpreter-shutdown design.

The tests exercise the stand-in's contracts, not actual LibCarla behavior.
They do not prove absence of all races or demonstrate CPU parallel speedup.

## Callback shutdown experiment

`shutdown.py` adds a separate caller-driven `DrainingDispatch` experiment. It
closes admission before stopping the sensor, then waits for admitted callbacks.
Calls to `stop()` from a callback are rejected to avoid waiting for that same
callback. It does not own threads or forcibly cancel callbacks.

Use the dispatcher exclusively for event delivery and stop the native sensor
through the dispatcher; direct use of `Sensor.take()` or `Sensor.stop()` bypasses
its accounting. See the [shutdown investigation](../../docs/research/callback-shutdown.md)
for tested behavior, limitations, and alternatives.
