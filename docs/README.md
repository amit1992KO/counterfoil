# Counterfoil documentation

Start with the [illustrated overview and installation](../README.md). The current
application is 0.8.0; project method 2.1.0 and wire schema labels are pinned separately.
Choose the guide that matches the work:

| Document | Purpose |
|---|---|
| [Counterfoil bounded-context glossary](../CONTEXT.md) | Project, Evergreen entity, runtime, messaging, agent and launch-projection language |
| [Evergreen entity runtime design](design/specs/2026-09-21-evergreen-entity-runtimes-design.md) | Approved parent-child runtime, messaging, authority, retrieval and migration contract |
| [Evergreen runtime operations](guide/runtime-operations.md) | Current CLI/TUI entry, paging, projections, messaging, recovery and provider boundary |
| [Architecture decisions](design/adr/) | Accepted repo-scoped decisions and their trade-offs |
| [TUI walkthrough](guide/tui.md) | Workspace-first entry, managed start preview, exact saved-session Resume, and current/historical Textual captures |
| [Adoption](guide/adoption.md) | Explicit owners, supported formats and project boundaries |
| [Session guide](guide/cli.md) | Workspace/project/loadout CLI, managed start and finish, recovery, providers, observer, review and method commands |
| [Provider capabilities](reference/provider-capabilities.md) | Counterfoil versus provider ownership, version-pinned baseline, and supplied-versus-loaded skill limits |
| [Runnable examples](../examples/README.md) | Temporary offline projects and reference-kernel exercises |
| [Implementation status](archive/implementation-status-0.3.1.md) | Historical 0.3.1 behavior; current checks are in Verification |
| [Model operating design](concepts/method.md) | WS00–WS05 responsibilities in the portable application |
| [Project entry design](concepts/project-entry.md) | Adoption, identity and state ownership |
| [Portable design constraints](concepts/design-constraints.md) | Reusable mechanisms and conditional checks |
| [Verification](reference/verification.md) | Reproducible checks and acceptance scope |
| [Interface](../counterfoil_session/INTERFACE.md) | Exact API, schema and path contracts |
| [Check fixture contract](../session_tests/fixtures/assessment/README.md) | Typed check families and assertion provenance |
| [Operational model](archive/operating-model-v1.md) | General contract and explicitly proposed host capabilities |
| [Agent protocol](../protocol/AGENT-PROTOCOL.md) | Explicitly adopted host/reasoner template |
| [Record contract](../protocol/RECORD-CONTRACT.md) | Separate reference-kernel record API |
| [Grounding](reference/grounding.md) | Reference claims-v1 capture and content-bound delivery |
| [Reference limits](concepts/limits.md) | Mechanical guarantees versus semantic judgment |
| [Conformance](reference/conformance.md) | Structural cases and optional real-task evaluation |

## Current terminal flow

Bare interactive `counterfoil` opens the TUI when Textual is installed. The [TUI walkthrough](guide/tui.md)
explains the read-only Workspace overview, exact managed-start preview and apply, saved-session
Resume, provider-free legacy fresh entry, scoped AI guidance, and evidence/review controls.
`counterfoil --plain` retains the line-oriented entry. The detailed [session guide](guide/cli.md)
is the command reference for workspace registry, project creation, loadout resolution,
managed start/finish/recovery, `bootstrap`, provider attachment, observation, and compatibility.
The authenticated inspector has separate Work and project-overview projections with backend
cursor and explicit coverage; neither page changes saved-session selection or launches a provider.
The synthetic [TUI capture tool](../examples/tui-screenshots/capture.py) and
[inspector capture tool](../examples/inspector-screenshots/capture.py) demonstrate local
rendering, not provider compliance, remote publication, or hosted operation.

## Historical 0.3.1 behavior

Owners, observation roots and extra context are explicitly declared with `counterfoil-owners-v1`.
Manifest profile labels are compatibility metadata and do not choose behavior. Mixed roots
retain supported work while reporting omitted unsupported inputs. Safe hidden records are
supported only through declared roots or links. Check families apply when supplied or
explicitly named applicable. Existing method pins and schema identifiers keep their own
versions; installing the application does not upgrade a method.

Historical implementation plans and private case artifacts are outside the active support
set, preserved separately and in Git history. The retained portability cleanup plan/spec
are scoped change records, not application operating instructions. Original files under
`sources/` remain immutable reference data.
