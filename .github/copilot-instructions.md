# Project instructions

## Purpose and scope

- This is an experimental redesign of the CARLA simulator's Python client API, not a replacement for the simulator itself.
- Target CPython 3.15 and prioritize free-threaded operation, strong typing, asynchronous coordination, and efficient parallel execution.
- Follow the Need/Can principle: minimize what developers need to do without unnecessarily restricting what they can do.
- Favor readable, maintainable public APIs and hide implementation boilerplate.

## Architectural authority

- Read `docs/planning/project-plan.md` for project direction, scope, milestones, and unresolved decisions.
- Read `docs/design/` for living specifications of implemented behavior and evolving design.
- Read applicable records in `docs/adr/` before changing architecture. ADRs
  preserve why significant, lasting decisions were made and take precedence
  over illustrative examples or suggestions.
- Do not silently settle open architectural questions. Identify assumptions and propose alternatives before implementing consequential changes.
- Do not rewrite accepted decisions merely to simplify implementation. Use a
  new or superseding ADR for a materially changed architectural commitment,
  not a routine refinement.

## Development boundaries

- The initial Python scheduler and callback prototypes must run without CARLA, Unreal Engine, native bindings, a C++ compiler, or a GPU.
- Do not implement or mock CARLA's network protocol. Native integration will eventually use LibCarla C++ directly.
- Do not introduce CARLA runtime dependencies, binding frameworks, multiprocessing infrastructure, or other major dependencies unless explicitly requested.
- Implement only the functionality requested by the current task. Avoid speculative features and premature abstractions.
- Keep simulation-independent logic separate from future native adapters.

## Python conventions

- Follow `ruff.toml` as the authoritative formatting and linting configuration: 100-character lines, single quotes, PEP 257 docstrings, and Python 3.15 syntax.
- Use explicit type annotations for public functions, methods, and interfaces. Avoid `Any` unless justified.
- Prefer standard-library facilities and small, composable abstractions.
- Keep mutable state ownership, concurrency guarantees, resource lifetimes, and exception behavior explicit.
- Never assume the GIL provides synchronization. Code must be designed for free-threaded Python.
- Avoid unnecessary copying, unbounded queues, and hidden blocking operations.

## Tests and validation

- Use pytest. Tests should be focused, deterministic, and independent of CARLA unless explicitly marked as integration tests.
- Test observable behavior and edge cases rather than implementation details.
- Include concurrency, cancellation, and lifecycle tests when changing scheduling or shared state.
- Run `ruff check .`, `ruff format --check .`, and `python -m pytest` before completing changes.
- Report tests actually run, their results, and any environment limitations. Never claim unexecuted tests passed.

## Workflow

- Make small, reviewable changes with a clear purpose.
- Preserve existing public interfaces and unrelated behavior unless explicitly asked to change them.
- Update documentation and tests when behavior changes.
- Keep design sketches clearly distinguished from implemented functionality.
- Do not claim performance improvements without reproducible benchmarks.
- Never create PRs without explicit instruction to do so.
  - When asked, assume the user wants a draft PR only, never finalize it without explicit approval.
  - Do not merge PRs, this *must* be done by the user.

## Project tracking

- Use GitHub Issues for bugs, TODOs, enhancements, research, technical debt, and implementation work.
- Use issues and pull requests to carry implementation across branches and reviews; one architectural decision may span multiple of them.
- Use ADRs in `docs/adr/` for why significant, lasting architectural commitments were accepted.
- Use living design specifications in `docs/design/` for current implemented behavior and evolving design details.
- Keep `docs/planning/project-plan.md` focused on project direction and milestones.
- Do not introduce speculative TODO comments for unapproved features.
- Link PRs to relevant issues and ADRs when applicable.
- Do not silently modify accepted ADRs; propose a superseding ADR for architectural changes.
