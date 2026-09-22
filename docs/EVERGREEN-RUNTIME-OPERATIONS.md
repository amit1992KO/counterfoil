# Evergreen runtime operations

This is the current operator contract for PRD-424. A project has one logical root runtime
and one logical runtime for each explicitly registered Evergreen entity, all backed by one
replica-local SQLite store. Runtimes are independent in identity, records, invocations,
projections, messages and checkpoints; they are lazy, so a dormant runtime consumes no
provider process. The one physical store is an implementation detail, not a shared knowledge
prompt or a limit on total project knowledge.

## Entry and focus

`astra` opens the project session picker. In a bonded project, `n` creates a fresh
project-bound Astra session with project cards and method already resolved. In the TUI,
`/runtime`, `/entity`, `/messages` and `/why` open read-only runtime views. Selecting another
Evergreen entity changes the governing runtime and creates a new invocation receipt while
retaining the visible thread; it does not copy the previous entity's private projection.

The runtime CLI is explicit and project-bound:

```text
astra entity resolve|children|register|reparent|tombstone|restore
astra runtime status|activate|release|drain
astra message page|status|enqueue|edit-request|import
astra projection build|retrieve|why|use-gate
astra invocation prepare|focus|status
astra terminal prepare|status
```

`records` remains the legacy v1 fallback interface. Registration, reparenting, activation,
message enqueue, projection build and invocation changes are mutations with retry keys and
revision/digest checks. Pages are bounded to 1..100 rows and use opaque, scoped cursors;
those limits apply to one operation, not to the amount of project knowledge retained.

## Context and messaging

Task 7 projections are immutable, exact-byte, runtime-attributed context artifacts. A
projection records selected and omitted inputs, revisions, freshness, reason codes and named
use gates. `/why` exposes that ledger without exposing prompt bytes or record bodies. A stale
projection blocks only the affected launch/use until a fresh projection or supplement is
prepared. Runtime messages are durable mailbox receipts. Same-replica traffic is enqueued,
not silently drained; `edit-request` asks the owning parent or child authority to act and does
not grant the sender edit rights. Cross-replica imports require an already reviewed handoff.

## Provider boundary and recovery

`terminal prepare` is terminal-first. Astra verifies a supported, locally authenticated
subscription CLI, writes a private projection handoff, and opens a terminal in the project
directory with only the six `ASTRA_*` identity/projection variables. The operator invokes
Codex or Claude manually. Astra never starts a provider from this route and never claims
provider session identity, history, streaming events, approvals, authentication, tools,
subagents, compaction, checkpoints, permissions, projection reading or model compliance.
Gemini and unknown provider versions are reported unsupported unless a separately verified
native adapter is added.

If the terminal effect is interrupted after reservation, the invocation is
`terminal-uncertain`. It cannot be retried blindly: reconcile the receipt explicitly, then
prepare a new terminal. Provider-native sessions, history and controls remain provider-owned.
Astra receipts prove only the local handoff and exact local evidence observed.

## Compatibility and limits

The v2 migration is explicit, preview-first and replica-bound. Legacy v1 records and their
historical candidate/promotion metadata remain readable and byte-preserved as historical data;
they are not v2 lifecycle fields and do not grant authority. New v2 records use classification,
provenance, applicability, uncertainty, corrections, observed use and outcome primitives. A
replica fork has a new identity and cannot silently share runtime authority.

The local reference assumes a trusted same-user host. It does not authenticate arbitrary
Python callers, isolate credentials, prove provider attention, or infer semantic truth from
green structural checks. See [provider ownership](PROVIDER-CAPABILITIES.md), the
[wire interface](../astra_session/INTERFACE.md), and [verification limits](REFERENCE-LIMITS.md).
