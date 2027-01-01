# Native frame ingress experiment

This CARLA-independent experiment exposes a C++20 synthetic producer through
nanobind. It publishes plain frame-ID/timestamp records into a bounded native
FIFO and never invokes application callback plans or controllers. The
`direct_callback_probe` is an isolated bridge measurement, not the production
ingress path.

## Build and run

Use CPython 3.15. The free-threaded configuration is the primary target; the
same source also builds for a GIL-enabled interpreter.

```powershell
py -3.15 -m venv .venv315
.\.venv315\Scripts\python -m pip install -e ".[dev]" cmake==4.1.2 nanobind==3.1.0
$python = (.\.venv315\Scripts\python -c "import sys; print(sys.executable)")
$nanobind = (.\.venv315\Scripts\python -m nanobind --cmake_dir)
.\.venv315\Scripts\cmake -S experiments\native-ingress -B experiments\native-ingress\build "-DPython_EXECUTABLE=$python" "-Dnanobind_DIR=$nanobind"
.\.venv315\Scripts\cmake --build experiments\native-ingress\build --config Release
$env:PYTHONPATH = (Resolve-Path experiments\native-ingress\build).Path
.\.venv315\Scripts\python -m pytest tests\test_native_ingress_extension.py
```

For the managed free-threaded environment used by the project:

```powershell
uv venv --python 3.15t .venv315t
uv pip install --python .\.venv315t\Scripts\python.exe -e ".[dev]" cmake==4.1.2 nanobind==3.1.0
```

Configure and build the extension again with `.venv315t`'s Python, CMake and
nanobind paths. Run `examples/native_ingress.py` with the build directory on
`PYTHONPATH` to exercise native production through `NativeFrameIngress`.

On Linux, the equivalent CMake configuration uses the 3.15 free-threaded
virtual environment's interpreter and nanobind CMake directory:

```sh
cmake -S experiments/native-ingress -B experiments/native-ingress/build-linux-ft \
  -DPython_EXECUTABLE="$VIRTUAL_ENV/bin/python" \
  -Dnanobind_DIR="$(python -m nanobind --cmake_dir)"
cmake --build experiments/native-ingress/build-linux-ft --parallel
PYTHONPATH=experiments/native-ingress/build-linux-ft:src \
  PYTHON_GIL=0 python -m pytest tests/test_native_ingress_extension.py
```

Run the same test command with `PYTHON_GIL=1` to exercise GIL-enabled
compatibility on a free-threaded build.

`SyntheticFrameSource` uses explicit `start()`, `take()`, and `stop()` calls.
`take()` drains an accepted record, or returns `None` after stop and queue
drain. Stop closes admission, wakes blocked producers, joins native producers,
and retains queued accepted records for transfer. A deterministic
`startup_failure_after` option exists only to exercise partial-startup cleanup.

## Queue versus callback bridge

The bounded queue is the selected experiment path. It keeps native threads
independent of Python application callbacks, makes shutdown wakeups and record
ownership explicit, and applies backpressure before a Python worker blocks in
orchestration. The cost is an added record-copy and worker-handoff stage.

The direct probe acquires Python thread state for every record on a native
thread and blocks its caller for producer completion. It therefore couples
native lifetime to Python callback reentrancy and GIL/thread-state transitions.
It remains useful as a compact GIL-enabled/free-threaded comparison, but it is
not used for frame ingress.
