# Verification

## Current 0.5.0 minimal TUI checks — 2026-09-20

The redesigned TUI uses a compact keyboard session picker and a prompt-first work view.
The 220 session/application tests and 60 reference-kernel tests passed; `ruff format
--check .` and `ruff check .` passed. Textual interaction checks exercised exact resume,
fresh single and multi-project creation, explicit child switching, work highlighting
versus assignment, provider suspend/restore, typing without shortcut collisions, and
visible prompt/assignment at 60×20 and 80×24 terminal cells. The session filter and
coordination-child suppression were checked in the picker. These are local interaction
checks; they do not establish how a particular Orca build renders the terminal.

The [TUI guide](TUI.md) contains seven SVG captures from the running Textual app using
temporary synthetic projects. Their `demo` answer is deterministic fixture text, not a
live model response. The capture script neither reads user session state nor starts a
provider. Visual review found and corrected a Rich markup issue that hid bracketed
source IDs; dynamic project and model text now renders literally. The local evidence
view shows structural findings, assessment freshness, review state, and limits.

## 0.4.0 TUI checks — 2026-09-19

The AI-first TUI branch passed `ruff format --check .`, `ruff check .`, 218
session/application tests, and 60 reference-kernel tests. Textual interaction checks covered exact session resume, multi-project
creation and active-child switching. The guide checks used mocked Claude and Codex
invocations and rejected an invented source citation. A separate isolated smoke test
received a real source-cited response from the Codex CLI using a temporary synthetic
project; the local Claude CLI reported that it was not logged in. No Orca-rendered
terminal, installed binary, or actual external delivery was verified by these checks.
Bandit found no medium or high severity issues in the three new runtime modules; its two
low severity subprocess findings describe the deliberate native CLI invocation, which uses
an argument vector without a shell and a 90-second timeout.

The merged user-level 0.4.0 installation was separately verified against clean commit
`9127a87`; this does not establish how any existing Orca terminal resolves its PATH.

## Earlier 0.3.7 checks — 2026-09-19

The 0.3.7 branch plus the purpose-isolation fix passed `ruff format --check .`,
`ruff check .`, 204 session/application tests and 60 reference-kernel tests.
The session tests ran with permission to bind the loopback inspector; a separate
sandboxed attempt could not bind `127.0.0.1`. The regression test first failed
because a bare project entry reused a saved session with an unrelated purpose,
then passed after purpose became part of the session reuse condition.
These checks do not validate the truth of project records, a provider's behavior,
or an Orca app update.

## Earlier 0.3.1 checks — 2026-09-07

This document distinguishes reproducible structural checks from synthetic exercises and
optional native or external acceptance. Source materials remain immutable. Historical case
artifacts and prior plans are archived outside the active support set; they are not live
connector proof or prerequisites for using the application.

## Recorded structural validation

On 2026-09-07, the runtime revision `d8a0766` passed **182 session/application tests** in
30.557 seconds. The unchanged reference kernel passed **60 tests** at `d625cf8`.
The runtime validation included Ruff checks over 45 files. These are dated supplied
validation results, not a claim that this documentation edit reran the full suites.

Reproduce the checks from the repository root with the relevant development tools:

```sh
python3 -m unittest discover -s session_tests -v
python3 -m unittest discover -s tests -v
ruff format --check astra_session session_tests astra_harness tests examples
ruff check astra_session session_tests astra_harness tests examples
biome check astra_session/web/*.js
```

Python 3.11+ and SQLite are runtime requirements. Ruff and Biome are development tools.
Inspector tests require permission to bind a loopback socket. Test counts describe this
revision and should be refreshed when code changes.

The session suite covers project separation, owner/path admission, malformed and mixed
coverage, conditional checks, source freshness, review identity, evidence closure, exact
handoffs, method recovery, native association fixtures and authenticated inspector routes.
The reference suite covers declared record gates and claims-v1 capture/content rules.
Tests establish the cases asserted, not universal correctness or semantic competence.

## Synthetic and compatibility checks

The [offline examples](../examples/README.md) create temporary unrelated project layouts.
The owner helper checks CLI listing, observer projection and declared context. The review
helper prepares intentionally flawed synthetic comparisons without starting a model/server.
The complete command walkthrough saves a scoped review, packs and verifies a handoff.
These checks establish local behavior with supplied data; they do not measure model obedience.

A separate dated read-only compatibility check retained 56 listed work items with four
explicit unsupported inputs, 11 owner mappings, nine lanes and all six workstreams.
All 430 checked project/configuration hashes and 11 immutable-source hashes were unchanged.
Missing-source errors remained. This proves preservation and bounded compatibility for that
run; it does not establish complete source coverage or current external connector health.
Private paths, identifiers and case payloads are intentionally absent from portable guidance.

## Native and external acceptance

Provider fixtures verify arguments, identity scope and supplied prompt content. Actual native
CLI installation, authentication, instruction discovery, visible-log format and model behavior
must be evaluated in the selected host. This release record does not claim a fresh native model
activation or live connector check. Gemini/custom log schemas remain unsupported.

A retained remote-verification assertion is dated evidence, never a fresh remote check.
Execution, capture, remote verification and artifact acceptance remain distinct. Meaningful
acceptance examines the actual output, source relevance, missing evidence, source-change
recovery and whether another session can continue within the handed-off limits. Use the
[conformance cases](CONFORMANCE.md) to design that task-specific review.
