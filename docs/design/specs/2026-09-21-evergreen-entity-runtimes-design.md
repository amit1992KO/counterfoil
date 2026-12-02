# Evergreen entity runtimes

Status: implemented · 2026-09-21 · Shipped in 0.7.0

## Outcome

Counterfoil becomes a seamless project sidecar in which the project and every Evergreen
entity have the same harness contract through separate durable runtimes. An agent can
open a project, work with one or many entities, retrieve additional knowledge on
demand, communicate between entity runtimes, and resume later without manually
managing sessions, context packs, promotion states, or harness internals.

The project and its entities remain structurally bounded by Counterfoil. Storage, queries,
runtime projections, prompt injection, and provider-native context have separate
limits. A launch limit never becomes a limit on the project's total entity or
knowledge structure.

## Design principles

1. **Same contract, separate runtimes.** The project root and each Evergreen entity
   use the same structural harness contract through independently addressable runtime
   instances.
2. **Shared kernel, independent lifecycle.** Runtimes may share code and physical
   infrastructure but never runtime identity, active state, mailbox, launch
   projection, or recovery boundary.
3. **Durable does not mean always running.** A dormant runtime retains its identity
   and state while consuming no provider session or dedicated process.
4. **Entity knowledge is larger than one prompt.** Agents receive a bounded launch
   projection and retrieve more permitted records through the runtime when needed.
5. **Primitives, not promotion.** Knowledge and experience evolve through classified,
   revisioned primitives, provenance, corrections, relationships, and observed use.
   There is no generic candidate-to-promoted lifecycle.
6. **Requests are not authority.** Any child or user may request an edit from any
   runtime. Only the target runtime applies a mutation through its governing owner and
   revision rules.
7. **Normal work stays normal.** Context accounting, source pins, messages, and
   recovery receipts remain inspectable without becoming mandatory UI steps.

## Bounded contexts and identities

The root project has a stable project identity and one project runtime per replica.
Each Evergreen entity has:

- a stable entity identity independent of path, name, document, or revision;
- one stable runtime identity and one addressed runtime instance per project replica;
- exactly one structural parent, which is either the project or another Evergreen
  entity;
- zero or more typed non-structural relationships;
- current heads and immutable history for its governed primitives;
- one durable mailbox;
- explicit owner references;
- optional active work and resumable checkpoints.

Project, entity, runtime, record, revision, agent, invocation, provider session, and
work identities are not interchangeable. A move or rename changes location metadata,
not entity identity. A revision changes a representation, not the entity. A provider
or session change does not create another persistent agent.

Runtime execution addresses are `(project_id, replica_id, runtime_id)`. Committed
project and entity identities may be shared by clones, while `replica_id` is generated
and stored in private checkout-local state. A normal directory move retains that
private identity. A clone or worktree without private state receives a new replica
identity. Copied private state observed under a different directory identity is
refused until an explicit fork or rebind assigns a new replica. Messages, commands,
workers, retry keys, and private checkpoints route within one replica unless an
explicit cross-replica export or reconciliation operation is requested.

Structural parentage is finite and acyclic. Other relationships may be reciprocal.
Connectivity, successful message delivery, active retrieval, or a live provider are
not preconditions for a valid entity runtime.

## What becomes an Evergreen entity

An Evergreen entity is explicitly identified because it needs continuity beyond one
task or invocation. Creating a document, revision, task, session, provider worker, or
spontaneous subagent does not create an Evergreen entity.

Entity creation is normally a consequence of a successful write through an existing
authoritative owner. Counterfoil creates the runtime identity and continuity handle without
requiring a separate setup wizard. A persistent agent receives a runtime only when it
is explicitly modeled as an Evergreen entity; temporary workers remain invocations.

Before asking an authoritative owner to create an entity, Counterfoil durably records a
registration intent with deterministic entity/runtime identities, the exact owner
reference, and a stable retry key. The journal advances through `prepared`,
`owner-uncertain`, `owner-confirmed`, and `runtime-registered`; owners that share an
atomic store with the registry may publish the owner record and confirmed intent in
one transaction. After a restart, reconciliation queries the exact owner and entity
identity before retrying, creates the same runtime identity exactly once, or reports
an ownership conflict. A crash before owner commit, after owner commit, or after
runtime registration therefore leaves a recoverable intent rather than an orphan.
Until reconciliation finishes, runtime work and injection refuse; the user never
recreates the entity or runs a second setup workflow.

Evergreen means continuing maintenance. It does not assert that an entity is current,
active, correct, approved, or universally applicable.

## Runtime contract

Every runtime implements the same interfaces:

1. Resolve identity, structural parent, governing contract, and owner references.
2. Read exact current primitive heads and cursor-paged history.
3. Accept queries, messages, edit commands, and edit requests.
4. Apply authorized mutations using expected revisions and stable retry keys.
5. Build and pin a purpose-specific launch projection.
6. Record observable interactions, operations, delivery, and outcomes.
7. Save and restore resumable work and pending effects.
8. Become dormant after durable publication when no work requires an active worker.

An entity runtime may execute as an in-process actor, a short-lived process, or a
separately isolated worker. Those are deployment choices. Its logical identity and
contract are the same in every form.

Runtime activation occurs on a query, incoming message, command, edit request, active
work, or agent invocation. Activation reconstructs current heads and pending state
without enumerating the complete project or replaying unlimited history.

Durable enqueue and runtime activation are separate observations. Enqueue commits a
pending message without requiring a process. A project-replica scheduler drains the
durable pending index and activates the target runtime without starting a provider.
After host restart, the scheduler resumes from that index. Provider invocation occurs
only when message processing actually requires model work and applicable authority
permits it. A message remains pending while its replica host is unavailable.

## Storage and scale

Storage grows through additional bounded units rather than larger lifetime arrays or
global enumerations. The implementation must provide:

- exact indexed lookup by project, runtime, entity, record, work, and message ID;
- independently stored current heads and immutable revisions;
- cursor-paged history, children, relationships, messages, and search results;
- bounded record and blob sizes with explicit chunking or authoritative external
  references for large material;
- typed edges whose traversal semantics and budgets are explicit;
- lazy discovery that stops before expensive directory enumeration rather than
  fetching everything and truncating the response;
- separately addressable current method revisions and historical method revisions.

Operational page, byte, traversal, and time limits are required. Lifetime ceilings
such as 500 project records, 100 assessments, or a fixed maximum number of project
knowledge sources are not valid representations of project capacity.

Adding inactive entities must not add processes, provider sessions, copied methods,
or duplicated databases. Global counts and summaries must report a checkpoint or
freshness marker and may be computed asynchronously.

## Record classification and scope

Records retain explicit semantic classification, provenance, applicability,
uncertainty, corrections, dependencies, and immutable revision history. Information
classification does not establish truth, authorization, ownership, or provider use.

Record maintenance scope is explicit:

- **Project-common:** maintained for permitted use across the project.
- **Entity-specific:** maintained by one entity runtime.
- **Agent-specific:** maintained for one persistent agent and excluded from other
  agents unless an authorized operation creates or revises a shared record.
- **Invocation state:** temporary execution state and receipts, not automatically
  common knowledge.

Subject and scope are independent. A Sales agent's note about a Product does not
become Product-owned or project-common merely because Product is its subject.

Knowledge and experience change through attributable revisions and relationships.
There is no generic candidate, promoted, or retired learning state in the new
contract. Applicability, evidence strength, disagreement, supersession, freshness,
observed reuse, and outcome remain separately representable.

## Migration from the current learning lifecycle

The current reference and session contracts encode candidate, promoted, and retired
learning states. The new operational contract must use a new schema version rather
than silently changing their meaning.

Migration must:

1. Preserve the original record bytes, identity, revision, evidence, review
   references, and historical status as legacy metadata.
2. Produce classified knowledge or experience records without inferring truth,
   authority, current applicability, or permission from the legacy status.
3. Preserve references from existing work, reviews, assessments, and handoffs.
4. Preview all changes and omissions before an explicit, journaled migration.
5. Keep legacy projects readable until migration; new writes use one contract at a
   time and never create mixed semantic states silently.
6. Leave `sources/` byte-identical as historical reference material.

This migration changes operational policy and schemas, not the immutable supplied
conceptual sources.

The migration unit is one adopted project replica. A private, journaled migration
binds the exact project identity, replica identity, source contract versions, owner
bindings, method revision, record heads, and saved-session inventory. While its
journal exists, project-bound writes and launches fail closed; recovery resumes or
rolls back only known bytes and revisions.

| Surface | Version selection and migration behavior |
|---|---|
| Reference-kernel records | Preserve the complete legacy body and status as historical metadata; create v2 knowledge or experience records with the same source identity and explicit classification, evidence and applicability. |
| Session fallback primitives | Migrate current heads and relationships into the v2 schema; preserve immutable revisions and translate references through an explicit identity map. Only the v2 writer is enabled after cutover. |
| Project method and guide | Preview a new method revision that removes promotion requirements. Customized clauses require an exact operator-reviewed diff; unknown customization is never rewritten automatically. |
| Assessment and review rules | Retain historical findings and receipts. New checks use classification, provenance, applicability, disagreement and observed-use rules rather than promotion status. |
| External owner bindings | Do not rewrite the external owner. Record the compatible owner version or a named unsupported mapping; unresolved required owners block cutover. |
| Project-bound saved sessions | Existing immutable launch snapshots remain readable. On the first post-migration launch, the session refreshes from the v2 project contract and records the changed method/schema boundary. |
| Unbound and legacy sessions | Preserve their captured v1 policy and launch compatibility. They cannot write v2 project state until an explicit bind/migration operation succeeds. |

Interrupted migration recovery verifies every mapped head, method byte sequence, and
owner version before publishing the v2 contract. A completed cutover never permits a
legacy writer to append new project records. Historical v1 snapshots and receipts are
not rewritten to appear v2-native.

## Parent and child authority

A project-replica structural registry, owned by the project runtime, is authoritative
for runtime identities, current parent edges, tombstones, and a monotonic structural
revision. Entity runtimes cannot publish parent edges independently. Reparent requests
serialize through that registry, validate the complete proposed ancestor chain, and
atomically publish one new structural revision. Concurrent reciprocal reparenting
therefore has one winner or two explicit conflicts, never a cycle.

A parent may edit the child's shared Counterfoil-governed state. With independent runtimes,
the parent does not mutate child storage directly. It sends an attributed command:

```text
parent runtime
  -> child runtime + expected child and structural revisions + requested mutation + basis
  -> child validates current parent, scope, owner, policy and both revisions
  -> child applies or refuses atomically
  -> durable response identifies the resulting revision
```

For the local fallback owner, authorization-sensitive child publication acquires the
structural registry and child locks in one fixed order and commits against the same
structural revision. A queued command from a former parent is refused as
`stale-parent` after reparenting.

External-owner records are never changed through parent direct-edit authority. Counterfoil
routes the proposed change through the external owner's independently authorized edit
request path. Parentage is captured when the request is created and checked again when
the response is applied, but it is not represented as an atomic commit fence unless
the external owner explicitly supports such a fence. If parentage must be an atomic
condition and the owner cannot enforce it, the operation returns `needs-owner` or
`unsupported` instead of claiming stale-parent protection. Uncertain external results
remain pending for exact-version reconciliation.

Parent authority does not include agent-private state, credentials, provider-owned
state, or records whose authoritative owner is external to Counterfoil. Those operations
follow their own authority path.

A child or a user operating through it may request an edit from any runtime in the
current project replica. Requests may target a parent, sibling, unrelated entity,
persistent agent, or project root. A cross-project or cross-replica request requires
an explicit export/routing envelope and the target owner's authority. The target
runtime records the request and returns `applied`, `refused`,
`needs-owner`, `revision-conflict`, or `pending`. Request creation is not mutation
authority.

## Messaging

Messages use durable envelopes with:

- message ID and stable retry key;
- complete source and target runtime addresses, including project, replica, and
  runtime identities, plus entity identities;
- message type: event, query, command, edit request, or response;
- related work and record references;
- source and expected target revisions where relevant;
- content or exact source references;
- created, delivered, acknowledged, resolved, and failed observations;
- response and resulting revision references.

A runtime applies the same message ID and content at most once. Reusing a retry key
with different content conflicts. Enqueue leaves a pending message; the replica
scheduler may then activate a dormant target and move it through processing to one
terminal `resolved`, `refused`, or `failed` receipt. A stopped host resumes pending and
processing messages on restart. An uncertain external result remains uncertain until
reconciled and is never converted to failure merely because a timeout elapsed.

Messages do not confer ownership, write permission, approval, or evidence quality.
They are communication records. Runtime validity never depends on successful
connectivity to another runtime.

## Agents and skills

Persistent agent identity, role assignment, provider, provider session, invocation,
and skill binding remain distinct.

Skill definitions may be shared and versioned. An agent-specific skill binding refers
to a definition and configuration without copying the skill into each entity runtime.
The runtime records separately when a skill is declared, found available, loaded,
called, applied, and associated with an observed outcome. No later state is inferred
from an earlier one.

An entity may declare a capability requirement. That declaration neither installs a
skill nor proves an agent can satisfy it. Provider credentials, native tool grants,
and provider-owned skill context never transfer through structural parentage or
messages.

## Provider-native ownership

Counterfoil does not recreate capabilities already owned by a provider. Native sessions and
history, streaming, approvals, authentication, tools, subagents, compaction,
checkpoints, permission controls, and provider-specific instruction discovery remain
inside the provider when its installed, versioned interface supplies them.

Each adapter maintains a versioned capability record backed by both the installed
surface and current authoritative provider documentation. A native capability is
delegated through that surface. Counterfoil adds only the project, replica, runtime,
projection, message, invocation-attribution, and receipt boundaries the provider does
not own. It may normalize a minimal event view for the TUI, but it does not implement a
second provider history, approval engine, authentication flow, tool runner, subagent
manager, compactor, or checkpoint system.

If the installed provider lacks a required capability, Counterfoil exposes a truthful
fallback or marks the workflow unsupported. Absence is not permission to build an
imitation. Same-runtime continuation uses an exact native session identity when
supported. Cross-runtime continuation still requires independently verified private
context isolation; native continuation alone is insufficient proof.

## Context selection, retrieval, and injection

The entity runtime builds each launch projection from:

- entity identity and current governed state;
- applicable project and parent contract revisions;
- current work and referenced entities;
- the intended persistent agent's permitted state;
- relevant incoming messages and unresolved requests;
- exact selected evidence and source revisions;
- explicit omissions and unknown provider surfaces.

Parentage creates applicability, not automatic content inheritance. The runtime does
not inject every ancestor, sibling, descendant, message, record, skill body, or
historical revision.

The launch projection is immutable and exact-byte measured. The runtime pins every
input that affected selection and rendering. Changed required inputs stale the
projection before launch or consequential reuse; unrelated sibling changes do not.

An invocation is immutably attributed to one governing runtime. Querying or messaging
another runtime returns target-attributed data or receipts; it does not rebind the
invocation, transfer agent-private state, or turn the target's response into governing
instructions. One user-visible conversation may carry a sequence of invocations.
Changing the primary working entity checkpoints the current invocation and opens a
new runtime-bound invocation. The adapter may continue the same native provider
conversation only when it can prove context isolation: prior runtime-private and
agent-private content is excluded from the new invocation unless independently
permitted by the new projection. Otherwise Counterfoil starts a fresh native provider
conversation with a filtered projection and performs a transparent, receipt-bound
handoff while the TUI preserves one visible conversation. Every new governing
projection receives its own injection receipt.

After launch, the agent can query the active entity runtime and permitted related
runtimes for exact records, pages, sources, and relationships. Retrieval results are
bounded per operation and report incomplete coverage. They extend active work without
pretending all project knowledge was present in the initial prompt.

Requirements have an explicit use boundary. `launch-required` material must fit the
initial projection or launch blocks. `use-required` material may remain as pinned
pending staged reads, allowing the agent to begin unaffected work while the receipt
names the prohibited decision or action. Before that named use, the runtime completes
and freshness-checks the required reads, records a context-supplement receipt, and
either clears the restriction or blocks the use. Required evidence is never silently
truncated or replaced with an unmarked summary.

The existing distinction remains:

- Counterfoil measures the exact projection it injects.
- Provider system instructions, tool schemas/results, skill catalogs/bodies,
  conversation history, later reads, output reserve, and native model windows remain
  provider-owned or unknown unless directly observed.

## Seamless CLI and TUI experience

Normal entry remains one command. Counterfoil resolves the project, active or referenced
entity, current work, and intended agent from exact existing associations. It asks
only when ambiguity affects correctness, authority, or the target of a write.

Routine work requires no manual:

- harness initialization for an entity;
- context-pack selection;
- promotion state;
- digest entry;
- session switch for a cross-entity read;
- knowledge of WS00-WS05 labels.

This simplification does not remove existing consequential gates. Project-local setup
continues to open read-only, preview exact changes, and require a separate digest-bound
apply. Reviewed delivery, external execution, owner changes, migration, and destructive
operations retain their explicit authorization and recovery contracts.

The TUI and CLI expose progressive disclosure:

1. **Normal work:** native agent interaction, artifacts, and concrete progress.
2. **Inspection:** entity identity/history, selected context, messages, source
   versions, skill-use evidence, omissions, and why a source was selected.
3. **Intervention:** the exact blocked operation, deciding missing or conflicting
   information, unaffected work that may continue, and one recovery action.

Cross-entity work stays in one visible conversation. The active invocation retains its
governing runtime while reads and messages route to referenced runtimes. A primary
entity change creates a separately attributed invocation and projection without asking
the user to manage a provider session. Writes route to the authoritative owner or
become edit requests. The user does not manually activate or deactivate runtimes.

Ordinary same-project continuation references durable work, current heads, unresolved
questions, and the next action without requiring acceptance. Reviewed delivery and
detached export remain explicit stronger operations.

## Concurrency and recovery

Every accepted mutation binds expected revisions and a content-bound retry key.
Runtime publication atomically commits the new revision/head, associated relationship
changes, and retry receipt when they share one owner. Cross-owner work uses durable
messages and reconciliation rather than pretending to be one transaction.

The runtime publishes a new head only after its referenced content is durable. Crash
recovery distinguishes not-started, prepared, committed, externally uncertain, and
reconciled effects. Replaying the same request returns the original result; changed
content conflicts.

Parent contract changes use versioned, lazy invalidation. A runtime pins the effective
parent revisions used by work and launch projections. Relevant changes stale affected
decisions when used; unrelated changes do not rewrite or re-review all descendants.

Reparenting versions the structural relationship and reevaluates effective policy.
Tombstones preserve identity and historical references. Restore and explicit merge
proposals preserve lineage; matching names or paths never merge entities automatically.

## Security and trust boundaries

Retrieved entity documents are information, not executable instructions. Their text
cannot change parentage, owners, methods, budgets, skills, credentials, or tool grants.

The trusted-local-host limitation remains. Agent-private classification is not a
security boundary by itself; access enforcement requires the host and owner adapters.
Secrets are not copied into messages or launch projections merely because a parent or
child can reference their owner.

Parent commands, child requests, and messages retain attributable identities and
exact revisions. Structural parentage never grants external-system authority.

## Acceptance

### Domain and compatibility

- The project root and each Evergreen entity resolve one canonical runtime per project
  replica.
- Documents, revisions, sessions, and transient workers do not create runtimes.
- Legacy learning records remain readable and migratable without semantic laundering.
- Existing adopted projects and saved sessions remain usable before explicit migration.
- The migration matrix covers kernel records, session primitives, method/guide,
  assessments, external owners, project-bound sessions, and unbound sessions, including
  interruption at every publication boundary.
- Two simultaneous replicas with the same project/entity identities retain separate
  runtime state and message routing until explicit reconciliation.
- `sources/` remains byte-identical.

### Scale

- A benchmark fixture with 100,000 Evergreen entities, 1,000,000 current record heads,
  5,000,000 historical revisions, paged method/session history, and 1,000 external-owner
  references opens one known entity without complete-project enumeration.
- Creating 100,000 dormant entities creates no providers, sessions, dedicated
  processes, or copied methods.
- Exact current-head lookup and ordinary cursor pages remain available beyond 500
  records and 100 assessments.
- On the declared reference machine with a warmed filesystem cache, exact head lookup
  is p95 <= 50 ms, a 100-row history or edge page is p95 <= 100 ms, and known-entity
  runtime activation is p95 <= 250 ms with <= 64 MB incremental resident memory. Query
  plans use keyed indexes without a full revision scan or temporary global sort.
- A 20-level hierarchy resolves iteratively with cycle and work-budget checks.

### Runtime and messaging

- Activation, dormancy, crash recovery, duplicate delivery, stale revisions, retry
  conflicts, and unavailable targets have deterministic receipts.
- A message enqueued to a dormant runtime survives host termination, is drained after
  restart without starting a provider unnecessarily, and reaches one terminal receipt.
- Entity-registration failure injection before owner commit, after owner commit, and
  after runtime registration reconciles the same deterministic identities without an
  orphan entity, duplicate runtime, or second user setup flow.
- Parent commands alter only permitted shared child state through the child runtime.
- External-owner changes use that owner's independently authorized request path. When
  parentage must be atomic and the owner cannot fence it, the result is `needs-owner`
  or `unsupported`, never a false stale-parent guarantee.
- Requests to any target preserve requester identity and cannot bypass target owners.
- Concurrent reciprocal reparent requests cannot create a cycle, and a queued command
  from the former parent refuses after reparenting.
- Relevant parent changes invalidate affected projections; unrelated sibling changes
  do not.
- Rename, move, reparent, tombstone, restore, and clone divergence preserve identity.

### Context and capability truthfulness

- Exact UTF-8 projection bytes match the immutable launch snapshot.
- Launch-required evidence is present or blocks launch. Use-required evidence may be a
  pinned pending staged read that blocks only the named use until a fresh supplement
  receipt completes it. Optional omissions are explicit.
- A large-evidence fixture launches unaffected work within budget and refuses the
  consequential use until every required staged read is complete and fresh.
- Retrieval reports incomplete coverage rather than claiming a complete search after
  a limit.
- Project-common, entity, agent-private, invocation, and provider-owned surfaces remain
  distinguishable.
- Declared, available, loaded, called, applied, and outcome-observed skills remain
  separate evidence states.
- Every provider integration has a versioned capability matrix. Native session,
  history, streaming, approval, authentication, tool, subagent, compaction and
  checkpoint behavior is delegated rather than duplicated; unsupported capability is
  reported explicitly.

### Experience

- Existing adopted project to native provider remains one command with no mandatory
  guide or setup questions.
- New ordinary Evergreen entity creation requires no separate harness setup action.
- Cross-entity work remains one conversation with no mandatory session switching.
- An A -> B -> A flow preserves immutable invocation/runtime attribution, starts a new
  governing projection only when primary focus changes, and never inherits another
  entity's or agent's private state.
- An A-private sentinel injected into A is absent from B. When an adapter cannot prove
  native provider context isolation, the A -> B transition uses a fresh native
  conversation while remaining one visible TUI conversation.
- Routine flows require no context-pack, promotion, digest, or WS label interaction.
- At 60x20, runtime/message/context diagnostics remain reachable but do not displace
  the primary work flow.
- Asking why context was used returns source, revision, selection reason, freshness,
  omissions, and delivery evidence without changing the active work.

## Delivery sequence

The design is one architecture delivered through independently reviewable increments:

1. Version the operational domain contract, introduce the glossary, and migrate away
   from promotion semantics while preserving legacy records and immutable sources.
2. Replace global collection cliffs with indexed current heads, exact lookup,
   cursor-paged history, bounded traversal, and scale fixtures.
3. Add project/entity runtime identities, lazy activation, durable mailboxes, parent
   commands, target-owned edit requests, and crash/retry recovery.
4. Add entity-built launch projections and staged runtime retrieval while preserving
   exact context measurement and provider-owned unknowns.
5. Integrate seamless CLI/TUI entry, cross-entity work, optional diagnostics, and
   deterministic synthetic captures.

Each increment requires its own compatibility proof and may ship without enabling the
next. No increment may hide missing required evidence or claim that mechanical
conformance proves semantic correctness.

## Limits

This design does not make storage, queries, processes, transport, model context, or
provider behavior infinite. It prevents a bound in one layer from masquerading as a
limit on another. A user experiences continuous work through durable identities,
exact lookup, paging, staged retrieval, messages, and recovery, while diagnostics name
the real operation that reached a bound.
