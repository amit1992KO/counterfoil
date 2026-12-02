# Module map

What each Counterfoil package, module and example owns and, where one exists, the test file that covers it. It is
kept in step with the code: adding or changing a module updates its entry here in the same
commit, and a new module gets an entry. The short top-level layout is in
[`AGENTS.md`](../../AGENTS.md).

## Entry and terminal UI

- `counterfoil_session/`: independently installable local session shell, native Claude/Codex launcher, external revision store, read-only observer and authenticated loopback inspector UI; see [`docs/guide/cli.md`](../guide/cli.md).
- `counterfoil_session/tui.py`, `tui_state.py`, `guide.py`: optional terminal launcher, context-first fresh entry and bootstrap, exact single/multi-project coordination, and bounded source-cited local AI orientation on resume.
  - Reads retain the exact selected `ProjectRef` and private state; guide jobs own one process group through cancellation and cleanup.
  - Context budgets and asynchronous setup delegate to shared services; setup requires a separate digest confirmation and retains a private recovery plan.
  - `session_tests/test_tui_fast_entry.py` covers provider-free entry, literal budget/source details, setup preview/apply/recovery and compact-screen fit.
- `counterfoil_session/workspace_tui_state.py`: frozen exact-project, Work, provider, and custom-loadout selection reducers for the read-only Workspace-first TUI route; `session_tests/test_workspace_tui.py` covers compact layout, exact Resume, managed preview/apply, project-create confirmation, and runtime-v2 refusal.
- [`docs/guide/tui.md`](../guide/tui.md), [`docs/images/tui/`](../images/tui/): Workspace-first terminal flow; current `17`–`18` Textual captures from synthetic projects and explicitly historical `01`–`16` examples.

## Saved sessions and binding

- `counterfoil_session/store.py`: private saved-session persistence and project-bound revalidation; selected internal sessions pin a replica ID and recover their exact `ProjectRef` for launch reads and work selection.
- `counterfoil_session/session_binding.py`: the one Session binding rule every entry path asks which Saved session it acts on (attached shell, explicit ID, launch-environment mapping, then the intent's fallback: reuse the Standing session, create fresh, existing only, or require explicit).
  - Returns the stored record as saved or a typed `ValueError` refusal with a stable `.kind` (`require_bound` for entries that never want an unbound result; `names_session` for "does anything name a session"); never reads the process environment, resolves launch policy, records an Invocation or creates a Managed work session.
  - Built on `Store.belongs_to` (read-only identity check) and `Store.standing_session` (lock-held, non-resolving reuse-or-create).
  - Callers:
    - `cli.py`: session-addressed commands through `addressed_session`, `counterfoil open`, `welcome`.
    - `project_cli.py`: `enter` for the provider shortcuts and plain entry, `context --budget`.
    - `review_cli.py`: `work`, `check`, `review`, `handoff`.
    - `setup.py`: `propose_setup`.
    - `lifecycle.py`: `new_project_session`, create fresh for `counterfoil new` and the TUI.
    - `tui_state.py`: `startup_binding`, `bind_chosen_session` for TUI startup and launcher picks.
  - `session_tests/test_session_binding.py` is the table test at that interface, over the real store, including a two-process standing-session race.
  - The operator-facing rule, refusal kinds and behaviour changes are in [`docs/guide/cli.md`](../guide/cli.md) ("Session binding"); the decision is [`docs/design/adr/0003-launch-environment-binds-never-falls-back.md`](../design/adr/0003-launch-environment-binds-never-falls-back.md).
- `counterfoil_session/native_sessions.py`, `repo_fingerprint.py`: read-only native Claude/Codex session finder and a keyed repository fingerprint.
  - The finder reports per-session confidence (authoritative/corroborated/heuristic/unresolved), does bounded identity-only reads, resolves `worker register --self` identity, and supports an exact environment-ID lookup independent of the newest-300 discovery cap.
  - The fingerprint is keyed (HMAC, per-user key) and recognizes worktrees and other clones.
  - `session_tests/test_native_sessions.py` and `test_repo_fingerprint.py` cover each confidence level, real worktrees and clones, caps, body privacy, title precedence and key safety.
- `counterfoil_session/launch.py`: native interactive provider launch; the provider inherits the user's terminal and project setup. `session_tests/test_launch_fixes.py`.
- `counterfoil_session/run.py`: absolute-path entry point for the installed shim and multiplexer child sessions.
- `counterfoil_session/replica.py`: private checkout-local replica identity. `session_tests/test_replica.py`.

## Managed work sessions

- `counterfoil_session/session_orchestration.py`: digest-pinned managed provider launch, private immutable intent/snapshot publication, ordered lifecycle phases, single-winner spawn reservation, exact recovery, shared explicit `LaunchCorrelation`, conservative fingerprint liveness, synchronous no-process `spawn-failed` proof, and external-worker quiescence; `session_tests/test_managed_launch.py` covers source staleness, project scope, process races, and uncertain liveness.
- `counterfoil_session/work_session.py`, `work_session_store.py`: frozen managed work-session identities, versioned internal-project start plans and receipts, digest-chained lifecycle events and state derivation.
  - Event-file publication is private and append-only with revision/retry concurrency, plus a disposable generation index with a synced pending-increment marker.
  - Normal updates validate only the selected full chain, while damaged metadata rebuilds from authoritative histories.
  - `session_tests/test_work_session.py` exercises transitions, corruption, crash windows and process races.
- `counterfoil_session/work_session_finish.py`, `builtin_skill.py`, `builtin_skills/`: checked digest-pinned integration candidates, non-force publication, exact recovery and conservative temporary-worktree cleanup; packaged coordination skill bytes are supplied without claiming provider loading.
- `counterfoil_session/git_workspace.py`, `lifecycle.py`: bounded read-only Git snapshots and digest-pinned managed starts.
  - Main start reads root policy without resolving sibling declarations and compares exact Work bytes with both committed HEAD and the integration/base OID before provisioning.
  - An explicit internal-project start inherits committed root Git policy, pins root/declaration/Work bytes and path identities, journals a selected replica, then provisions only that project's checkout-local private namespace and saved session.
  - Recovery refuses unexpected ignored private state before activation.
  - `session_tests/test_work_session_git.py` and `test_internal_work_session.py` cover real temporary repositories, remotes, retries, crash windows, scope and ownership gates.
- `counterfoil_session/process_group.py`: one helper that signals a child process group the runner created and treats an already-exited group as success, including the macOS zombie-leader `EPERM` case.

## Projects, workspace and loadouts

- `counterfoil_session/owner_config.py`: explicit bounded owner, observation and context declarations; selected internal owner paths are checked against content scope and a project-specific private database.
- `counterfoil_session/project.py`, `project_cli.py`: current-project discovery, idempotent adoption, existing-owner mappings, project method revisions and terminal entry; empty main context requires no sibling-declaration scan.
- `counterfoil_session/project_scope.py`: read-only repository-root resolution of the main project and direct internal project declarations, with immutable project references and checkout-local private state paths.
- `counterfoil_session/project_creation.py`: digest-pinned preview/apply creation of direct internal project declarations, with a private retry journal and one atomic directory publication; the root entry cards route by the selected launch project.
- `counterfoil_session/loadouts.py`: strict project-owned context package/loadout schemas, immutable source and ordered package-revision pins, and revision/digest/retry-pinned selected-declaration saves; `context_budget.py` renders only pinned supplied text.
- `counterfoil_session/context_budget.py`: exact Counterfoil prompt bytes, labeled token heuristics, source transport and explicit unknown provider/capability surfaces; measured by the same renderer used for native launch snapshots.
- `counterfoil_session/workspace_registry.py`, `workspace_status.py`: private explicit repository registration with digest/retry-pinned atomic apply, and a read-only typed workspace status projection from selected Git, project, database, and work-session evidence.
  - Selected status bypasses unrelated registry repositories; full Workspace refresh is background, single-flight and visibly cached with age/error.
  - `session_tests/test_workspace_registry.py` and `test_workspace_status.py` cover identity, corruption, freshness, and no-write reads.
- `counterfoil_session/workspace_cli.py`: versioned workspace, project, loadout, and managed-session CLI previews/results over the shared services. It preserves provider-free `session start` and exact saved-session Resume; `session_tests/test_workspace_cli.py` covers strict JSON, no-fallback entry, confirmation pins, and legacy routes.
- `counterfoil_session/setup.py`: bounded native headless proposals, exact managed-block previews and locked journaled application; `session_tests/test_setup.py` covers byte preservation, recovery, process concurrency and CLI/provider boundaries.
- `counterfoil_session/learning.py`: the learning loop.
  - `counterfoil learn review-loadout` asks a bounded headless provider to draft a leaner loadout revision (make a source discoverable, or drop an optional one).
  - It reports always-on bytes before and after and returns an exact `counterfoil-loadout-save-request-v1`.
  - It never writes the project; any change goes through `counterfoil loadout save` preview/apply.
  - `keep` is a valid outcome, and dropping a required source, unknown sources and unknown change kinds are refused.
  - `session_tests/test_learn_cli.py` covers it at the CLI with a fake provider.
- [`docs/concepts/project-entry.md`](../concepts/project-entry.md): project-owned entry and provisioning design; implementation and preservation evidence was kept as local receipts and is not published.

## Runtime v2

- `counterfoil_session/primitives.py`: project-local SQLite fallback primitives with revisions, retry keys and graph relationships; existing registries and graphs remain authoritative.
- `counterfoil_session/runtime_records.py`, `runtime_cutover.py`, `runtime_migration.py`, `runtime_store.py`: explicit no-promotion v2 record validation, independently recomputable cutover evidence, and replica-bound preview/apply migration; legacy v1 databases remain readable and byte-preserved after the journaled cutover.
- `counterfoil_session/runtime.py`, `runtime_scheduler.py`: bounded per-address runtime reconstruction, revalidated reference-counted activation caching, checkpoint-before-release eviction, and replica-local indexed mailbox recovery; only validated handler outcomes create provider-required work, without launching a provider.
- `counterfoil_session/projection.py`, `runtime_retrieval.py`: deterministic principal-filtered launch projections, exact-byte immutable receipts, indexed target-attributed retrieval, and fresh supplement receipts that gate only explicit named uses.
- `counterfoil_session/invocations.py`, `runtime_terminal.py`: durable runtime-bound invocation receipts and terminal-first manual subscription handoffs; no provider execution.
- `counterfoil_session/runtime_facade.py`, `runtime_cli.py`: authenticated read/mutation boundary, strict bounded CLI DTOs and legacy `records` compatibility label; named-use gates recover exact saved invocation authority.
- `counterfoil_session/runtime_mutations.py`: production composition of existing message, projection, invocation and terminal services; saved principals and existing grants stay authoritative, and terminal-prepare v1 stays an honest manual preview.
- `counterfoil_session/runtime_tui_adapter.py`: exact saved-invocation facade adapter for explicit `counterfoil tui --project PATH --invocation ID`; reads never adopt, migrate, bootstrap authority or run a provider.
- `counterfoil_session/tui_runtime.py`: frozen runtime/entity/message/projection display state and paging/focus reducers; Textual integration remains a display adapter.
- `counterfoil_session/runtime_contracts.py`: strict immutable values shared by the Evergreen runtime services. `session_tests/test_runtime_contracts.py`.
- `counterfoil_session/runtime_registry.py`: replica-local Evergreen runtime identity and structural registry. `session_tests/test_runtime_registry.py`.
- `counterfoil_session/runtime_messages.py`: durable replica-local mailboxes and explicit reviewed message imports. `session_tests/test_runtime_messages.py`.
- `counterfoil_session/owner_adapters.py`: explicit authoritative-owner boundaries for Evergreen entity registration.

## Evidence, checks and review

- `counterfoil_session/assessment.py`, `assessment_sources.py`, `assessment_rules.py`: project-scoped evidence normalization, exact source pins, structural checks and explicit append-only assessment reviews; ordinary JSON Work dependency/step-fragment closure, native ownership pins and explicit excluded-source coverage requiring qualified review; bounded contracts and fixtures under `session_tests/fixtures/assessment/`.
- `counterfoil_session/handoff.py`, `review_cli.py`, `method_upgrade.py`: shared exact review-bound handoff envelopes, project/session CLI work association, and explicit journaled 2.1.0 policy upgrades; wire schema and regression fixtures under `session_tests/fixtures/assessment/`.
- `counterfoil_session/app.py`, `web/review.js`: authenticated, read-only scoped Work/project inspection with backend cursor/coverage plus explicit shared-engine check/review/handoff previews; browser inspection never changes launch assignment. `session_tests/test_review_api.py` verifies identity, scope, stale reviews and inspector-only version transitions.
- [`docs/reference/verification.md`](verification.md): how to verify a build, what CI covers, and a dated evidence log from 0.3.1 to 0.8.0.
- [`docs/archive/implementation-status-0.3.1.md`](../archive/implementation-status-0.3.1.md): historical 0.3.1 implementation status and explicit acceptance boundary; current checks are in [`docs/reference/verification.md`](verification.md).
- `counterfoil_session/observer.py`: bounded, read-only projections of public provider events and project evidence. `session_tests/test_observer.py`.
- `counterfoil_session/workstream_projection.py`, `workstream_adapters.py`: read-only, project-bound workstream capture with bounded coverage, and the explicit schemas for file and fallback-primitive projection. `session_tests/test_workstream_projection.py`.

## Providers

- `counterfoil_session/providers.py`: native Claude/Codex/Gemini injection and explicit custom CLI adapters; receipts distinguish supplied instructions from model compliance.
- `counterfoil_session/provider_capabilities.py`, [`docs/reference/provider-capabilities.md`](provider-capabilities.md): frozen version-pinned build/delegate/fallback boundaries backed by official documentation and bounded installed-surface fixtures; provider-native sessions, history, streaming, approvals, authentication, tools, subagents, compaction, checkpoints, and instruction/configuration discovery must be delegated, never recreated by Counterfoil.

## Install and doctor

- `counterfoil_session/skill_install.py`: places the bundled `counterfoil-work-session` skill in the Claude and Codex user skills directories on every `counterfoil install` (opt out with `--no-skills`), behind a `.counterfoil-managed.json` ownership marker.
  - Updates or removes a directory only while it holds exactly the two files Counterfoil wrote (a user-added file or edit makes it `locally-modified`).
  - Atomic stage-and-rename with a name-and-content-checked leftover sweep.
  - `place_skills` never raises and receipt or target-resolution failures only warn; outcomes are recorded in the install receipt.
  - `session_tests/test_skill_install.py` covers every outcome, byte identity, crash recovery and installer integration.
- `counterfoil_session/doctor.py`, `doctor_repair.py`: `counterfoil doctor` read-only checks of the runtime, executables, install receipt and shim, source drift, skill placement (via `skill_install.plan_skill`), state-dir modes, the fingerprint key, the current project and interrupted owner journals; never provider auth.
  - A digest-bound repair plan (skill placement, state-dir and key chmods through no-follow descriptors, key creation) is applied under a lock with a resumable 0600 journal; everything else is report-only.
  - `session_tests/test_doctor.py`, `test_doctor_repair.py` and `test_doctor_cli.py` cover every check row, the no-write guarantee, digest refusal, resume, stale journals, changed preconditions, untouched user state, the lock and the exit codes.
- `counterfoil_session/install.py`: installs a standalone application copy and executable into a user prefix. `session_tests/test_install.py`.

## Reference kernel (`counterfoil_harness/`, `protocol/`)

- `protocol/`: portable host/agent operating instructions and domain template.
- `counterfoil_harness/`: Python standard-library reference kernel, CLI, adapter interfaces, and deterministic demonstration.
- `counterfoil_harness/grounding.py`: opt-in claims-v1 evidence capture, domain standards, claim assessments, acceptance adjudication and content-bound delivery.
- [`docs/concepts/method.md`](../concepts/method.md): portable WS00–WS05 behavior, host boundaries, structural checks and semantic acceptance limits.
- `counterfoil_harness/kernel.py`: durable records and mechanical use checks, kept distinct from semantic judgment. `tests/test_kernel.py`.
- `counterfoil_harness/adapters.py`: the model-neutral proposal interface; a prompt adapter is not an authority boundary.
- `counterfoil_harness/demo.py`: fictional scenarios that exercise the reference without live models or tools.

## Decisions and specs

- [`docs/design/adr/`](../design/adr/): accepted repo-scoped architecture decisions.
  - [ADR 0001](../design/adr/0001-independent-runtime-per-evergreen-entity.md) records the independent lazy runtime boundary for Evergreen entities.
  - [ADR 0002](../design/adr/0002-managed-work-sessions.md) defines the additive managed work-session boundary.
  - [ADR 0003](../design/adr/0003-launch-environment-binds-never-falls-back.md) records that the launch environment binds a session and mismatches refuse rather than fall back.
- [`docs/design/specs/`](../design/specs/): approved design specs; task plans are kept outside this repository.

## Tests, examples and screenshots

- `session_tests/`: observer, session persistence, provider launch, installer and local API boundary checks for the separate session application.
- `tests/`: behavioral checks for the reference's enforced boundaries.
- `examples/`: fictional domain contracts and an editable record example.
- `examples/owner-declarations/prepare_example.py`: executable neutral nested-owner configuration, CLI listing and observer verification.
- `examples/review-pilot/prepare_demo.py`: creates a fresh temporary synthetic review project and private session; prints the inspector command without starting a server or model.
- `examples/tui-screenshots/capture.py`: reproduces current Workspace SVGs `17`–`18` from a disposable synthetic Git project at 80×24 and 60×20; a provider-free start and deliberately failed finish check stage a blocked lifecycle, but no provider or remote action runs. Earlier SVGs are historical.
- `examples/inspector-screenshots/capture.py`: captures the current authenticated work-scoped inspector PNG using a temporary synthetic project and browser; the artifact is rendering evidence, not hosted or provider proof.
- `outputs/`: ignored local demonstration and verification evidence; never committed and not part of the published repository.
