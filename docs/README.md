# Documentation for Astra 0.3.1

Start with [installation and overview](../README.md), then choose the relevant guide:

| Document | Purpose |
|---|---|
| [Adoption](ADOPTION.md) | Explicit owners, supported formats and project boundaries |
| [Session guide](ASTRA-SESSION.md) | Terminal, providers, observer, checks, review, handoff and method commands |
| [Runnable examples](../examples/README.md) | Temporary offline projects and reference-kernel exercises |
| [Implementation status](MODEL-IMPLEMENTATION-STATUS.md) | Installed behavior and honest limits |
| [Model operating design](MODEL-OPERATING-DESIGN.md) | WS00–WS05 responsibilities in the portable application |
| [Project entry design](ASTRA-PROJECT-ENTRY-DESIGN.md) | Adoption, identity and state ownership |
| [Portable design constraints](PROJECT-LEARNINGS.md) | Reusable mechanisms and conditional checks |
| [Verification](VERIFICATION.md) | Reproducible checks and acceptance scope |
| [Interface](../astra_session/INTERFACE.md) | Exact API, schema and path contracts |
| [Check fixture contract](../session_tests/fixtures/assessment/README.md) | Typed check families and assertion provenance |
| [Operational model](OPERATING-MODEL.md) | General contract and explicitly proposed host capabilities |
| [Agent protocol](../protocol/AGENT-PROTOCOL.md) | Explicitly adopted host/reasoner template |
| [Record contract](../protocol/RECORD-CONTRACT.md) | Separate reference-kernel record API |
| [Grounding](GROUNDING-INCREMENT.md) | Reference claims-v1 capture and content-bound delivery |
| [Reference limits](REFERENCE-LIMITS.md) | Mechanical guarantees versus semantic judgment |
| [Conformance](CONFORMANCE.md) | Structural cases and optional real-task evaluation |

## Release 0.3.1

Owners, observation roots and extra context are explicitly declared with `astra-owners-v1`.
Manifest profile labels are compatibility metadata and do not choose behavior. Mixed roots
retain supported work while reporting omitted unsupported inputs. Safe hidden records are
supported only through declared roots or links. Check families apply when supplied or
explicitly named applicable. Existing method pins and schema identifiers keep their own
versions; installing the application does not upgrade a method.

Historical implementation plans and private case artifacts are outside the active support
set, preserved separately and in Git history. The retained portability cleanup plan/spec
are scoped change records, not application operating instructions. Original files under
`sources/` remain immutable reference data.
