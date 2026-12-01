# Counterfoil

[![ci](https://github.com/amit1992KO/counterfoil/actions/workflows/ci.yml/badge.svg)](https://github.com/amit1992KO/counterfoil/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

**Durable projects, disposable model sessions, and a receipt for everything in between.**

Counterfoil is a terminal tool that sits in front of Claude Code, Codex and Gemini CLI. It
keeps one durable runtime per project, treats every model launch as a temporary invocation
inside it, and writes an exact-byte receipt of what that launch was given.

A counterfoil is the stub an issuer keeps after handing over a receipt. That is the whole
claim: Counterfoil records what was supplied to a model. It never claims the model read it.

![Synthetic 0.8.0 Workspace start preview with project, Work, loadout, and a normalized digest field](docs/images/tui/17-work-session-start.svg)

## The problem

Most agent tools inject context and forget what they injected. Sessions blur across
projects. "The model saw it" is asserted, never proven.

## What it does

| | |
|---|---|
| **Projects outlive sessions** | One durable runtime per project and per Evergreen entity. A Claude or Codex launch is a temporary invocation inside it. |
| **Every launch has a receipt** | The exact bytes supplied to that launch. Runtime projections also record what was left out, and why. |
| **Nothing starts by accident** | Opening the Workspace starts no provider. A managed start is a digest-pinned preview, applied only after fresh validation; a changed source or checkout refuses a stale apply. |
| **Native stays native** | Authentication, tools, permissions and session history stay with the provider's own CLI. Counterfoil does not recreate them. |
| **Finishing is checked** | Provider exit is not finish. A managed work session ends through a checked integration candidate, with exact retry and recovery after an interruption. |

The terms above (project, Evergreen entity, invocation, managed work session) are defined
in the [glossary](CONTEXT.md).

## What Counterfoil refuses to say

Counterfoil's receipts prove local facts. They never stand in for the provider's side of the story.

- **That a model read the context.** Prepared inputs and launch receipts prove the exact supplied bytes, not that a provider received, acknowledged, or followed them.
- **That the context fits.** Counterfoil reports exact UTF-8 bytes and a labeled `ceil(bytes / 4)` heuristic. Provider system text, tools, skills, history, later reads and output reserve stay unknown, so no percentage or fit claim is made without an operator allocation.
- **That a green check means the work is right.** `counterfoil check` finds structural problems and source drift. Semantic acceptance needs an explicit `counterfoil review`.
- **That something was delivered.** A terminal capture shows local effects only. Source truth, unseen model compliance and external delivery are never inferred from it.
- **That the host is hostile-proof.** Local path checks assume a trusted same-user machine, not isolation from a hostile same-UID writer, and an installed provider does not establish account access.

## Install

Python 3.11+ and a POSIX terminal are required; macOS is the exercised development host.

```sh
git clone https://github.com/amit1992KO/counterfoil.git
cd counterfoil
python3 -m pip install 'textual>=8,<9'
python3 -m counterfoil_session.install
export PATH="$HOME/.local/bin:$PATH"
counterfoil doctor
```

`counterfoil doctor` checks what Counterfoil owns and exits 1 when a check fails, naming the fix. When it prints a `plan_digest`, `counterfoil doctor --repair --expected-digest <digest>` applies exactly that reviewed repair and resumes if interrupted. It never checks provider auth.

`python3 -m pip install '.[tui]'` also provides the `counterfoil` command without the
bundled installer; `counterfoil doctor` then reports the install as running from source.

> **Permissions.** Claude and Codex launches skip their native approval prompts by default
> (`--dangerously-skip-permissions` and `--dangerously-bypass-approvals-and-sandbox`; Codex
> also runs without its native sandbox). Pass a native permission option after `--` to
> override it, for example `counterfoil claude -- --permission-mode plan`. Gemini and custom
> adapters keep their native defaults. The [session guide](docs/COUNTERFOIL-SESSION.md) lists
> the exact flags. The short AI orientation in the work view remains read-only.

## Adopt a project

Adopt a project once, then enter from that directory:

```sh
cd /path/to/project
counterfoil init .
counterfoil
```

`counterfoil init` creates missing Counterfoil project files and managed entry blocks. If a project already has a work registry or graph, declare its owner before adoption; see the [adoption guide](docs/ADOPTION.md). Private session metadata defaults to `~/.local/state/counterfoil`, outside the checkout.

For a project with a committed `work_session` policy and Git-tracked Work, the CLI and
Workspace TUI can preview an isolated managed start. The CLI also previews a checked
integration candidate and explicit finish; the TUI does not have a finish form. Apply
requires each preview's exact digest and retry key (and lifecycle revision for finish).
Provider exit is not finish. `local-only` finish makes no remote-publication claim;
`remote-required` publishes with a normal non-force push before advancing the clean
local main checkout. Durable lifecycle intents and receipts support exact retry and
recovery after interruption. Temporary candidate cleanup is separate; the finished
work checkout and private `.counterfoil/state` remain. See [managed start, finish, recovery,
and rollback](docs/COUNTERFOIL-SESSION.md#checked-finish-and-publication).

Loadouts pin project-owned context packages and requested skill IDs. A built-in
`counterfoil-work-session` skill may be supplied with its exact bytes and hash, but that
does not establish that a provider loaded, called, or followed it. A saved session
resumes its exact prior identity; a managed start creates a saved session together
with a separate work-session ID, Work checkout, lifecycle, and receipt. Runtime-v2
worktree start is refused with an explicit blocker rather than a partial start.

For a project that does not yet exist, use the safe local bootstrap path:

```sh
counterfoil bootstrap my-project                 # creates and adopts ~/Projects/my-project
counterfoil bootstrap my-project --parent /work  # creates and adopts /work/my-project
cd ~/Projects/my-project
counterfoil new . --purpose 'first local pass'
counterfoil context . --json
counterfoil context . --budget --session SESSION_ID --input-budget-tokens 12000 --json
```

`counterfoil bootstrap` exclusively creates one empty directory and refuses a pre-existing file,
directory, or symlink. `counterfoil new` always creates a distinct adopted-project session and starts
no provider. `counterfoil context PROJECT --json` is a read-only inventory of prepared local inputs;
plain `counterfoil context` retains the existing project-context JSON. The terminal bootstrap form
does both bootstrap and fresh-session creation: if adoption succeeds but session creation fails,
it retains the adopted directory and names it with the error so it can be recovered.

`counterfoil context PROJECT --budget --session SESSION_ID [--input-budget-tokens N] --json` measures
the Counterfoil-rendered preflight prompt for that exact session. It uses a fixed UUID-width attachment
marker so its byte count matches a native launch's attachment field without claiming a real launch
ID was allocated. The report gives exact UTF-8 prompt bytes and only the heuristic
`ceil(bytes / 4)` token estimate.

![Historical synthetic 0.7.0 bootstrap form; it is not a real project creation](docs/images/tui/11-bootstrap-project.svg)

### More than one project, without mixed context

On Resume, press **m**, select two or more known adopted projects with **Space**, or press **a** to add an exact adopted path. Give the coordination an optional purpose. Counterfoil creates a separate child session for each project; switching the active child changes the method, work, evidence, and AI context together. The picker shows the coordination as one row, without duplicating its child rows. A question or launch uses only the active project's context.

## The daily path

Bare interactive `counterfoil` opens the read-only **Workspace** overview. It lists the current
adopted Git repository and explicitly registered repositories; it never scans arbitrary
directories or starts a provider on entry. Select an exact project, then use **n** for a
default-loadout managed start preview, **c** for a saved or ad hoc custom loadout, **p**
to preview internal-project creation, or **r** for the preserved saved-session picker.
New and Custom require explicit file-owned Work and a provider. Their digest-pinned previews
show readiness, source supply, requested skills, and omissions; pressing the same action
again applies only after fresh validation. A changed source or checkout refuses stale apply.
No unmanaged session is silently substituted.

```text
counterfoil  →  Workspace  →  preview an exact managed start or Resume a saved session
```

The Workspace row reports project availability, default loadout, durable update time,
managed lifecycle counts, and explicit unknown provider health. A blocked lifecycle is
shown as local status, not a claim that finish or remote publication happened:

![Synthetic 0.8.0 Workspace row showing a blocked managed lifecycle](docs/images/tui/18-work-session-finish-blocked.svg)

Press **r** to Resume an exact saved ID. The former provider-free fresh-session flow remains
there: **Enter** resumes the highlighted row; **n** creates a distinct saved session;
**b** opens bootstrap; **m** creates multi-project coordination. These legacy saved sessions
are not managed work sessions merely because they appear in the same application.
Nothing launches a model merely because you open a row.

![Historical synthetic 0.7.0 fresh session home with a prepared-context, no-provider receipt](docs/images/tui/09-fresh-session-home.svg)

The work view keeps three things in sight: **which project and session are active**, **which work is assigned to the next native launch**, and **what Counterfoil can currently say from bounded local sources**. The guide gives a short answer with source IDs, a proposed next move, and an explicit limit. Its suggestion never performs an action.

Type a question directly. Type `/` for a searchable action list. **Tab** opens work, where moving the highlight only inspects; **Enter** explicitly selects it for the next launch. **Ctrl+P** chooses Claude or Codex, pauses Counterfoil, and gives that native CLI the terminal. Counterfoil returns when it exits. The Textual layout was tested at 60 and 80 columns as a single column; rendering in an Orca pane remains unverified.

On Resume, for a bonded project, **n** immediately creates a distinct fresh project-bound
session. From home, **Ctrl+N** or `/new` does the same for the active project. Fresh entry prepares local
project context but does not start the guide or a provider; the receipt says
`context prepared · no provider started`. Use `/context` to inspect the literal paths and
versions of those prepared inputs before selecting an AI provider.

![Historical synthetic 0.7.0 project-context viewer, showing a local source inventory](docs/images/tui/10-project-context.svg)

`/context` also shows the exact Counterfoil prompt bytes and a clearly labeled token heuristic
(`ceil(UTF-8 bytes / 4)`). The provider chooser repeats that estimate.

![Historical synthetic 0.7.0 exact Counterfoil budget and unknown capability evidence](docs/images/tui/12-context-budget.svg)

Use `/setup` or **Ctrl+S** on home; **s** on the saved-session picker uses the highlighted exact
single-project session. Opening setup starts no provider and writes nothing. Choose **Off**
for a deterministic local preview, or explicitly generate a bounded Claude/Codex headless
proposal. Review the four managed target diffs and limits, then press **a** and type the displayed
12-character plan digest prefix to apply. The shared service rechecks the exact plan before
writing. Owner recommendations remain proposals. See [setup and recovery](docs/TUI.md#project-local-setup).

![Historical synthetic 0.7.0 provider-off setup diff; no apply was performed](docs/images/tui/13-headless-setup.svg)

## Keys worth remembering

| Where | Keys | Result |
|---|---|---|
| Workspace | `r`, `n`, `c`, `p`, `f` | Saved-session Resume; managed default/custom start preview; internal-project creation preview; refresh. |
| Workspace start preview | `n` or `c` again | Apply only the displayed, freshly revalidated default or custom plan. |
| Resume | `Enter`, `n`, `b`, `m` | Resume exact saved session; provider-free fresh session; bootstrap; or create multi. |
| Resume | `/`, `Tab`, `?`, `q` | Filter, switch this/all project scope, see exact details, quit. |
| Work view | Type, `/`, `Ctrl+N`, `Tab`, `Ctrl+P` | Ask, actions/new session, choose work, open native provider. |
| Work view | `Esc`, `?` | Return to sessions or inspect help and exact scope. |
| Focused views | `↑`/`↓`, `Enter`, `Esc` | Inspect, explicitly choose, or return. |

The action list includes new session, project context, check, review, handoff preview, evidence,
project switch, refresh, and native provider launch. **Check** saves a structural assessment of
selected work. **Review** records a human verdict against the exact current assessment digest.
**Handoff preview** checks readiness without writing a packet. The [TUI guide](docs/TUI.md)
shows these views and their evidence boundaries.

## Direct terminal paths remain

| Command | Use |
|---|---|
| `counterfoil codex` / `counterfoil claude` / `counterfoil gemini` | Enter the current project and launch a native provider directly. |
| `counterfoil --plain` | Use the line-oriented session shell. |
| `counterfoil tui` | Require the TUI and report clearly if this is not an interactive terminal. |
| `counterfoil sessions` / `counterfoil resume SESSION_ID` | List or resume exact saved sessions. |
| `counterfoil workspace status --entry REPOSITORY --json` | Read explicit project, replica, loadout and lifecycle status without creating state. |
| `counterfoil session new` / `counterfoil session custom` | Preview exact managed Work/provider start; digest-confirmed apply is separate. |
| `counterfoil session finish` / `counterfoil session recover` | Preview or apply checked finish and inspect interrupted intent. |
| `counterfoil inspect SESSION_ID` | Open the authenticated local inspector for deeper observation. |

The automatic guide uses a short-lived, tool-disabled Claude call, then an ephemeral read-only Codex call if needed. Set `COUNTERFOIL_TUI_GUIDE=claude`, `codex`, or `off` to choose one or disable guide calls. Guide availability never blocks the session picker or explicit actions.

The authenticated inspector has separate exact Work and project-overview projections.
Each page carries a backend cursor, source pins, explicit omissions, and coverage.
`complete` means the captured bounded page set is exhausted, not that every owner record
was discovered. Unknown or unattributed source material stays labeled; a cross-project
saved session or cursor does not grant access to another project's bytes. Inspector
reads do not change launch selection or create sessions.

![Synthetic authenticated inspector showing exact selected Work and scoped workstream counts](docs/images/inspector/01-work-scoped-inspector.png)

This browser capture is a temporary local fixture, not proof of provider behavior,
remote publication, semantic acceptance, or a hosted inspector.

## What Counterfoil keeps separate

| Owner | Data |
|---|---|
| Each `.counterfoil/` project | Project identity, method revision, owner mappings, and local fallback records. |
| Private Counterfoil state | Session IDs, launch receipts, and coordination references. |
| Native Claude/Codex | Authentication, tools, permissions, and provider session history. |

## Six lenses, not six stages

Every command serves the project's WS00–WS05 method, recorded per project in
`.counterfoil/method.json`. The six apply concurrently, never as a pipeline or as six agents.

| Lens | In one line |
|---|---|
| WS00 Information | Keep source identity and versions; separate observation, report, computation and inference. |
| WS01 Work | State outcome, beneficiary, scope and acceptance first; readiness, approval and execution stay separate. |
| WS02 Inquiry | Investigate consequential uncertainty with named alternatives, a distinguishing observation and a stop condition. |
| WS03 Change | Date every claim; separate observation time from world time before calling anything a change. |
| WS04 Continuity | Resume from authoritative pointers and handoffs; recheck source freshness and reopen affected conclusions. |
| WS05 Learning | Record learning as a scoped candidate; promotion goes through the project's own review workflow. |

`counterfoil check` serves WS00 and WS01 with structural findings, `counterfoil review` binds a human
verdict to that check's exact digest, and `counterfoil handoff` carries the reviewed result forward
under WS04. See the [operating design](docs/MODEL-OPERATING-DESIGN.md) and
[verification record](docs/VERIFICATION.md).

## Status

Version 0.8.0, built and used by one person. The suite is 62 kernel tests and 1,357 session
tests, run on macOS; Linux is not yet verified. Commands, on-disk formats and schema IDs can
still change between versions. The project was developed under the name Astra and renamed
before publication.

**Screenshots:** `17`–`18` are 0.8.0 Textual captures from disposable synthetic Git projects;
`08`–`16` are retained historical UI examples from 0.7.0 and earlier, and `01`–`07`
are historical 0.5.0. Captures before `17` predate the rename and show the earlier name,
Astra. Regenerate the current pair with
`PYTHONPATH=. python3 examples/tui-screenshots/capture.py`.
Captures prove local rendering only, not fit inside a host terminal app, provider receipt/compliance,
remote credentials/publication, semantic acceptance, or hosted behavior.

More: [TUI walkthrough](docs/TUI.md) · [session and CLI guide](docs/COUNTERFOIL-SESSION.md) · [documentation index](docs/README.md) · [offline examples](examples/README.md). The original WS00–WS05 materials in `sources/` are preserved unchanged.

For the current independent-runtime contract, see [Evergreen runtime operations](docs/EVERGREEN-RUNTIME-OPERATIONS.md).

## Development

```sh
python3 -m pip install 'textual>=8,<9' pytest ruff
ruff format --check . && ruff check .
python3 -m unittest discover -s tests      # 62 kernel tests, under a second
python3 -m pytest session_tests -q         # 1,357 session tests, about 15 minutes
```

CI runs the same four commands on macOS with Python 3.11 and 3.14. See
[CONTRIBUTING.md](CONTRIBUTING.md) for conventions.

## Author

Built by [Amit Kolton](https://github.com/amit1992KO). Related:
[Squad OS](https://github.com/amit1992KO/squad-os), agent teams derived from a goal and
held to evidence.

## License

[MIT](LICENSE)
