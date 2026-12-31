# Native binding investigation: nanobind and pybind11

**Status:** Design investigation; no binding is accepted
**Date:** 2026-12-31
**Scope:** Standalone synthetic C++ extension experiments; no CARLA or scheduler integration

## Summary

Both nanobind 3.1.0 and pybind11 3.1.0 build and import on free-threaded
CPython 3.15.3 in the Linux environment tested. Each retained the disabled GIL
after import, transferred ownership of a C++ object to Python, invoked a
Python callback from C++, translated a native exception, and demonstrated four
overlapping native calls from Python worker threads.

The evidence supports **nanobind as the preferred binding for the next
free-threaded native prototype**, but not as an accepted project-wide decision.
Its CMake target has an explicit `FREE_THREADED` option and it documents
free-threading-specific supplemental locks. pybind11 is also a viable
candidate: its current documentation supports free-threaded CPython 3.14+ and
its module opt-in compiled and ran successfully here. No performance
comparison was made.

See [ADR-0005](../adr/0005-native-binding-library.md), which is Proposed, not
Accepted. The LibCarla ownership and callback contracts remain open.

## Upstream support checked

The upstream sources and package metadata were checked on 2026-12-31:

| Candidate | Upstream support and opt-in | Safety caveat |
| --- | --- | --- |
| nanobind 3.1.0 | Its free-threading guide says support has existed since 2.2.0. `nanobind_add_module(... FREE_THREADED ...)` requests a free-threaded extension; CMake ignores the option when the selected Python lacks support. | The flag does not make user C++ state safe. The guide calls out races and offers `ft_mutex`/`ft_lock_guard` for supplemental protection. Loading a non-free-thread-compatible extension can turn the GIL back on process-wide. |
| pybind11 3.1.0 | Its current guide states support for free-threaded CPython 3.14+. `PYBIND11_MODULE(..., py::mod_gil_not_used())` declares that a module does not require the GIL; compile against headers from a free-threaded build. | The tag is a promise that module code is thread-safe, not a repair mechanism. The experiment therefore uses atomic shared state and checks that import leaves the GIL disabled. |

The exact tested package versions are pinned in the experiment instructions.
Upstream references:

- [nanobind free-threading guide at the checked source revision](https://github.com/wjakob/nanobind/blob/af676a380af20cbc9ee59bbc93869bda7bf28ed8/docs/free_threaded.rst)
- [nanobind CMake build options at the checked source revision](https://github.com/wjakob/nanobind/blob/af676a380af20cbc9ee59bbc93869bda7bf28ed8/docs/api_cmake.rst)
- [nanobind 3.1.0 source tag](https://github.com/wjakob/nanobind/tree/v3.1.0) (the repository has no GitHub release object)
- [pybind11 free-threading guide at the checked source revision](https://github.com/pybind/pybind11/blob/54989d9a43699d9490bbf1d629292c0e75e378b4/docs/advanced/misc.rst)
- [pybind11 3.1.0 release notes](https://github.com/pybind/pybind11/releases/tag/v3.1.0), which include Python 3.15 CI coverage

## Experiment and evidence

The complete source and commands are in
[`experiments/native-bindings/`](../../experiments/native-bindings/). Both
candidate modules bind one shared synthetic C++ API. Verification runs each
module in a separate process because importing an incompatible extension can
re-enable the GIL for that process.

Recorded environment: Ubuntu 24.04, CPython 3.15.3 free-threaded
(`Py_GIL_DISABLED=1`, GIL initially disabled), GCC 13.3.0, CMake 4.1.2,
nanobind 3.1.0, and pybind11 3.1.0.

| Evidence level | nanobind | pybind11 |
| --- | --- | --- |
| Build against CPython 3.15 free-threaded headers | Passed; produced `nanobind_poc.cpython-315t-x86_64-linux-gnu.so` | Passed; produced `pybind11_poc.cpython-315t-x86_64-linux-gnu.so` |
| Import | Passed | Passed |
| Free-threaded runtime after import and verification | GIL remained disabled | GIL remained disabled |
| Ownership, callback, exception behavior | Python-owned object was destroyed once; Python callback ran; callback exception was preserved; `std::runtime_error` became `RuntimeError` | Same checks passed |
| Concurrent calls | Four Python workers overlapped in native code; maximum active count was 4 | Four Python workers overlapped in native code; maximum active count was 4 |

The overlap function is instrumented native code that releases the GIL on
GIL-enabled runtimes and sleeps while tracking active calls with atomics. This
is evidence of overlapping native calls under the free-threaded interpreter;
it is **not** a measurement of CPU-bound parallel speedup, Python bytecode
parallelism, or binding overhead. No performance claim is made.

Compile-time compatibility, import success, retained free-threading, and
overlapping calls are reported separately because success at one level does
not imply success at the next. No CARLA headers, LibCarla libraries, or
simulator were needed.

## Ownership and callback analysis

The experiment transfers a newly allocated `NativeObject` to Python using the
binding's explicit take-ownership return policy, then confirms its C++ destructor
runs once after the Python object is collected. This verifies that both
libraries can express this simple ownership transfer; it does not choose the
right policy for LibCarla's actors, snapshots, streams, or shared handles.

Both bindings convert a Python callable into a C++ `std::function` and preserve
an exception raised by that callback. Both also translate the test's
`std::runtime_error` to Python `RuntimeError`. In a real client, native event
threads should not invoke arbitrary user callbacks directly: callbacks need
managed dispatch and a defined shutdown/lifetime boundary, as the project plan
already requires.

Free-threaded module opt-in is not synchronization. LibCarla objects, static
state, wrapper lifetimes, callbacks, and concurrent destruction need their own
thread-safety and ownership contracts. nanobind's `ft_mutex` is a
Python-aware supplemental lock option; ordinary C++ synchronization remains
available and may be preferable for state shared with non-Python LibCarla
threads. pybind11's module tag declares the extension safe but provides no
automatic protection for application data.

## Build requirements and platform coverage

The reproducible experiment requires a free-threaded CPython 3.15 build and
matching development headers, CMake 3.15+, a C++17 compiler, nanobind 3.1.0,
and pybind11 3.1.0. The checked Linux build used Ubuntu 24.04, GCC 13.3.0,
CMake 4.1.2, and the CPython 3.15.3 free-threaded headers. Both builds used
nanobind's and pybind11's CMake package/configuration helpers.

For Linux, use a GCC or Clang toolchain that supports C++17 and the target
interpreter's headers; build and load the extension with the same interpreter
and architecture. On Windows, use a free-threaded CPython installation and
development headers matching the target architecture, CMake, and a C++17
Visual Studio 2022 toolchain. MSVC, Windows import/runtime behavior, standard
GIL-enabled CPython, wheels, and cross-compilation were **not tested**. These
are requirements for reproducing the experiment, not a claim that the
repository has a production Windows build.

## Recommendation and remaining questions

Use nanobind for the next isolated native prototype, subject to reviewing this
Proposed ADR. The reason is fit with the project's free-threaded-first goal:
the build explicitly requests free-threading and the library exposes
free-threading-aware supplemental locking. The experiment found no functional
blocker in pybind11, so this is a development preference, not a claim that
pybind11 is incompatible or slower.

The follow-up [LibCarla-inspired stand-in investigation](libcarla-standin.md)
exercises synthetic ownership, event handoff, and teardown without CARLA.

Before choosing a production binding or integrating LibCarla, establish:

- Which LibCarla objects are owned, borrowed, shared, or invalidated on
  shutdown, and how those rules map to each binding's holders and return
  policies.
- Whether native callbacks can originate on LibCarla threads, how Python
  references are retained/released, and how callback execution is handed to
  managed dispatch.
- Whether all relevant LibCarla state is safe for concurrent access on a
  free-threaded runtime, including destruction and module teardown.
- Windows and Linux builds against the actual LibCarla toolchains, plus a
  GIL-enabled CPython compatibility build if that remains an intended mode.
- Packaging and wheel/ABI policy. nanobind documents a provisional `abi3t`
  split-mode path for Python 3.15+, but this experiment used ordinary
  interpreter-specific extension modules and did not test stable-ABI wheels.
- Measurements on representative LibCarla calls, copies, callbacks, and
  snapshots before making performance decisions.
