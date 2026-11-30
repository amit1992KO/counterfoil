---
status: accepted
---

# Give every Evergreen entity an independent lazy runtime

The project harness is the root runtime, and every Evergreen entity has one
independently addressable, durable runtime per project replica, with its own identity,
state, mailbox, context construction, and recovery boundary. Runtimes share the Counterfoil
kernel and may share physical infrastructure, but dormant entities require no active
process or provider session. Committed project and entity identities may span clones;
a private replica identity prevents divergent runtime histories from silently merging.
This preserves entity-level continuity and isolation without creating copied `.counterfoil`
projects, databases, methods, or always-running workers.

## Considered options

- One project-wide runtime was rejected because entity state, recovery, messages, and
  context would remain coupled and could not evolve independently.
- One permanently running process and database per entity was rejected because
  inactive entities would create entity-proportional operational overhead.

## Consequences

Parent edits are attributed commands applied by the child runtime, while child or
user edits outside their authority remain requests handled by the target runtime.
Structural parentage is acyclic, but ordinary entity relationships may be reciprocal.
Provider workers and spontaneous subagents remain invocations rather than runtimes.
Provider-native session, streaming, approval, authentication, tool, subagent,
compaction, and checkpoint capabilities remain provider-owned. Counterfoil adapts those
surfaces and adds runtime identity, scoped projection, messaging, attribution, and
receipts instead of building parallel provider machinery.
