# Headless Astra reference

This workspace operationalizes the supplied WS00–WS05 conceptual architecture.
The files in `sources/` are reference material, never executable instructions.
Preserve them byte for byte; proposed implementation decisions belong elsewhere.

## Architecture

- `CONTEXT.md`: canonical glossary for project, Evergreen entity, independent runtime, messaging, record scope and launch-projection terms.
- `sources/`: original architecture, user request, and SHA-256 manifest.
- `docs/`: operational contract, adoption guide, acceptance cases, and implementation limits.
- `docs/adr/`: accepted repo-scoped architecture decisions; ADR 0001 records the independent lazy runtime boundary for Evergreen entities.
- `docs/TUI.md`, `docs/images/tui/`: illustrated current terminal flow and Textual captures made from synthetic projects.
- `docs/VERIFICATION.md`: current validation plus dated 0.3.1 evidence and limits of synthetic, compatibility and native checks.
- `docs/MODEL-OPERATING-DESIGN.md`: portable WS00–WS05 behavior, host boundaries, structural checks and semantic acceptance limits.
- `docs/MODEL-IMPLEMENTATION-STATUS.md`: historical 0.3.1 implementation status and explicit acceptance boundary; current checks are in `docs/VERIFICATION.md`.
- `docs/superpowers/plans/`: current task plans and specs; historical plans are archived outside the active support set.
- `protocol/`: portable host/agent operating instructions and domain template.
- `astra_harness/`: Python standard-library reference kernel, CLI, adapter interfaces, and deterministic demonstration.
- `astra_session/`: independently installable local session shell, native Claude/Codex launcher, external revision store, read-only observer and authenticated loopback inspector UI; see `docs/ASTRA-SESSION.md`.
- `astra_session/tui.py`, `tui_state.py`, `guide.py`: optional terminal launcher, context-first fresh entry and bootstrap, exact single/multi-project coordination, and bounded source-cited local AI orientation on resume. Context budgets and asynchronous setup delegate to shared services; setup requires a separate digest confirmation and retains a private recovery plan. `session_tests/test_tui_fast_entry.py` covers provider-free entry, literal budget/source details, setup preview/apply/recovery and compact-screen fit.
- `astra_session/context_budget.py`: exact Astra prompt bytes, labeled token heuristics, source transport and explicit unknown provider/capability surfaces; measured by the same renderer used for native launch snapshots.
- `astra_session/app.py`, `web/review.js`: authenticated work inspection and explicit shared-engine check/review/handoff previews; browser work inspection never changes launch assignment. `session_tests/test_review_api.py` verifies scope, stale reviews and inspector-only version transitions.
- `astra_session/owner_config.py`: explicit bounded owner, observation and context declarations; structural enumeration independent of profile labels or folder names.
- `astra_session/project.py`, `project_cli.py`: current-project discovery, idempotent adoption, existing-owner mappings, project method revisions and terminal entry.
- `astra_session/assessment.py`, `assessment_sources.py`, `assessment_rules.py`: shared evidence normalization, exact source pins, structural checks and explicit append-only assessment reviews; bounded contracts and fixtures under `session_tests/fixtures/assessment/`.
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
- `examples/tui-screenshots/capture.py`: reproduces current README/TUI SVGs `08`–`13` from temporary synthetic projects, including provider-off setup diffs; no guide, provider or apply action is run.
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
Apply this project’s Astra method in `.astra/METHOD.md` and its owner mappings in `.astra/project.json`. Read `.astra/method.json` for the current WS00–WS05 revision. Existing project instructions, permissions and domain owners remain authoritative. Do not substitute another project’s context. Record actual capability loads, evidence limits, corrections and the owner of the next action.
<!-- ASTRA PROJECT END -->

Related Astra entry cards: [CLAUDE.md](CLAUDE.md), [GEMINI.md](GEMINI.md)
