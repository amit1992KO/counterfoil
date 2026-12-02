# Implementation status at 0.3.1

> Archived. This records the 0.3.1 release. Current checks are in
> [verification](../reference/verification.md).

Application and package release: **0.3.1**. New projects pin method **2.1.0**;
existing project methods remain pinned until explicit application or upgrade. The stable
`counterfoil-owners-v1`, assessment and handoff schemas are format identifiers, not release numbers.

## Implemented local application

- Project discovery and idempotent adoption, explicit bounded owners/observation/context,
  preserved external ownership and project-local fallback records.
- Native Claude, Codex and Gemini instruction injection, explicit custom argv adapters,
  exact launch snapshots and work/session identities. Provider installation and authentication
  are separate prerequisites.
- Bounded Claude/Codex visible-log observation and declared record/ledger/roster projection.
  Unsupported coverage is visible; mixed roots retain their supported work.
- Shared CLI/inspector structural checks, append-only assessment and explicit review receipts,
  stale-source detection, dependency closure and exact budgeted JSON handoffs.
- Project-owned method drafts, explicit apply and conflict-aware upgrade. Existing workers
  retain their launch snapshot; edits affect later launches.
- Authenticated loopback inspector with separate viewing and next-launch assignment.

The [interface](../../counterfoil_session/INTERFACE.md) is the exact implementation contract;
[verification](../reference/verification.md) identifies the evidence supporting these statements.
Ordinary local use does not depend on completing any experimental host milestone.

## What is not established

The application supplies instructions; it does not enforce every native tool call or
prove model compliance. A structural assessment does not certify truth, adequate inquiry,
causal identification or artifact usefulness. A review is an explicit local assertion
with a named rationale, not authenticated reviewer identity or external action authority.

No live connector, fresh remote verification, autonomous scheduler, hidden-reasoning capture,
cross-project knowledge pool or process sandbox is implemented. Gemini/custom native logs
are unsupported. Current connector/source health must be checked in the actual authorized
host; read-only compatibility can preserve files while still reporting missing sources.

The separate [reference kernel](../concepts/limits.md) demonstrates record gates, file
capture and local simulated actions. It is not an enforcement layer around native providers.
The [model design](../concepts/method.md) maps the six responsibilities to recorded
behavior and identifies the semantic acceptance still needed for actual work.
