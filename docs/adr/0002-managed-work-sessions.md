---
status: accepted
---

# Add a bounded managed work session beside the saved session

The existing saved `session.json` remains the durable shell, launch, source, and
mutable-selection container. A managed work session is an additional identity for
one immutable work attempt, bound to one saved-session ID and one `work_ref`.
Legacy saved sessions remain readable and carry no invented integration or finish
history.

Managed work uses an isolated Git worktree and branch created from the exact
authorized integration target. Its checkout-local Counterfoil replica is fresh; private
state is not copied from another checkout. The lifecycle and its append-only
receipts live in Counterfoil's external private session state, outside both the
project's fallback work database and the runtime-v2 database.

The committed project manifest supplies the exact integration branch, explicit
local-only or remote-required publication mode, remote name when required, and
bounded required checks. Start and finish are digest-pinned preview/apply
operations. An agent, provider process, or shell cannot certify finish. Finish
requires a checked integration candidate proven on the local integration ref
and, for remote-required policy, on the configured remote ref. Cleanup is a
separate operation after finish.

## Considered options

- Extending the saved session to mean a completed work attempt was rejected
  because old sessions and mutable selection do not establish immutable work
  identity or publication evidence.
- Reusing the project or runtime database for lifecycle receipts was rejected
  because private checkout replicas and their owner records must not silently
  merge across worktrees.
- Running managed work in the integration checkout was rejected for version 1
  because concurrent attempts need distinct checkout and branch identities.

## Consequences

The policy is an optional, strictly validated manifest field so existing
adoptions remain readable. The current `require_work_session_policy()` helper
raises `policy-required` when the policy is absent; the future managed-start
service must enforce the same gate. Command-line arguments cannot weaken publication or retarget
the integration ref. A configured Git remote never implies publication mode.
Worktree provisioning, lifecycle receipts, start/finish services, and the scoped
inspector page are subsequent implementation tasks; this decision and the
current manifest validator do not claim those services exist yet.
