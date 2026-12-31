# Native binding experiments

These standalone experiments compare nanobind and pybind11 using the same
synthetic C++ API. They are not part of the installable `carla-new-python`
package and do not bind CARLA, implement its protocol, or change the scheduler.

Run the commands below from `experiments/native-bindings`.

## Requirements

- CPython 3.15 free-threaded build, including development headers. The recorded
  run used 3.15.3.
- CMake 3.15 or newer. The recorded run used 4.1.2.
- A C++17 compiler. The recorded Linux run used GCC 13.3.0.
- nanobind 3.1.0 and pybind11 3.1.0.

On Windows, install a CPython 3.15 free-threaded build for the same architecture
as the compiler, CMake, and Visual Studio 2022 with the C++ workload. On Linux,
install a free-threaded CPython build with headers, CMake, and a C++17-capable
GCC or Clang toolchain. These Windows requirements are documented, not tested
here.

Install the Python-side build dependencies into a disposable environment; this
does not add dependencies to the project:

```sh
python3.15t -m venv .venv
. .venv/bin/activate
python -m pip install cmake==4.1.2 nanobind==3.1.0 pybind11==3.1.0
```

On Windows, create and activate the environment with the free-threaded
`python3.15t.exe` in PowerShell, then install the same pinned packages.
Configure with the environment's interpreter and the CMake package locations
provided by each binding package:

```sh
cmake -S . -B build \
  -DPython_EXECUTABLE="$(python -c 'import sys; print(sys.executable)')" \
  -Dnanobind_DIR="$(python -m nanobind --cmake_dir)" \
  -Dpybind11_DIR="$(python -m pybind11 --cmakedir)"
cmake --build build --config Release
PYTHONPATH=build python verify.py nanobind_poc
PYTHONPATH=build python verify.py pybind11_poc
```

Equivalent PowerShell commands:

```powershell
$env:Python_EXECUTABLE = (python -c "import sys; print(sys.executable)")
$env:nanobind_DIR = (python -m nanobind --cmake_dir)
$env:pybind11_DIR = (python -m pybind11 --cmakedir)
cmake -S . -B build "-DPython_EXECUTABLE=$env:Python_EXECUTABLE" "-Dnanobind_DIR=$env:nanobind_DIR" "-Dpybind11_DIR=$env:pybind11_DIR"
cmake --build build --config Release
$env:PYTHONPATH = (Resolve-Path build).Path
python verify.py nanobind_poc
python verify.py pybind11_poc
```

Each verifier invocation must use a fresh process: importing an incompatible
extension can enable the GIL for the entire interpreter, affecting later
imports and tests.

## What the test covers

- Import success and whether import leaves the free-threaded runtime's GIL
  disabled.
- A newly allocated C++ object transferred to Python ownership and destroyed
  when the Python reference is collected.
- A Python callable invoked synchronously from C++.
- Preservation of a Python callback exception and translation of
  `std::runtime_error` to Python `RuntimeError`.
- Four Python worker threads entering native code at once. The native function
  releases the GIL in a GIL-enabled build and sleeps while tracking overlap
  with C++ atomics. This demonstrates overlapping native calls, not a CPU
  speedup or concurrent Python bytecode execution.

The synthetic API intentionally uses atomics for shared counters. That avoids
mistaking this smoke test for proof that arbitrary LibCarla types are safe under
free-threaded concurrent access.
