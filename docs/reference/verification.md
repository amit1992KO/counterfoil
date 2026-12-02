# Verification

This page shows how to verify a Counterfoil checkout and what the project's CI covers. It also keeps a dated evidence log of the validation runs recorded for earlier releases. The page separates reproducible structural checks from synthetic exercises and from optional native or external acceptance. For what passing checks do not prove, see [What Counterfoil proves, and what it does not](../concepts/limits.md).

## How to verify

Run these commands from the repository root. They are the same four checks CI runs.

```sh
python3 -m pip install 'textual>=8,<9' pytest ruff
ruff format --check . && ruff check .
python3 -m unittest discover -s tests      # reference-kernel tests, under a second
python3 -m pytest session_tests -q         # session tests, about 15 minutes
```

Python 3.11+ and SQLite are runtime requirements. Ruff and Biome are development tools. To check the inspector's JavaScript, also run `biome check counterfoil_session/web/*.js`. Run the session tests with pytest: `session_tests/conftest.py` isolates the suite from a live Counterfoil session and from real provider CLIs.

The inspector tests need permission to bind a loopback socket. A sandboxed run that cannot bind `127.0.0.1` fails them.

Source materials in `sources/` stay immutable. Historical case artifacts and prior plans are archived outside the active support set. They are not live connector proof and not prerequisites for using the application.

## What CI covers

The workflow `.github/workflows/ci.yml` runs on every push to `main`, every pull request and manual dispatch. It installs `textual`, `pytest` and `ruff==0.15.4`, then runs the format check, the lint check, the kernel tests and the session tests. It runs the matrix on macOS with Python 3.11 and Python 3.14.

macOS is the exercised development host. Linux is not yet verified. CI does not run Biome, the offline examples or a real provider CLI.

## What the test suites cover

The session suite covers project separation, owner and path admission, malformed and mixed coverage, conditional checks, source freshness, review identity, evidence closure, exact handoffs, method recovery, native association fixtures and authenticated inspector routes. The reference suite covers declared record gates and `claims-v1` capture and content rules. A passing suite shows that the asserted cases hold.

## Synthetic and compatibility checks

The [offline examples](../../examples/README.md) create temporary unrelated project layouts. The owner helper checks CLI listing, observer projection and declared context. The review helper prepares intentionally flawed synthetic comparisons without starting a model or server. The complete command walkthrough saves a scoped review, then packs and verifies a handoff. These checks establish local behavior with supplied data. They do not measure model obedience.

An earlier read-only compatibility check retained 56 listed work items with four explicit unsupported inputs, 11 owner mappings, nine lanes and all six workstreams. All 430 checked project and configuration hashes and 11 immutable-source hashes were unchanged, and missing-source errors remained. That proves preservation and bounded compatibility for that run. It does not establish complete source coverage or current external connector health. Private paths, identifiers and case payloads are absent from portable guidance on purpose.

## Native and external acceptance

Provider fixtures verify arguments, identity scope and supplied prompt content. Native CLI installation, authentication, instruction discovery, visible-log format and model behavior must be evaluated in the selected host. This page claims no fresh native model activation or live connector check. Gemini and custom log schemas remain unsupported.

A retained remote-verification assertion is dated evidence, never a fresh remote check. Execution, capture, remote verification and artifact acceptance remain distinct. Meaningful acceptance examines the actual output, source relevance, missing evidence, source-change recovery and whether another session can continue within the handed-off limits. Use the [conformance cases](conformance.md) to design that task-specific review.

## Evidence log

Dated records of validation runs, newest first. File counts and test counts describe the revision of that date, not today's tree. Each entry carries its own scope limits.

### 2026-10-07 — Audit repair

This source package repaired evidence admission, managed-launch identity and recovery, saved-authority runtime composition and selected-project UI behavior. It did not change the application or method version. It claimed no installed activation, real provider behavior, downstream remote acceptance, external delivery or semantic purpose achievement. The source architecture stayed provider-neutral, and no fixed WS00–WS05 sequence was introduced.

Focused package receipts (local files under the ignored `outputs/` directory, not published) record the following.

- A: 146 assessment, native, entry, project-isolation and review tests.
- B: 172 distinct journal, managed, session, Git and internal tests.
- C: 165 runtime service tests.
- D: selected-project, guide and UI regressions.

The follow-up G repairs fixed unconditional guide group cleanup, added exact runtime-TUI and terminal-open composition, inherited correlation, responsive first mount and captured graph joins. The coordinator's final assembled session and application suite passed **1,274 tests in 983.116 seconds**. Independent E and F reviews accepted the final local source boundaries. The focused counts overlap, so they are not summed into that suite count.

| Mechanical comparison | Before | Local repair | Limit |
|---|---:|---:|---|
| One-row projection page, 1,000 input records | 1,001 Python input rows | 2 | Indexed SQL count and legacy receipt JSON parsing still scale; native SQLite allocation is not measured by Python tracemalloc |
| Journal append/retry, 100 retained sessions | 1,011 numbered event files | 11 | Complete selected chain remains checked; damaged metadata rebuilds all retained authoritative history |
| Scoped status, ten unrelated registered repositories | 11 repository identity reads | 1 | Selected-project state and bounded shared lifecycle metadata are still validated |

The same deciding boundaries stayed tested: transitive mandatory hashes, excluded-owner coverage and qualified review, exact ProjectRef and private state, unchanged grants, source and launch freshness, uncertain process state, expired-lease rollback and exact recovery. The improvements are synthetic operation-count and materialization observations. They are not production latency, cost or business-success claims.

The coordinator's final source check matched **10/10 original source hashes** with no source-file diff. **62 reference-kernel tests** and **7 JavaScript tests** passed. Whole-tree Ruff format (**145 files**), Ruff lint, Biome (**3 web files**) and diff whitespace checks passed. Earlier A–D integration fixture failures remain in their diagnostic logs and were superseded by the final assembled suite. The mocked and synthetic acceptance fixtures need no provider or real terminal.

The historical screenshots stayed historical. The synthetic 17–18 captures were regenerated at 80×24 and 60×20 and visually inspected. The capture helper now awaits actual initial worker completion and keeps its readiness assertions; visible cache age can vary. These captures do not prove an installed UI or provider execution. Downstream packages carry their own source, test and activation limits and are not added to Counterfoil's application test count.

### 2026-09-24 — 0.8.0 integration

Application metadata and `python3 -m counterfoil_session --version` reported 0.8.0. The project method stayed 2.1.0, and the saved-session, managed-lifecycle, loadout and workstream wire labels kept their own `-v1` pins. The new Workspace first screen is read-only. Exact managed New/Custom start is separate from the older provider-free saved-session Resume path. The authenticated inspector has independent Work and project-overview pages with server cursors, source pins, omissions and explicit capture and owner coverage. A page's `complete` means the captured bounded set is exhausted, not that the entire project was discovered. A displayed source is not provider-loaded evidence.

For this documentation and capture pass, two focused Textual regressions passed: exact saved-ID Resume from Workspace, and 60×20 preview digest and action visibility. Ruff format and lint passed for the changed capture script and version module, and `git diff --check` passed. The capture script generated `17-work-session-start.svg` at 80×24 from a real managed preview without a provider. It generated `18-work-session-finish-blocked.svg` at 60×20 after a deliberately failing configured Git check and an explicitly staged valid blocked-checks lifecycle event. Both rendered PNG thumbnails were visually inspected for readable project identity, readiness and digest, blocked count, action hints and unknown provider health. Two independent script runs produced byte-identical SVGs. The SVG normalizer replaces variable IDs, paths, times and digest text with fixed synthetic placeholders, so the screenshots are display evidence, not original receipt artifacts. The [synthetic inspector PNG](../images/inspector/01-work-scoped-inspector.png) is likewise an authenticated local browser rendering of exact selected Work and scoped workstream counts. It is not proof of provider behavior, remote publication, semantic acceptance or hosted behavior.

Release-candidate gates on the integrated issue worktree passed:

- `ruff format --check .` (129 files) and `ruff check .`.
- `biome check counterfoil_session/web/*.js` (three files) and seven JavaScript workstream tests.
- **971 session and application tests** (692.7 seconds) and **62 reference-kernel tests**.
- `git diff --exit-code -- sources/`.

The full session run emitted non-failing SQLite ResourceWarnings and Textual slow-task diagnostics. A Bandit medium and high scan of the changed auth, finish, launch, status and capture surfaces found no medium or high findings after the capture script was constrained to fixed loopback HTTP.

Installation into a temporary prefix reported Counterfoil 0.8.0. Its executable returned `Counterfoil 0.8.0` and listed a pre-0.8.0 saved session by its exact ID without migration. Provider-free real-Git tests exercised local-only finish and two sequential work sessions against a disposable bare remote. The second remote `main` commit was the checked descendant of the first, and stale finish intent was refused. With `COUNTERFOIL_WORK_SESSION_WRITES=disabled`, three start, launch, finish and recovery regressions refused managed mutation, a separate cleanup-apply rehearsal refused before removing the finished checkout, and 28 workspace and scoped-inspector read tests still passed. The switch was tested with the new compatible 0.8.0 reader, not an old binary. These are local synthetic proofs. They do not establish live provider compliance, production remote credentials or publication, or hosted behavior.

Neither the TUI nor the inspector images prove provider execution or compliance, remote credentials or publication, semantic acceptance, Orca terminal layout or hosted behavior. The `18` image is a synthetic Workspace status row. It is not a TUI finish form, and it does not show that every failed finish preview persists a blocker. The 2026-09-21 entry for 0.7.0, below, covers the earlier setup and context flow. A post-merge main-branch smoke run remains a separate release check.

### 2026-09-21 — 0.7.0 context-budget and setup checks

Task 4 first observed five failing Textual interaction tests for absent setup routes and budget presentation. Follow-up regressions observed navigation away during apply and a private plan directory symlink escape before their fixes. The final local checkout passed Ruff formatting and linting across 62 Python files, **60 reference-kernel tests** and **293 session and application tests**. The session tests include exact prompt byte, heuristic and transport checks, proposal schema, captured source pins, fixed native runner boundaries, stale, concurrent and crash recovery, and the 17 fast-entry and TUI tests. Native runner tests use fixture executables, so this is not live model proof.

TUI checks exercised `/context` and provider summaries, explicit unknown capability and window state, opening `/setup` without writes or provider calls, provider-off preview, scrollable diffs, asynchronous generation, session-bound late results, separate digest confirmation, private recovery-copy admission, retained exact CLI recovery commands and held navigation during apply. The interaction cases cover 60×20, 80×24 and wide layouts. Review regressions additionally cover reopening a retained recovery plan while its real pending journal blocks project loading, refusing a rebound saved session, synchronizing the visible ledger with generation's snapshot and restoring visible compact detail focus after cancellation.

The six `08`–`13` SVGs are deterministic temporary-project captures. The new `12-context-budget.svg` and `13-headless-setup.svg` were rendered to PNG and visually inspected at 112×28 and 60×20 cells. Ledger, unknown states, list/detail layout, exact diff and action hints stayed readable, and longer hashes and details scroll. Independent runs reproduced both new SVGs byte for byte. The provider is `off`, and the screenshots call no guide, native model or apply action. This is synthetic Textual evidence. It is not an installed release, an Orca terminal, provider compliance, whole-context telemetry, semantic setup approval or an external delivery result.

### 2026-09-21 — 0.6.0 fast-entry and documentation checks

The local 0.6.0 checkout passed `ruff format --check .` (58 files) and `ruff check .`. The reference-kernel suite passed **60 tests**, and the session and application suite passed **238 tests**. The session tests include the lifecycle checks for fresh `counterfoil new` IDs, bootstrap default and explicit destinations, refusal of existing and symlink-swapped targets, session-root symlink refusal, stable no-follow context reads, and literal `context --json` metadata. Textual checks cover bonded launcher **n**, home **Ctrl+N** and `/new`, literal input isolation, launcher **b**, recovery messaging after adoption succeeds but session creation fails, `/context` search, detail and refresh, and 60×20, 80×24 and wide layout behavior. Existing `open`, exact `resume`, `--plain`, and provider-launch and attachment checks stay in the same session suite.

The SVGs `08-bonded-launcher.svg`, `09-fresh-session-home.svg`, `10-project-context.svg` and `11-bootstrap-project.svg` were generated by the capture script from a temporary synthetic adopted project and private state. PNG renders of all four were visually inspected. The launcher new and bootstrap keys, the fresh prepared no-provider receipt, the context list and detail, and the bootstrap fields are readable. The script does not call the guide or a provider. This is local synthetic UI evidence only. It is not proof of an Orca-rendered terminal, a live provider, instruction receipt or compliance, user-project adoption, or external delivery. The retained `01`–`07` SVGs are 0.5.0 examples, not 0.6.0 screenshots.

### 2026-09-20 — 0.5.0 minimal TUI checks

The redesigned TUI uses a compact keyboard session picker and a prompt-first work view. The 220 session and application tests and 60 reference-kernel tests passed, as did `ruff format --check .` and `ruff check .`. Textual interaction checks exercised exact resume, fresh single and multi-project creation, explicit child switching, work highlighting versus assignment, provider suspend and restore, typing without shortcut collisions, and visible prompt and assignment at 60×20 and 80×24 terminal cells. The session filter and coordination-child suppression were checked in the picker. These are local interaction checks. They do not establish how a particular Orca build renders the terminal.

The [TUI guide](../guide/tui.md) contains seven SVG captures from the running Textual app using temporary synthetic projects. Their `demo` answer is deterministic fixture text, not a live model response. The capture script neither reads user session state nor starts a provider. Visual review found and corrected a Rich markup issue that hid bracketed source IDs, so dynamic project and model text now renders literally. The local evidence view shows structural findings, assessment freshness, review state and limits.

### 2026-09-19 — 0.4.0 TUI checks

The AI-first TUI branch passed `ruff format --check .`, `ruff check .`, 218 session and application tests, and 60 reference-kernel tests. Textual interaction checks covered exact session resume, multi-project creation and active-child switching. The guide checks used mocked Claude and Codex invocations and rejected an invented source citation. A separate isolated smoke test received a real source-cited response from the Codex CLI using a temporary synthetic project. The local Claude CLI reported that it was not logged in. These checks verified no Orca-rendered terminal, installed binary or actual external delivery. Bandit found no medium or high severity issues in the three new runtime modules. Its two low severity subprocess findings describe the deliberate native CLI invocation, which uses an argument vector without a shell and a 90-second timeout.

The merged user-level 0.4.0 installation was separately verified against clean commit `c1169e0`. This does not establish how any existing Orca terminal resolves its PATH.

### 2026-09-19 — 0.3.7 checks

The 0.3.7 branch plus the purpose-isolation fix passed `ruff format --check .`, `ruff check .`, 204 session and application tests and 60 reference-kernel tests. The session tests ran with permission to bind the loopback inspector. A separate sandboxed attempt could not bind `127.0.0.1`. The regression test first failed because a bare project entry reused a saved session with an unrelated purpose, then passed after purpose became part of the session reuse condition. These checks do not validate the truth of project records, a provider's behavior or an Orca app update.

### 2026-09-07 — 0.3.1 checks

The 0.3.1 runtime revision passed **182 session and application tests** in 30.557 seconds. The unchanged reference kernel passed **60 tests**. Ruff checks covered 45 files. Both revisions predate publication and are condensed into the first public commit, `8d6da04`. These are supplied results from that date, and this page did not rerun the full suites.
