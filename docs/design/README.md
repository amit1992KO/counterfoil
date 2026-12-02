# Design record

How Counterfoil decisions are recorded. An **ADR** captures a decision that is hard to
reverse: the choice, the options rejected, and the consequences. A dated **spec** designs
one change before it is built, and stays as the record of what was intended. A **research
note** investigates a question and is not a decision.

Spec status is `approved` (agreed, not yet built), `implemented` (built and merged) or
`superseded` (replaced by a later spec or ADR). "Shipped in" is the package version in
`pyproject.toml` at the commit that merged the implementation; no release had been
tagged when these were recorded, and `—` means the version could not be established from history.

## ADRs

| # | Title | Status | Date |
|---|---|---|---|
| 0001 | [Give every Evergreen entity an independent lazy runtime](adr/0001-independent-runtime-per-evergreen-entity.md) | accepted | 2026-09-21 |
| 0002 | [Add a bounded managed work session beside the saved session](adr/0002-managed-work-sessions.md) | accepted | 2026-09-24 |
| 0003 | [The launch environment binds; mismatches refuse, never fall back](adr/0003-launch-environment-binds-never-falls-back.md) | accepted | 2026-11-09 |

## Specs

| Date | Title | Status | Shipped in |
|---|---|---|---|
| 2026-09-07 | [Counterfoil 0.3.1 portability surgery](specs/2026-09-07-portability-surgery.md) | implemented | 0.3.1 |
| 2026-09-21 | [Counterfoil context budget and headless project setup](specs/2026-09-21-context-budget-setup.md) | implemented | 0.7.0 |
| 2026-09-21 | [Evergreen entity runtimes](specs/2026-09-21-evergreen-entity-runtimes-design.md) | implemented | 0.7.0 |
| 2026-09-23 | [Counterfoil managed work-session lifecycle](specs/2026-09-23-work-session-lifecycle.md) | implemented | 0.8.0 |
| 2026-09-23 | [Counterfoil workspace, internal projects, and loadouts](specs/2026-09-23-workspace-projects-and-loadouts.md) | implemented | 0.8.0 |
| 2026-09-23 | [Work-scoped inspector projection integrity](specs/2026-09-23-workstream-projection-integrity.md) | implemented | 0.8.0 |
| 2026-09-29 | [Session finder and repository fingerprint](specs/2026-09-29-session-finder-design.md) | implemented | 0.8.0 |
| 2026-09-29 | [Skill installer](specs/2026-09-29-skill-installer-design.md) | implemented | 0.8.0 |
| 2026-09-29 | [Resumable doctor](specs/2026-09-29-resumable-doctor-design.md) | implemented | 0.8.0 |

## Research

| Date | Title | Question |
|---|---|---|
| 2026-11-09 | [Harness² and Counterfoil: fit and performance uplift](research/2026-11-09-harness2-fit.md) | How does Google Research's harness2 fit Counterfoil, and how could it lift performance? |
