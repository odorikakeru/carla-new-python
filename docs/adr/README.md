# Architecture Decision Records

ADRs record **why** we made a significant, lasting architectural commitment.
Keep them short, specific, and useful to someone reviewing the code months
later.

## When to write one

Write an ADR when a decision establishes a lasting API contract, ownership
boundary, concurrency guarantee, technology choice, or similarly significant
trade-off. An ADR is not a feature, implementation ticket, or minor API
refinement.

One ADR may cover multiple GitHub Issues, branches, and pull requests, and its
decision may be implemented incrementally. Use GitHub Issues for implementation
work, bugs, TODOs, experiments, enhancements, research, and technical debt. Use
the [project plan](../planning/project-plan.md) for long-term direction and
milestones, and the [living design specifications](../design/callback-runtime.md)
for current behavior and evolving design.

For a routine refinement that keeps the accepted architectural commitment,
update the relevant implementation and living design specification instead of
adding an ADR. Use a new ADR when a later decision materially changes or
supersedes an accepted commitment.

## File names and status

- Use `NNNN-short-kebab-case-title.md` under `docs/adr/`, with sequential, never-reused numbers.
- Start at **Proposed** when a decision still needs review. Change to **Accepted** when agreed, including **Accepted for prototype** when the commitment is intentionally limited.
- **Rejected** means not adopted; **Superseded by ADR-NNNN** means a newer accepted decision replaces it. Retain historical records.
- Proposed ADRs can be edited freely. After acceptance, preserve the decision and rationale; correct minor errors or update status/links, but use a new ADR for a material change.
- ADR-0001 predates this convention and retains its original structure.

## Template for ADR-0002 onward

Copy the following structure, replacing the bracketed text. Keep **Context, Decision, and Consequences**. Include **Alternatives** and **Verification** only when useful; omit empty sections. Metadata is intentionally minimal.

```markdown
# ADR-NNNN: [Specific decision title]

**Status:** Proposed
**Date:** YYYY-MM-DD

## Context

[Problem, constraints, and why a decision is needed.]

## Decision

[What we will do. State observable guarantees and boundaries precisely.]

## Alternatives

[Optional: realistic alternatives and why they were not selected.]

## Consequences

[Benefits, costs, limitations, and important risks.]

## Verification

[Optional: concise, observable tests or acceptance conditions.]
```

## Writing guidelines

- Prefer short paragraphs and bullets; avoid repeating a point across sections.
- Distinguish an **accepted rule** from an **open question**. An unresolved choice belongs in a Proposed ADR or a linked Issue, not disguised as a decision.
- Link to a relevant Issue, PR, earlier ADR, or project-plan section when useful; do not duplicate their full contents.
- Keep current, implemented behavior in a living design specification rather
  than turning the ADR into a continuously updated manual.
- Keep acceptance tests brief. Detailed test matrices belong in tests or an Issue.
- Avoid mandatory decision-driver tables, extensive pros/cons matrices, owner lists, and separate roadmap sections unless the decision genuinely needs them.
- Before marking Accepted, ensure the decision is specific enough to implement without guessing its key behavior.

## Existing records

- [ADR-0001: Controller Proposal Publication and Double-Buffered Synchronization](0001-controller-proposals.md) — Accepted for prototype; original format retained.
- [ADR-0002: Parallel Callback Execution](0002-parallel-callback-execution.md) — Accepted; public API revised by ADR-0003.
- [ADR-0003: Unified Parallel-First Callback Plan API](0003-unified-callback-plan-api.md) — Accepted; supersedes the public API portion of ADR-0002.
- [ADR-0004: Frame-Aware Callback Execution](0004-frame-aware-callback-execution.md) — Accepted for prototype; callback API requires caller-supplied frame metadata.
- [ADR-0005: Selecting Nanobind for Native Bindings](0005-native-binding-library.md) — Accepted; LibCarla integration and lifecycle details remain open.
- [ADR-0006: Frame Orchestration and Controller Execution Boundaries](0006-frame-orchestration-and-controller-execution-boundaries.md) — Accepted; completion receipts and explicit controller prerequisites coordinate the independent runtimes.
- [ADR-0007: Free-Threaded Python and GIL Compatibility Policy](0007-free-threaded-python-and-gil-compatibility-policy.md) — Proposed; implementation and configuration details remain in review.

## Influences

This lightweight convention draws on [Michael Nygard's ADR structure](https://github.com/architecture-decision-record/architecture-decision-record) and the [minimal MADR approach](https://github.com/adr/madr). It intentionally avoids the ceremony of their more elaborate variants.
