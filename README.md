# Astra

Astra 0.4.0 is a local terminal application for project-owned AI work. It preserves
work identity, evidence versions, explicit review decisions and bounded handoffs across
sessions. Each project owns its method and records. The shared application supplies
instructions to native providers and shows the evidence available to the local host.

The repository is [astra-cli](https://github.com/example-org/example-repo). It also contains a
separate reference kernel for experimenting with stronger record and use contracts.
Neither component establishes model compliance or the truth of a domain judgment.

## Install and enter a project

Use Python 3.11+ with SQLite on a POSIX host. macOS is the exercised development host;
Windows support is not established. From this repository root:

```sh
python3 -m astra_session.install
python3 -m pip install 'textual>=8,<9'
export PATH="$HOME/.local/bin:$PATH"
astra doctor
```

The installer copies the application into `~/.local/share/astra/app` and creates
`~/.local/bin/astra`. Use `--prefix DIRECTORY` for another installation root. Reinstalling
updates the application; each project's method stays independently pinned. New adoption
uses method 2.1.0. Schema names such as `astra-owners-v1` identify formats, not releases.

From the project you want to adopt:

```sh
astra init .
astra
```

First adoption creates `.astra/` configuration and missing SQLite primitives, and appends
managed entry blocks to `AGENTS.md`, `CLAUDE.md` and `GEMINI.md`. Existing instruction text
is preserved. Declare existing owners before adoption with `astra init . --owners FILE`;
see [adoption and owner configuration](docs/ADOPTION.md). Folder names never select owners
or domain rules. An existing legacy database requires explicit owner bindings.

Bare `astra` opens an AI-first terminal session chooser on an interactive terminal. Choose
an exact saved session, or create a new single-project or multi-project session. The AI
guide summarizes the active project's structural state with source IDs and visible limits;
its suggested actions require a separate user action. The multi-project view keeps each
project's method, work, and evidence separate. Use `astra --plain` for the line-oriented
shell, where you can type `claude`, `codex` or `gemini`. Direct terminal entry also works:

```sh
astra claude
astra codex
astra gemini
```

Install and authenticate the chosen native CLI separately. Native accounts, tools and
permissions remain native. Astra records supplied instructions and launch identity;
that receipt does not prove the model read or followed the method.

Inside tmux, use the same `astra` command. To open a tmux session from a regular terminal,
use `astra open . --terminal tmux`. Other adapters and explicit observation entry are in
the [session guide](docs/ASTRA-SESSION.md).

## Inspect, check, review and continue

```sh
astra work list --json
astra sessions
astra inspect SESSION_ID
```

Replace `SESSION_ID` with a listed session. The authenticated loopback inspector shows
work, source versions, visible events and saved reviews. Viewing work does not assign it
to the next model launch. `astra work select REF` explicitly sets that assignment.

`work select`, `check`, `review` and `handoff` act on the session named by `--session` or
`ASTRA_SESSION_ID`; with several sessions bound to one project and neither supplied, they
refuse and list the candidates rather than choosing. A worker started outside Astra — a
multiplexer pane, a headless run — is bound with `astra worker register`, which records its
own provider session ID, vehicle, lane and role and links its native log by that ID.

Checks run on request. Reviews name the reviewer, rationale and exact assessment digest.
Handoffs require a current saved accepted or qualified review, preserve mandatory evidence
and refuse overflow. Source or method changes make earlier assessments stale. A review
asserts a decision; it does not grant external action authority.

For a complete offline check/review/handoff sequence in a fresh project, follow the
[runnable examples](examples/README.md). Two helpers create only temporary synthetic data:

```sh
python3 examples/owner-declarations/prepare_example.py
python3 examples/review-pilot/prepare_demo.py
```

The first verifies nested owner declarations, observation and context. The second prints
an inspector command for a synthetic project with intentionally questionable comparisons.
Neither starts a model or server. JSON work-list stdout remains an array; partial owner
coverage is reported on stderr and in the inspector. An empty or bounded list is not a
claim of complete project knowledge.

## Six concurrent responsibilities

| Workstream | What it keeps visible |
|---|---|
| WS00 — Information | Identity, provenance, versions and the distinction between assertion and observation |
| WS01 — Work | Outcome, acceptance, ownership and unresolved obligations |
| WS02 — Inquiry | Questions, alternatives, evidence and the limits of a conclusion |
| WS03 — Change | Dated comparisons, source changes and the basis for revising an interpretation |
| WS04 — Continuity | Dependencies, freshness, exact handoffs and material omissions |
| WS05 — Learning | Candidates, review, scope, corrections and evidence from reuse |

These are lenses on shared work. There is no fixed six-stage workflow or requirement for
six agents. The [operating design](docs/MODEL-OPERATING-DESIGN.md) explains what the
application can record and check for each responsibility.

## Ownership and limits

`.astra/project.json` owns project identity, bindings and pinned method version;
`.astra/method.json` and `.astra/METHOD.md` hold its method. Fallback records and separate
assessment/review receipts live in `.astra/state/work.db`. Declared external owners retain
their own write workflows. Session metadata and inspector credentials live separately in
`~/.local/state/astra`. No cross-project recall or automatic database synchronization occurs.

Claude and Codex visible logs have bounded observation support. Gemini and custom log
schemas are unsupported. The inspector excludes hidden reasoning and redacts common
secrets. Capture is partial; a captured version is not proof of what an earlier worker read.
No live connectors, remote health verification, scheduler, sandbox or universal provider
permission enforcement are installed. Semantic usefulness needs task-specific acceptance.

Record observation reads at most 80 JSON files per snapshot: the work root first, then
newest first. `status` names the unread files and how many observation issues it does not
print. Valid JSON under an observed root that is neither a work record nor `*.astra.json`
is counted as data in a limit line, never reported as a broken record.
A ledger row that names its contract under `id` (a pre-2026-09-17 spelling) is projected
under that id; only a row with neither `contract` nor `id` is an unsupported event.
A contract's document is read from its latest ledger row's `source`; an earlier row's path
(where the contract lived when that row was written) is not reported as unavailable.

A row about several dispatches names them in `contracts` (a non-empty list of ids) and is one
event labelled with every id; a row with neither `contract`, `id` nor a usable `contracts` list
is still reported as unsupported with its line number.

The [current implementation status](docs/MODEL-IMPLEMENTATION-STATUS.md) and
[verification record](docs/VERIFICATION.md) separate automated checks, synthetic exercises
and optional native or external acceptance. The [documentation index](docs/README.md)
links the contracts, command guide and reference-kernel limits.
