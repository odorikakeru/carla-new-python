# Project conventions

- This is an experimental, scaffolding-only project targeting CPython 3.15 or
  newer; prefer free-threaded execution and readable, strongly typed Python.
- Minimize what developers need to do without unnecessarily limiting what they
  can do. Keep changes focused and dependencies minimal.
- Initial tests must run without CARLA, Unreal Engine, a C++ compiler, or a GPU.
  Do not add a CARLA runtime dependency or implement or mock its protocol.
- Do not implement simulator connections, native bindings, scheduling,
  controllers, or proposal buffers as part of the initial scaffold.
- Treat the project plan and ADRs as design records, not implemented behavior.
  Do not invent unapproved architecture or settle open decisions implicitly.
- Run `ruff check .` and `python -m pytest` after installing `.[dev]`.
