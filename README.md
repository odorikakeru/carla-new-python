# carla-new-python

An experimental, open-source project exploring a redesigned asynchronous Python
client for the CARLA simulator. The aim is a strongly typed, maintainable and
readable API that minimizes what developers **need** to do without unnecessarily
limiting what they **can** do.

The project targets CPython 3.15 or newer, preferably free-threaded, and intends
to bind directly to LibCarla C++ rather than wrap CARLA's existing Python API.
The binding technology (nanobind or pybind11) remains undecided. Scheduling
behavior is to be prototyped in Python before considering native optimization.

## Status and scope

This repository is scaffolding and design documentation only: no CARLA client,
simulator connection, native bindings, scheduler, controllers, or proposal
buffers are implemented. It is not a drop-in replacement for CARLA's Python API,
and no performance improvements are claimed. CARLA hardware is not currently
available; development and tests must not require a CARLA server.

## Development

Use CPython 3.15 or newer (a free-threaded build is preferred):

```sh
python -m pip install -e ".[dev]"
ruff check .
python -m pytest
```

These checks need no CARLA server, Unreal Engine, C++ compiler, or GPU. CI runs
them on standard CPython 3.15.

## Roadmap

1. Refine the typed API and prototype scheduling in Python without CARLA.
2. Experiment with direct LibCarla bindings and their free-threaded behavior.
3. Integrate and validate against CARLA when suitable hardware is available.

These are future goals, not implemented features. See the
[project plan](docs/planning/project-plan.md) and
[controller proposal decision](docs/adr/0001-controller-proposals.md).
