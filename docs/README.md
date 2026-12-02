# Counterfoil documentation

New here? Read the [README](../README.md) first: what Counterfoil is, how it works, and a
quickstart. These pages go deeper. They are grouped by what you want to do.

## Guide: using Counterfoil

| Page | Read it when you want to |
|---|---|
| [Terminal UI](guide/tui.md) | Learn the Workspace, managed start preview, saved-session Resume and the work view |
| [CLI and sessions](guide/cli.md) | Look up a command: workspace, projects, loadouts, managed start and finish, recovery, providers, doctor, review |
| [Adoption](guide/adoption.md) | Bring an existing project under Counterfoil and declare who owns its records |
| [Runtime operations](guide/runtime-operations.md) | Work with Evergreen entity runtimes: entry, paging, projections, messaging and recovery |
| [Examples](../examples/README.md) | Run offline examples on temporary synthetic projects |

## Concepts: how it thinks

| Page | What it explains |
|---|---|
| [Glossary](../CONTEXT.md) | Project, Evergreen entity, runtime, invocation, projection and the other terms used everywhere |
| [What Counterfoil proves, and what it does not](concepts/limits.md) | The single statement of what receipts and checks establish |
| [Method](concepts/method.md) | The six WS00–WS05 lenses and how the application serves them |
| [Project entry](concepts/project-entry.md) | Adoption, project identity and who owns which state |
| [Design constraints](concepts/design-constraints.md) | The reusable mechanisms Counterfoil keeps, with their inputs and limits |

## Reference: exact contracts

| Page | What it pins down |
|---|---|
| [Module map](reference/modules.md) | Every module, what it owns and the tests that cover it |
| [Interface](../counterfoil_session/INTERFACE.md) | API, schema and path contracts |
| [Provider capabilities](reference/provider-capabilities.md) | What Counterfoil builds versus what it delegates to each provider CLI |
| [Verification](reference/verification.md) | How to verify a build, what CI covers, and the dated evidence log |
| [Check fixtures](../session_tests/fixtures/assessment/README.md) | Typed check families and assertion provenance |
| [Grounding](reference/grounding.md) | The opt-in claims-v1 evidence contract in the reference kernel |
| [Conformance](reference/conformance.md) | Structural reference-kernel cases and optional real-task evaluation |
| [Agent protocol](../protocol/AGENT-PROTOCOL.md) | The portable host and agent operating template |
| [Record contract](../protocol/RECORD-CONTRACT.md) | The reference kernel's record exchange API |

## Design record and archive

- [Design record](design/README.md): architecture decisions, dated specs with the release
  that shipped each one, and research notes.
- [Archive](archive/README.md): superseded documents, each labelled with its version or date.
- [`sources/`](../sources/): the original WS00–WS05 architecture, preserved byte for byte.
- [`agents/`](agents/): how coding agents use this repo's issue tracker, triage labels and domain docs.

## Versions

The application is 0.8.0. New projects pin method 2.1.0, and existing projects keep their
pinned method until an explicit upgrade; installing the application never upgrades a method.
Schema identifiers such as `counterfoil-owners-v1` are format names, not release numbers.
