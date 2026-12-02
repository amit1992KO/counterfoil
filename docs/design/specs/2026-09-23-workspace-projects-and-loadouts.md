# Counterfoil workspace, internal projects, and loadouts

Status: implemented · 2026-09-23 · Shipped in 0.8.0

## Outcome

Counterfoil opens on a workspace overview rather than a saved-session list. The overview reports the
availability and freshness of each adopted repository and Counterfoil project, exposes simple session
commands, and preserves exact resume access to existing sessions. A default session uses the
selected project's default loadout without a setup ceremony. A custom session lets the operator
choose context packages and requested skills before launch.

One repository has one Git lifecycle boundary and one **main Counterfoil project**. It may also contain
explicit **internal Counterfoil projects**. Each internal project has its own stable identity, private
database, saved sessions, managed work sessions, reviews, and loadouts. Internal projects share the
repository's Git lifecycle; they do not create a nested repository or independently move the
integration branch.

This design extends the managed work-session lifecycle. It does not weaken its work identity,
preview/apply, integration, publication, or finish requirements.

## Terms and identity boundaries

- **Workspace**: the read-only aggregate view of repositories and Counterfoil projects known to the local
  installation. It owns no project content.
- **Repository**: the Git top-level and common-directory identity that owns branch, worktree,
  integration, and publication operations.
- **Main Counterfoil project**: the compatible project represented by `.counterfoil/project.json`.
- **Internal Counterfoil project**: a project-scoped identity declared inside the repository. It owns
  separate private records and launch context while using the repository's Git lifecycle.
- **Context source**: one bounded project-owned file eligible to be supplied to a launch.
- **Context package**: a named, versioned set of context sources with a declared purpose.
- **Loadout**: a named, versioned selection of context packages and requested provider-native
  skills. Exactly one loadout may be the project default.
- **Loadout resolution**: the immutable launch-time result containing the project, loadout,
  package, source, digest, and requested-skill pins.

A repository identity, Counterfoil project identity, saved-session identity, managed work-session
identity, provider conversation, launch, and invocation remain distinct. An internal project ID is
never derived from its display name or directory name.

## Project ownership and storage

The existing `.counterfoil/project.json` remains the main project's compatible declaration. Internal
project declarations are Git-tracked beneath `.counterfoil/projects/<slug>/project.json`, with their
project method and operating files in the same directory. A declaration contains a stable project
ID, display name, optional bounded repository-relative content scope, owner mappings, context
packages, loadouts, and one default loadout ID. Slugs are path labels, not identity or authority.

Each internal project resolves to a separate private state namespace and database keyed by the
repository identity, checkout/replica identity, and stable project ID. Its Work records, reviews,
assessments, saved sessions, managed work-session journals, and launch receipts must not appear in
another project's reads. Separate clones and worktree replicas do not share private records merely
because they contain the same committed project ID. Shared repository facts may be referenced by
identity; they are not copied into every private database.

The workspace may aggregate replicas of one logical project only when both repository and project
identities match. Aggregated counts retain their contributing replica IDs, and detail views remain
replica-scoped. A freshness summary may report the newest valid contributing revision, but must
identify its replica and cannot merge or rewrite histories.

Repository Git operations remain serialized by the existing Git common-directory lifecycle lock.
An internal project's managed session starts from the repository's authorized integration ref,
creates a repository worktree, and finishes through the same repository owner checkout as the main
project. Its checkout receives a fresh private replica only for that internal project. A logical
internal project is not treated as a nested Git top level.

The committed main `.counterfoil/project.json` remains the sole owner of the repository's `work_session`
policy, including integration ref, publication mode, remote, and required checks. Internal projects
inherit but cannot override that policy. Start and finish plans pin the committed root-policy digest
alongside the internal project identity and declaration digest.

Managed start still requires a portable Git-tracked Work owner. An internal project may index Work
in its private database, but the Work used for a managed session must have an exact file-owned
record within the internal project's tracked declaration scope and must resolve to identical bytes
in the new worktree. Private-database-only Work remains `private-owner-not-portable` and requires an
explicit portable handoff before start. A main or internal project without a valid committed root
work-session policy remains `policy-required`.

Project creation is preview/apply and refuses duplicate IDs, duplicate slugs, overlapping ambiguous
scope rules, unsafe paths, symlinks, unknown owner declarations, or a missing adopted main project.
The natural-language command `create a Counterfoil project` routes to this deterministic operation. It
always produces a preview and requires a separate explicit confirmation carrying the preview
digest before apply. It never authorizes Git publication, provider actions, or unrelated mutation.

Creating a project publishes Git-tracked declarations but does not commit them or bypass the clean
integration-checkout gate. Until those declarations are committed on the authorized integration
branch, the workspace reports `pending-integration` and managed start returns
`project-not-integrated`. When creation occurs inside an existing managed session, that session's
normal checked finish may integrate the declaration; direct creation requires the operator's normal
reviewed commit workflow.

The root provider entry cards and managed `AGENTS.md` block route by the project identity pinned in
the launch snapshot. Main-project launches use `.counterfoil/METHOD.md` and `.counterfoil/project.json`;
internal-project launches use the named `.counterfoil/projects/<slug>/` method and declaration. The
rendered launch input explicitly identifies that route and must not embed another project's context.
Provider discovery of the repository-root instructions is expected, so those instructions must
describe the routing rule without instructing every launch to load the main project.

## Context packages and loadouts

Context packages and loadouts are project-owned declarations. Version 1 supports flat package
membership: a package lists context sources and cannot include another package. This avoids cycles,
hidden transitive growth, and ambiguous source ownership.

Every context source declares whether it is `required` or `optional` and must:

- resolve beneath the repository and within the project's declared content scope, when one exists;
- use a supported text format and existing owner/path validation;
- be a regular, non-symlink file within configured size and aggregate launch limits;
- have an exact source ID, byte length, digest, and availability result at resolution time.

A loadout contains an ID, display name, purpose, ordered package IDs, ordered requested skill IDs,
and revision. Duplicate references, unknown IDs, unsupported provider constraints, and unbounded
values are rejected. A project may have multiple loadouts but exactly one resolvable default.
Existing main projects without loadout declarations receive a compatible virtual default that
contains their current project context and no requested skills; Counterfoil does not rewrite their
manifest merely by reading it.

The launch-time resolution expands packages, removes duplicate sources by stable source identity,
preserves declared order, checks the context budget, and records exact source bytes/digests. Missing
or over-budget required sources block resolution. Optional sources are considered in declared order;
an unavailable or over-budget optional source is recorded in an omission receipt with its exact
reason and makes the loadout degraded rather than silently disappearing. Editing a package or
loadout later does not alter an existing launch receipt or resumed session. A new launch resolves
the latest authorized revision; resuming an existing saved session uses its pinned resolution
unless the operator explicitly starts a new managed work session.

## Skill truth and provider boundary

Loadouts request provider-native skills by stable configured name. Counterfoil reports three distinct
states:

- **selected**: the loadout requested the skill;
- **supplied**: Counterfoil included an available skill body or provider instruction in the launch input;
- **provider-confirmed**: a provider-owned receipt or capability explicitly proves activation.

`selected` and `supplied` never imply `provider-confirmed`. If a provider exposes no bounded skill
discovery or activation evidence, the UI reports loaded state as `unknown`, not available or
failed. Counterfoil does not install, enable, emulate, or inspect private provider-native skills unless a
separately versioned provider adapter contract authorizes and proves that operation.

Context supplied as exact embedded prompt/input bytes is reported as **supplied**. A file merely
present in the provider's working directory is **discoverable**, not supplied. Counterfoil reports
**context fully supplied** when every selected context source was supplied, none was omitted, and
the accepted context budget was respected. It may report **fully loaded** only when context is fully
supplied and every requested skill is provider-confirmed. When skill activation is unknown, the UI
must say so and must not use `fully loaded`. Neither label claims model attention, comprehension, or
compliance.

## Workspace status service

The workspace overview is backed by a typed, read-only status service. Rendering the overview must
not adopt a repository, open a database for migration, refresh an external source, create a
session, or modify selection.

A private local workspace registry is the durable source of repositories shown outside the current
entry repository. Registration and removal are explicit preview/apply operations that pin canonical
repository and Git common-directory identities; the registry does not scan arbitrary folders. The
current entry repository is always included ephemerally, even with no saved sessions. Successful
adoption may offer an explicit registration step. Existing saved-session roots are compatibility
hints and may be shown as unverified until their repository identity is revalidated; they are not
the sole discovery source.

For each repository and project it reports:

- stable identity and display label;
- main or internal project kind;
- private database validation state;
- last durable data revision timestamp and revision identity;
- project declaration and default-loadout availability;
- managed-session counts grouped by starting, active, finishing, blocked, finished, abandoned, and
  recovery-required;
- provider and external-owner health only when an adapter supplies explicit evidence.

Availability is one of `available`, `degraded`, `unavailable`, or `unknown`, with typed reasons.
Database freshness comes from the latest valid durable record/event revision, not filesystem mtime.
An empty valid database is `available` with no last-data timestamp. External services and
provider-native skills are `unknown` unless their owning adapter proves health. One unavailable
project must not prevent healthy projects from appearing.

Lifecycle summary mapping is complete: `planned` and `provisioning` are starting; `active`,
`quiescing`, and `ready` are active; `integrating`, `candidate-ready`, `publishing`, and
`integrated-local` are finishing; terminal states map to finished or abandoned. Typed blocker and
recovery conditions override the normal bucket. Provider process liveness is a separate field and
never changes a lifecycle state by inference.

## Session creation and launch binding

The workspace keeps an explicit current project and, for managed sessions, an explicit current Work
item. It never selects Work by recency, title similarity, active branch, or another session's state.

`New session` performs the managed start flow using the current project, current eligible Work,
default loadout, and configured default provider. The selected-project panel continuously exposes
the current read-only start-plan summary and digest. The command authorizes apply of that displayed
plan after immediate revalidation. If no eligible Work is selected, it returns `work-required` and
opens one bounded Work picker; if no default provider is configured, it returns `provider-required`
and opens one bounded provider picker. It does not create an unmanaged or ambiguously bound session.

Version 1 preserves the existing managed-start refusal for every project carrying a
`runtime_contract`. The workspace reports `runtime-v2-worktree-unsupported`, New session performs
no partial start, and the operator may inspect or resume compatible existing sessions. Supporting
runtime-v2 requires a separately specified replica/cutover contract; this feature cannot remove the
gate or copy its database into a worktree.

After managed start creates the isolated Git worktree, private project replica, and saved session,
the orchestration service resolves the selected provider, pins the loadout, creates a concrete
launch reservation, renders exact provider input, and spawns the provider. These are journaled
phases, not one assumed atomic action. A crash or provider spawn failure leaves a recoverable
managed session with its exact completed phase and never claims the provider started. The underlying
managed-start CLI remains valid and continues to create no provider by itself.

`Custom session` uses the same lifecycle but opens a selection screen before apply. The operator
may choose a saved loadout or an ad hoc combination of packages and skills. An ad hoc selection is
pinned to that session but is not persisted as a reusable loadout unless the operator explicitly
saves it. Saving a loadout is a separate project-owned mutation with validation and a receipt.

Before provider spawn, the launch snapshot pins:

- repository, project, Work, managed work-session, checkout, and saved-session identities;
- loadout ID/revision or ad hoc selection digest;
- context package revisions and exact source IDs/digests;
- requested skill IDs and their selected/supplied/unknown states;
- exact rendered prompt digest, provider adapter, and context-budget result.

The launch reservation closes the existing validation-to-spawn race. A missing source, changed
digest, stale loadout, unavailable required context, exceeded budget, changed project scope, or
mismatched checkout makes the plan stale and blocks launch. Optional unavailable context must be
shown and explicitly omitted in the resolution; it is never silently described as loaded.

## TUI and CLI information architecture

The TUI starts on **Workspace**. Its first viewport prioritizes compact operation over explanatory
copy:

```text
Workspace                         DB        Updated          Availability
> Storefront repo / Main          ready     12 minutes ago   available
  Storefront repo / Holiday       ready     1 day ago        degraded

[n] New session   [c] Custom session   [r] Resume   [p] Projects   [?] Help
```

Selecting a project reveals its default loadout, current Work, active sessions, and typed status
reasons. Project management lists the main project and internal projects beneath their repository.
The existing exact session list remains accessible through Resume; old session IDs and launch
receipts remain readable.

Plain CLI commands expose the same service contracts and JSON schemas as the TUI. They include
workspace status, repository register/remove preview/apply, project list/create preview/apply,
loadout list/show/save, and default/custom session start. The TUI remains an adapter over shared
services and cannot invent success that the CLI/service did not return.

## Safety, concurrency, and recovery

Project, package, and loadout writes use canonical digest-pinned preview/apply, stable retry keys,
strict schemas, no-follow path validation, atomic publication, and directory fsync. Private state
continues to use project/state locks in the global order defined by the managed-session lifecycle.
Git actions additionally acquire the repository lifecycle lock first.

Concurrent project creation has one exact winner for the same ID or slug. Concurrent edits to a
loadout require its expected revision. A launch either binds one complete loadout resolution or
publishes no launch association; recovery may complete an exact intent but cannot select a newer
loadout. Another project's database, session, or loadout is never reset, migrated, or repaired as a
side effect.

## Compatibility and migration

- `.counterfoil/project.json` and existing saved sessions remain readable without byte changes.
- Existing projects receive a virtual main-project/default-loadout view until the operator
  explicitly saves new declarations.
- Legacy saved sessions remain `legacy-unmanaged`; no loadout or internal-project history is
  invented for them.
- Existing provider launch receipts remain valid. New optional fields are added only through a new
  versioned snapshot schema.
- The session-first screen remains available as Resume, but Workspace becomes the initial route.
- Browser inspection may read workspace, project, and loadout receipts but cannot create projects,
  save loadouts, start sessions, launch providers, or mutate Git.

## Out of scope for version 1

- Installing or enabling provider-native skills.
- Inferring context packages from prose, folder names, or brand similarity.
- Sharing one internal project's private records with another without an explicit future handoff
  contract.
- Independent Git integration targets for internal projects in the same repository.
- Managed worktree start for runtime-v2 projects before a separate replica/cutover contract exists.
- Nested package dependencies, remote loadout registries, automatic external health checks, or
  background synchronization.
- Claiming that supplied context was read, understood, or followed by a model.

## Acceptance

- The first TUI screen lists repositories and main/internal Counterfoil projects with typed database,
  freshness, and availability status without mutating them.
- The current adopted repository appears with zero saved sessions; another repository appears only
  after explicit registry apply and disappears only after explicit registry removal.
- A repository may have a compatible main project and two internal projects whose private DBs,
  Work, reviews, sessions, and loadouts are mutually unreadable through project-scoped APIs.
- Separate checkouts with the same committed internal project ID retain distinct replica-scoped
  histories; aggregate status names every contributing replica and does not merge records.
- All three projects share the repository Git lifecycle lock and integration target; an internal
  project cannot independently advance main.
- Internal start and finish plans inherit and pin the committed root work-session policy. A newly
  created but uncommitted project is `pending-integration` and cannot start a managed session.
- With an explicit eligible Work selected, New session starts from the current authorized
  integration OID, pins the default loadout, reserves a concrete default-provider launch, and
  spawns it without another setup screen.
- Without explicit Work, New session returns `work-required` and never creates an unmanaged
  fallback session.
- File-owned internal Work with identical committed bytes starts successfully; private-only Work
  returns `private-owner-not-portable` until an explicit portable handoff exists.
- Custom session pins an ad hoc selection without saving it; explicit Save loadout makes a reusable
  project-owned revision.
- Editing a loadout or source after preview makes apply stale. Editing it after launch does not
  rewrite the existing snapshot or resumed session.
- Cross-project source paths, symlinks, missing required sources, budget overflow, stale revisions,
  and ambiguous scope are rejected before provider spawn.
- Optional omissions have receipts and prevent a `context fully supplied` label. Discoverable
  working-tree files are never reported as supplied prompt bytes, and `fully loaded` additionally
  requires provider confirmation for every requested skill.
- Skill state never advances from selected or supplied to provider-confirmed without provider-owned
  evidence.
- A runtime-v2 project reports `runtime-v2-worktree-unsupported`; New session creates no partial
  managed session, worktree, replica, launch reservation, or provider process.
- A crash between managed start, launch reservation, rendered input, and provider spawn recovers
  from the exact journaled phase and never invents provider liveness.
- A launch for internal project A contains A's method/context and the root routing rule but no
  sentinel content from internal project B or the main project's private context.
- Existing projects and sessions remain readable, and the exact legacy session list is available
  from Resume.
- `create a Counterfoil project` always returns a preview; only a separate confirmation with its exact
  digest may create declarations, and neither step mutates Git or another project.
