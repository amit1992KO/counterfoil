# Evergreen runtime operations

This page is for operators and integrators who run Evergreen runtimes. It covers entry and focus,
the runtime CLI, context projections, messaging, the provider boundary and recovery, and the limits
of the local reference. A project has one logical root runtime and one logical runtime for each
explicitly registered Evergreen entity, all backed by one replica-local SQLite store.

Runtimes are independent in identity, records, invocations, projections, messages and checkpoints.
They are lazy, so a dormant runtime consumes no provider process. The one physical store is an
implementation detail. It is not a shared knowledge prompt, and it does not limit total project
knowledge.

## Entry and focus

`counterfoil` opens the project session picker. In a bonded project, `n` creates a fresh
project-bound Counterfoil session with project cards and method already resolved.

The additive runtime TUI needs an explicit `counterfoil tui --project PATH --invocation ID`, run
against an already migrated main project with an exact saved invocation. It does not guess the
latest invocation, adopt or migrate a project, or bootstrap authority on a read. In that TUI,
`/runtime`, `/entity`, `/messages` and `/why` open read-only runtime views. Selecting another
Evergreen entity changes the governing runtime and creates a new invocation receipt while keeping
the visible thread. It does not copy the previous entity's private projection.

The runtime CLI is explicit and project-bound:

```text
counterfoil entity resolve|children|register|reparent|tombstone|restore
counterfoil runtime status|activate|release|drain
counterfoil message page|status|enqueue|edit-request|import
counterfoil projection build|retrieve|why|use-gate
counterfoil invocation prepare|focus|status
counterfoil terminal prepare|open|status
```

`records` remains the legacy v1 fallback interface. Registration, reparenting, activation, message
enqueue, projection build and invocation changes are mutations with retry keys and revision/digest
checks. Pages are bounded to 1..100 rows and use opaque, scoped cursors. Those limits apply to one
operation, not to the amount of project knowledge retained.

## Context and messaging

Projections are immutable, exact-byte, runtime-attributed context artifacts. A projection records
selected and omitted inputs, revisions, freshness, reason codes and named use gates. `/why` exposes
that ledger without exposing prompt bytes or record bodies. A stale projection blocks only the
affected launch or use until a fresh projection or supplement is prepared.

Runtime messages are durable mailbox receipts. Same-replica traffic is enqueued, not silently
drained. `edit-request` asks the owning parent or child authority to act and does not grant the
sender edit rights. Cross-replica imports require an already reviewed handoff.

## Provider boundary and recovery

`terminal prepare --file REQUEST.json --project PATH` preserves its v1 request. It verifies exact
saved authority and projection bytes, and returns `counterfoil-terminal-handoff-preview-v1` with:

- `status: manual-preview`
- invocation `prepared`
- `terminal_opened: false`
- `provider_started: false`
- `delivery: unknown`
- `reason_code: capability-selection-required`

It supplies no provider command choices and does not open a terminal.

`terminal open --file REQUEST.json --project PATH` is the separate explicit action. The strict
`counterfoil-terminal-open-request-v1` supplies project/replica, invocation, expected revision,
retry key and an explicit provider and version. Existing locally verified, version-pinned native
capabilities and `RuntimeTerminalService` own the handoff. The caller cannot supply an executable,
argv, environment, scopes or owner grants.

A launcher-accepted receipt means only that the terminal launcher accepted the request. The operator
invokes the provider manually: this route never spawns it, and does not prove terminal visibility,
authentication, projection reading or model compliance. Unsupported providers and versions refuse
without native terminal delivery. The prepared capability manifests currently include Codex
`0.155.1` and Claude `2.1.257`. They do not infer support for an installed newer version such as
Claude `2.1.291`. Local validation used mock capability and version observations and a mock
launcher; no real native terminal handoff was performed.

If the terminal effect is interrupted after reservation, the invocation is `terminal-uncertain`. You
cannot retry it blindly: reconcile the receipt explicitly, then prepare a new terminal.
Provider-native sessions, history and controls stay provider-owned. Counterfoil receipts prove only
the local handoff and the exact local evidence observed.

## Compatibility and limits

The v2 migration is explicit, preview-first and replica-bound. Legacy v1 records and their
historical candidate/promotion metadata stay readable and byte-preserved as historical data. They
are not v2 lifecycle fields and do not grant authority. New v2 records use classification,
provenance, applicability, uncertainty, corrections, observed use and outcome primitives. A replica
fork has a new identity and cannot silently share runtime authority.

The local reference assumes a trusted same-user host. It does not authenticate arbitrary Python
callers or isolate credentials. See [limits](../concepts/limits.md) for what it does not prove,
[provider ownership](../reference/provider-capabilities.md), and the
[wire interface](../../counterfoil_session/INTERFACE.md).

## Saved authority and bounded read work

Normal CLI and inspector mutation factories compose the existing services. Message sources and
named-use gates recover exact saved invocation and principal authority. Projection bootstrap is
limited to the registered project root with existing fixed non-agent scopes, and requests cannot
supply grants. Focus preserves scopes and owner refs and does not add target edit rights. A
successful transport response is separate from owner application or delivery.

The scheduler rechecks its trusted clock in write transactions before completion. Expired handlers
cannot publish staged local or provider effects. Matching provider outcomes and terminal mailbox
completion share one transaction. Recovery of historical separately staged outcomes uses their exact
saved identity and result, without replaying the handler.

Projection pages fetch `page_size + 1` indexed metadata rows and never select prompt text. At page
size one, 1,000 synthetic records materialize two rows rather than 1,001. SQL count work still
visits matching index entries, and old denormalized receipt JSON is parsed and trimmed inside SQLite
and can scale with its byte size. The bound applies to Python rows and materialization, not to every
SQL operation or SQLite native allocation. No read silently migrates old data.
