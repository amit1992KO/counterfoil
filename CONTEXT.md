# Astra Harness

Astra models durable project and Evergreen entity continuity independently from the
temporary provider invocations used to work with them.

## Structure

**Project**:
The root Astra scope containing the managed body of work, its entities, governing
contract, and authoritative owner references.

**Entity**:
A stable subject inside one project whose identity persists across changes to its
name, location, documents, state, and relationships.

**Evergreen entity**:
An entity maintained beyond one task or invocation. Every Evergreen entity has one
durable entity runtime; Evergreen does not imply current, active, or true.

**Structural parent**:
The single project or Evergreen entity that contains a subordinate runtime in the
harness hierarchy. Parentage is acyclic and does not itself grant data ownership.

## Runtime

**Runtime kernel**:
The shared Astra implementation that executes the harness contract. Sharing the
kernel does not merge runtime identity, state, mailboxes, context, or recovery.

**Entity runtime**:
The independently addressable, durable, lazily activated harness instance for one
Evergreen entity within one project replica. It may be dormant without an
operating-system process.
_Avoid_: Entity session, entity project

**Project replica**:
A checkout-local continuity namespace for one copy of a project. Replicas share the
committed project and entity identities but never silently merge private runtime state.
_Avoid_: Clone project, duplicate project

**Invocation**:
A temporary execution by a provider worker or subagent within a runtime. An
invocation does not become an Evergreen entity or runtime.
_Avoid_: Runtime, persistent agent

**Provider conversation**:
A native provider continuity channel that may carry a sequence of separately
attributed invocations. The provider owns its native history, streaming, approvals,
authentication, tools, subagents, compaction, checkpoints, and permission controls;
Astra owns project/runtime attribution and does not recreate those capabilities. It
does not own project, entity, runtime, or agent identity.

**Message**:
A durable, typed envelope from one runtime to another carrying an event, query,
command, edit request, or response without transferring authority by itself.

## Information and agency

**Record scope**:
The declared maintenance boundary of a record: project-common, entity-specific,
agent-specific, or invocation-specific. Scope is separate from the subjects a record
describes.

**Agent**:
An identified actor whose role, skills, provider sessions, and invocations are
associations rather than substitutes for its identity. Only an explicitly Evergreen
agent receives an entity runtime.

**Skill binding**:
An agent's declared association with a skill definition and configuration. Binding,
availability, loading, calling, application, and observed effect are distinct states.

## Context

**Context selection**:
A purpose-specific operation that resolves permitted records and exact revisions
from project, entity, and agent scopes while naming material omissions.

**Launch projection**:
The bounded, immutable representation an entity runtime prepares for one invocation.
It is not the project, entity, or total knowledge available through later retrieval.
_Avoid_: Project context pack, entity knowledge limit

**Injection**:
Delivery of one launch projection to a provider invocation. Injection evidence does
not prove provider attention, compliance, or complete native context fit.
