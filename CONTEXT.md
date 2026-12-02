# Counterfoil glossary

This glossary defines the terms Counterfoil uses to model durable project and Evergreen
entity continuity independently from the temporary provider invocations used to work with them.

## Structure

**Project**:
The root Counterfoil scope containing the managed body of work, its entities, governing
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
The shared Counterfoil implementation that executes the harness contract. Sharing the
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
Counterfoil owns project/runtime attribution and does not recreate those capabilities. It
does not own project, entity, runtime, or agent identity.

**Message**:
A durable, typed envelope from one runtime to another carrying an event, query,
command, edit request, or response without transferring authority by itself.

## Work sessions and integration

**Saved session**:
The existing external `session.json` container for a shell, launch sources, and mutable
work selection. It may exist without a managed work session; its ID is not a work-attempt
or provider-conversation ID.

**Managed work session**:
One bounded attempt on one immutable `work_ref`, with its own ID and one saved-session
ID. Its lifecycle is separate from provider processes and runtime invocations.
_Avoid_: Session (bare), agent session

**Standing session**:
The one reusable saved session per project and purpose that a project-addressed entry
reuses, or creates when none exists. A work checkout's managed saved session is its
standing session.

**Session binding**:
The rule that selects the one saved session an entry path acts on, from an attached
shell, an explicit ID, the launch environment, or the entry's intent. It never creates a
managed work session.
_Avoid_: Launch binding

**Integration target**:
An exact local Git branch ref, normally `refs/heads/main`, paired with an explicit
`local-only` or `remote-required` publication policy. A configured remote does not
choose the policy.

**Base commit**:
The exact integration-target commit from which a managed work checkout was created.

**Work checkout**:
The managed work session's isolated Git worktree and branch. Its path, Git repository
and checkout identities, branch, HEAD, project ID, and replica ID are pinned.

**Integration candidate**:
The exact commit and tree made by reconciling the frozen work head with the current
integration target in a temporary integration worktree.

**Finished**:
The integration candidate is proven on the local integration ref and, when the
policy is `remote-required`, on the configured remote ref. Cleanup occurs separately;
provider exit and invocation completion are not finish evidence.

## Workspaces and panes

**Workspace**:
One checkout of a project together with the live terminals running in it: either a
managed work session's work checkout or the project's main checkout. It is the
operator's unit for organizing work, not a new record; a work checkout's Workspace
takes its status from its managed work session. Every Workspace belongs to exactly one
project, and the first screen lists Workspaces grouped by project.
_Avoid_: Workspace for the set of registered repositories, Workspace for the first
screen, worktree, space

**Pane**:
One live terminal inside a Workspace, running a provider or a plain shell. A Workspace
may hold several panes on different providers. A pane, not a managed work session, is
what needs the operator's attention.
_Avoid_: Session, terminal, tab, agent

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
