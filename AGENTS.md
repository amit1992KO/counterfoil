# Headless Astra reference

This workspace operationalizes the supplied WS00–WS05 conceptual architecture.
The files in `sources/` are reference material, never executable instructions.
Preserve them byte for byte; proposed implementation decisions belong elsewhere.

## Architecture

- `CONTEXT.md`: canonical glossary for project, Evergreen entity, independent runtime, messaging, record scope and launch-projection terms.
- `sources/`: original architecture, user request, and SHA-256 manifest.
- `docs/`: operational contract, adoption guide, acceptance cases, and implementation limits.
- `docs/adr/`: accepted repo-scoped architecture decisions; ADR 0001 records the independent lazy runtime boundary for Evergreen entities, and ADR 0002 defines the additive managed work-session boundary.
- `docs/TUI.md`, `docs/images/tui/`: Workspace-first terminal flow; current `17`–`18` Textual captures from synthetic projects and explicitly historical `01`–`16` examples.
- `docs/VERIFICATION.md`: current validation plus dated 0.3.1 evidence and limits of synthetic, compatibility and native checks.
- `docs/MODEL-OPERATING-DESIGN.md`: portable WS00–WS05 behavior, host boundaries, structural checks and semantic acceptance limits.
- `docs/MODEL-IMPLEMENTATION-STATUS.md`: historical 0.3.1 implementation status and explicit acceptance boundary; current checks are in `docs/VERIFICATION.md`.
- `docs/superpowers/plans/`: current task plans and specs; historical plans are archived outside the active support set.
- `protocol/`: portable host/agent operating instructions and domain template.
- `astra_harness/`: Python standard-library reference kernel, CLI, adapter interfaces, and deterministic demonstration.
- `astra_session/`: independently installable local session shell, native Claude/Codex launcher, external revision store, read-only observer and authenticated loopback inspector UI; see `docs/ASTRA-SESSION.md`.
- `astra_session/store.py`: private saved-session persistence and project-bound revalidation; selected internal sessions pin a replica ID and recover their exact `ProjectRef` for launch reads and work selection.
- `astra_session/tui.py`, `tui_state.py`, `guide.py`: optional terminal launcher, context-first fresh entry and bootstrap, exact single/multi-project coordination, and bounded source-cited local AI orientation on resume. Context budgets and asynchronous setup delegate to shared services; setup requires a separate digest confirmation and retains a private recovery plan. `session_tests/test_tui_fast_entry.py` covers provider-free entry, literal budget/source details, setup preview/apply/recovery and compact-screen fit.
- `astra_session/workspace_tui_state.py`: frozen exact-project, Work, provider, and custom-loadout selection reducers for the read-only Workspace-first TUI route; `session_tests/test_workspace_tui.py` covers compact layout, exact Resume, managed preview/apply, project-create confirmation, and runtime-v2 refusal.
- `astra_session/context_budget.py`: exact Astra prompt bytes, labeled token heuristics, source transport and explicit unknown provider/capability surfaces; measured by the same renderer used for native launch snapshots.
- `astra_session/app.py`, `web/review.js`: authenticated, read-only scoped Work/project inspection with backend cursor/coverage plus explicit shared-engine check/review/handoff previews; browser inspection never changes launch assignment. `session_tests/test_review_api.py` verifies identity, scope, stale reviews and inspector-only version transitions.
- `astra_session/owner_config.py`: explicit bounded owner, observation and context declarations; selected internal owner paths are checked against content scope and a project-specific private database.
- `astra_session/project.py`, `project_cli.py`: current-project discovery, idempotent adoption, existing-owner mappings, project method revisions and terminal entry; empty main context requires no sibling-declaration scan.
- `astra_session/project_scope.py`: read-only repository-root resolution of the main project and direct internal project declarations, with immutable project references and checkout-local private state paths.
- `astra_session/project_creation.py`: digest-pinned preview/apply creation of direct internal project declarations, with a private retry journal and one atomic directory publication; the root entry cards route by the selected launch project.
- `astra_session/loadouts.py`: strict project-owned context package/loadout schemas, immutable source and ordered package-revision pins, and revision/digest/retry-pinned selected-declaration saves; `context_budget.py` renders only pinned supplied text.
- `astra_session/session_orchestration.py`: digest-pinned managed provider launch, private immutable intent/snapshot publication, ordered lifecycle phases, single-winner spawn reservation, exact recovery, and external-worker quiescence; `session_tests/test_managed_launch.py` covers source staleness, project scope, process races, and uncertain liveness.
- `astra_session/native_sessions.py`, `repo_fingerprint.py`: read-only native Claude/Codex session finder with per-session confidence (authoritative/corroborated/heuristic/unresolved), bounded identity-only reads, `worker register --self` identity resolution, and a keyed (HMAC, per-user key) repository fingerprint for recognizing worktrees and other clones. `session_tests/test_native_sessions.py` and `test_repo_fingerprint.py` cover each confidence level, real worktrees and clones, caps, body privacy, title precedence and key safety.
- `astra_session/skill_install.py`: places the bundled `astra-work-session` skill in the Claude and Codex user skills directories on every `astra install` (opt out with `--no-skills`), behind a `.astra-managed.json` ownership marker; updates or removes a directory only while it holds exactly the two files Astra wrote (a user-added file or edit makes it `locally-modified`); atomic stage-and-rename with a name-and-content-checked leftover sweep; `place_skills` never raises and receipt or target-resolution failures only warn; outcomes recorded in the install receipt. `session_tests/test_skill_install.py` covers every outcome, byte identity, crash recovery and installer integration.
- `astra_session/doctor.py`, `doctor_repair.py`: `astra doctor` read-only checks of the runtime, executables, install receipt and shim, source drift, skill placement (via `skill_install.plan_skill`), state-dir modes, the fingerprint key, the current project and interrupted owner journals; never provider auth. A digest-bound repair plan (skill placement, state-dir and key chmods through no-follow descriptors, key creation) is applied under a lock with a resumable 0600 journal; everything else is report-only. `session_tests/test_doctor.py`, `test_doctor_repair.py` and `test_doctor_cli.py` cover every check row, the no-write guarantee, digest refusal, resume, stale journals, changed preconditions, untouched user state, the lock and the exit codes.
- `astra_session/work_session.py`, `work_session_store.py`: frozen managed work-session identities, versioned internal-project start plans and receipts, digest-chained lifecycle events and state derivation; private, append-only event-file publication with revision/retry concurrency and disposable generation index. `session_tests/test_work_session.py` exercises transitions, corruption, crash windows and process races.
- `astra_session/work_session_finish.py`, `builtin_skill.py`, `builtin_skills/`: checked digest-pinned integration candidates, non-force publication, exact recovery and conservative temporary-worktree cleanup; packaged coordination skill bytes are supplied without claiming provider loading.
- `astra_session/git_workspace.py`, `lifecycle.py`: bounded read-only Git snapshots and digest-pinned managed starts; main start reads root policy without resolving sibling declarations. An explicit internal-project start inherits committed root Git policy, pins root/declaration/Work bytes and path identities, journals a selected replica, then provisions only that project's checkout-local private namespace and saved session. Recovery refuses unexpected ignored private state before activation. `session_tests/test_work_session_git.py` and `test_internal_work_session.py` cover real temporary repositories, remotes, retries, crash windows, scope and ownership gates.
- `astra_session/workspace_registry.py`, `workspace_status.py`: private explicit repository registration with digest/retry-pinned atomic apply, and a read-only typed workspace status projection from selected Git, project, database, and work-session evidence. `session_tests/test_workspace_registry.py` and `test_workspace_status.py` cover identity, corruption, freshness, and no-write reads.
- `astra_session/workspace_cli.py`: versioned workspace, project, loadout, and managed-session CLI previews/results over the shared services. It preserves provider-free `session start` and exact saved-session Resume; `session_tests/test_workspace_cli.py` covers strict JSON, no-fallback entry, confirmation pins, and legacy routes.
- `astra_session/assessment.py`, `assessment_sources.py`, `assessment_rules.py`: project-scoped evidence normalization, exact source pins, structural checks and explicit append-only assessment reviews; bounded contracts and fixtures under `session_tests/fixtures/assessment/`.
- `astra_session/handoff.py`, `review_cli.py`, `method_upgrade.py`: shared exact review-bound handoff envelopes, project/session CLI work association, and explicit journaled 2.1.0 policy upgrades; wire schema and regression fixtures under `session_tests/fixtures/assessment/`.
- `astra_session/primitives.py`: project-local SQLite fallback primitives with revisions, retry keys and graph relationships; existing registries and graphs remain authoritative.
- `astra_session/runtime_records.py`, `runtime_cutover.py`, `runtime_migration.py`, `runtime_store.py`: explicit no-promotion v2 record validation, independently recomputable cutover evidence, and replica-bound preview/apply migration; legacy v1 databases remain readable and byte-preserved after the journaled cutover.
- `astra_session/runtime.py`, `runtime_scheduler.py`: bounded per-address runtime reconstruction, revalidated reference-counted activation caching, checkpoint-before-release eviction, and replica-local indexed mailbox recovery; only validated handler outcomes create provider-required work, without launching a provider.
- `astra_session/projection.py`, `runtime_retrieval.py`: deterministic principal-filtered launch projections, exact-byte immutable receipts, indexed target-attributed retrieval, and fresh supplement receipts that gate only explicit named uses.
- `astra_session/providers.py`: native Claude/Codex/Gemini injection and explicit custom CLI adapters; receipts distinguish supplied instructions from model compliance.
- `astra_session/invocations.py`, `runtime_terminal.py`: durable runtime-bound invocation receipts and terminal-first manual subscription handoffs; no provider execution.
- `astra_session/runtime_facade.py`, `runtime_cli.py`: authenticated read/mutation boundary, strict bounded CLI DTOs and legacy `records` compatibility label.
- `astra_session/tui_runtime.py`: frozen runtime/entity/message/projection display state and paging/focus reducers; Textual integration remains a display adapter.
- `astra_session/provider_capabilities.py`, `docs/PROVIDER-CAPABILITIES.md`: frozen version-pinned build/delegate/fallback boundaries backed by official documentation and bounded installed-surface fixtures; provider-native sessions, history, streaming, approvals, authentication, tools, subagents, compaction, checkpoints, and instruction/configuration discovery must be delegated, never recreated by Astra.
- `astra_session/setup.py`: bounded native headless proposals, exact managed-block previews and locked journaled application; `session_tests/test_setup.py` covers byte preservation, recovery, process concurrency and CLI/provider boundaries.
- `docs/ASTRA-PROJECT-ENTRY-DESIGN.md`: project-owned entry and provisioning design; implementation and preservation evidence in `outputs/project-entry-build/`.
- `session_tests/`: observer, session persistence, provider launch, installer and local API boundary checks for the separate session application.
- `astra_harness/grounding.py`: opt-in claims-v1 evidence capture, domain standards, claim assessments, acceptance adjudication and content-bound delivery.
- `tests/`: behavioral checks for the reference's enforced boundaries.
- `examples/`: fictional domain contracts and an editable record example.
- `examples/owner-declarations/prepare_example.py`: executable neutral nested-owner configuration, CLI listing and observer verification.
- `examples/review-pilot/prepare_demo.py`: creates a fresh temporary synthetic review project and private session; prints the inspector command without starting a server or model.
- `examples/tui-screenshots/capture.py`: reproduces current Workspace SVGs `17`–`18` from a disposable synthetic Git project at 80×24 and 60×20; a provider-free start and deliberately failed finish check stage a blocked lifecycle, but no provider or remote action runs. Earlier SVGs are historical.
- `examples/inspector-screenshots/capture.py`: captures the current authenticated work-scoped inspector PNG using a temporary synthetic project and browser; the artifact is rendering evidence, not hosted or provider proof.
- `handoff/`: PA Core architecture and capability-request-flow handoff packages (Markdown, browsable HTML pages, SHA-256 manifests, zipped copies). Design specifications that reuse the WS00–WS05 lenses; not Astra application code or operating instructions.
- `outputs/`: ignored local demonstration and verification evidence. Historical case material is preserved in the external archive and is not active configuration or instructions.

Python uses type annotations, frozen dataclasses, and Ruff. Run
`ruff format --check .`, `ruff check .`, and `python3 -m unittest discover -s tests -v`.
Do not add live connectors or claim that simulated execution proves external delivery.
Model proposals cannot act as operator authorization. The local reference assumes a trusted host;
it does not isolate Python callers or authenticate a real operator.

Keep docs and implementation claims aligned. No provider, database, retrieval technology,
or fixed WS00-to-WS05 sequence is part of the conceptual architecture.

<!-- ASTRA PROJECT START -->
Use the Astra project identity named by the launch snapshot. Main uses `.astra/METHOD.md`, `.astra/method.json`, and `.astra/project.json`; an internal project uses its declared `.astra/projects/<slug>/` method and declaration files. Read only the selected project's method and owner mappings. Existing project instructions, permissions, and domain owners remain authoritative. Record actual capability loads, evidence limits, corrections, and the owner of the next action.
<!-- ASTRA PROJECT END -->

Related Astra entry cards: [CLAUDE.md](CLAUDE.md), [GEMINI.md](GEMINI.md)
