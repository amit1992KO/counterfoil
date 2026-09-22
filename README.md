# Astra

**Durable projects, disposable model sessions, and a receipt for everything in between.**

Most agent tools inject context and forget what they injected. Sessions blur across
projects. "The model saw it" is asserted, never proven. Astra keeps one durable runtime
per project and per Evergreen entity, treats every Claude or Codex launch as a temporary
invocation inside it, and writes an exact-byte receipt for what that launch was given.
Runtime projections also record what was left out, and why.

![Synthetic 0.7.0 launcher with a bonded project and visible new/bootstrap keys](docs/images/tui/08-bonded-launcher.svg)

Bare `astra` opens this picker in an interactive terminal. **Enter** resumes the highlighted
session; **n** starts a fresh session for a bonded current project; **b** opens the new-project
bootstrap form; and **m** starts a coordination session. Nothing launches a model merely because
you open a row.

## The daily path

```text
astra  →  Enter a session  →  Ask Astra or Ctrl+P to continue in a native CLI
```

![Synthetic 0.7.0 fresh session home with a prepared-context, no-provider receipt](docs/images/tui/09-fresh-session-home.svg)

The work view keeps three things in sight: **which project and session are active**, **which work is assigned to the next native launch**, and **what Astra can currently say from bounded local sources**. The guide gives a short answer with source IDs, a proposed next move, and an explicit limit. Its suggestion never performs an action.

Type a question directly. Type `/` for a searchable action list. **Tab** opens work, where moving the highlight only inspects; **Enter** explicitly selects it for the next launch. **Ctrl+P** chooses Claude or Codex, pauses Astra, and gives that native CLI the terminal. Astra returns when it exits. The Textual layout was tested at 60 and 80 columns as a single column; rendering in an Orca pane remains unverified.

For a bonded project, **n** immediately creates a distinct fresh project-bound session. From
home, **Ctrl+N** or `/new` does the same for the active project. Fresh entry prepares local
project context but does not start the guide or a provider; the receipt says
`context prepared · no provider started`. Use `/context` to inspect the literal paths and
versions of those prepared inputs before selecting an AI provider.

![Synthetic 0.7.0 project-context viewer, showing a local source inventory](docs/images/tui/10-project-context.svg)

Native Claude and Codex launches start in YOLO mode by default. Pass an explicit native
permission option after `--` to override it; the [session guide](docs/ASTRA-SESSION.md)
lists the exact flags. The short AI orientation in the work view remains read-only.

`/context` also shows the exact Astra prompt bytes and a clearly labeled token heuristic
(`ceil(UTF-8 bytes / 4)`). The provider chooser repeats that estimate.

![Synthetic 0.7.0 exact Astra budget and unknown capability evidence](docs/images/tui/12-context-budget.svg)

Use `/setup` or **Ctrl+S** on home; **s** on a bonded launcher uses the highlighted exact
single-project session. Opening setup starts no provider and writes nothing. Choose **Off**
for a deterministic local preview, or explicitly generate a bounded Claude/Codex headless
proposal. Review the four managed target diffs and limits, then press **a** and type the displayed
12-character plan digest prefix to apply. The shared service rechecks the exact plan before
writing. Owner recommendations remain proposals. See [setup and recovery](docs/TUI.md#project-local-setup).

![Synthetic 0.7.0 provider-off setup diff; no apply was performed](docs/images/tui/13-headless-setup.svg)

## Start once, then keep using it

Python 3.11+ and a POSIX terminal are required; macOS is the exercised development host. From this repository:

```sh
python3 -m pip install 'textual>=8,<9'
python3 -m astra_session.install
export PATH="$HOME/.local/bin:$PATH"
astra doctor
```

Adopt a project once, then enter from that directory:

```sh
cd /path/to/project
astra init .
astra
```

`astra init` creates missing Astra project files and managed entry blocks. If a project already has a work registry or graph, declare its owner before adoption; see the [adoption guide](docs/ADOPTION.md). Private session metadata defaults to `~/.local/state/astra`, outside the checkout.

For a project that does not yet exist, use the safe local bootstrap path:

```sh
astra bootstrap my-project                 # creates and adopts ~/Projects/my-project
astra bootstrap my-project --parent /work  # creates and adopts /work/my-project
cd ~/Projects/my-project
astra new . --purpose 'first local pass'
astra context . --json
astra context . --budget --session SESSION_ID --input-budget-tokens 12000 --json
```

`astra bootstrap` exclusively creates one empty directory and refuses a pre-existing file,
directory, or symlink. `astra new` always creates a distinct adopted-project session and starts
no provider. `astra context PROJECT --json` is a read-only inventory of prepared local inputs;
plain `astra context` retains the existing project-context JSON. The terminal bootstrap form
does both bootstrap and fresh-session creation: if adoption succeeds but session creation fails,
it retains the adopted directory and names it with the error so it can be recovered.

`astra context PROJECT --budget --session SESSION_ID [--input-budget-tokens N] --json` measures
the Astra-rendered preflight prompt for that exact session. It uses a fixed UUID-width attachment
marker so its byte count matches a native launch's attachment field without claiming a real launch
ID was allocated. The report gives exact UTF-8 prompt bytes and only the heuristic
`ceil(bytes / 4)` token estimate.

![Synthetic 0.7.0 bootstrap form; it is not a real project creation](docs/images/tui/11-bootstrap-project.svg)

### More than one project, without mixed context

Press **m**, select two or more known adopted projects with **Space**, or press **a** to add an exact adopted path. Give the coordination an optional purpose. Astra creates a separate child session for each project; switching the active child changes the method, work, evidence, and AI context together. The picker shows the coordination as one row, without duplicating its child rows. A question or launch uses only the active project's context.

## Keys worth remembering

| Where | Keys | Result |
|---|---|---|
| Sessions | `Enter`, `n`, `b`, `m` | Resume exact session; fresh session when bonded; bootstrap; or create multi. |
| Sessions | `/`, `Tab`, `?`, `q` | Filter, switch this/all project scope, see exact details, quit. |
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
| `astra codex` / `astra claude` / `astra gemini` | Enter the current project and launch a native provider directly. |
| `astra --plain` | Use the line-oriented session shell. |
| `astra tui` | Require the TUI and report clearly if this is not an interactive terminal. |
| `astra sessions` / `astra resume SESSION_ID` | List or resume exact saved sessions. |
| `astra inspect SESSION_ID` | Open the authenticated local inspector for deeper observation. |

The automatic guide uses a short-lived, tool-disabled Claude call, then an ephemeral read-only Codex call if needed. Set `ASTRA_TUI_GUIDE=claude`, `codex`, or `off` to choose one or disable guide calls. Guide availability never blocks the session picker or explicit actions.

## What Astra keeps separate

| Owner | Data |
|---|---|
| Each `.astra/` project | Project identity, method revision, owner mappings, and local fallback records. |
| Private Astra state | Session IDs, launch receipts, and coordination references. |
| Native Claude/Codex | Authentication, tools, permissions, and provider session history. |

## Six lenses, not six stages

Every command serves the project's WS00–WS05 method, recorded per project in
`.astra/method.json`. The six apply concurrently, never as a pipeline or as six agents.

| Lens | In one line |
|---|---|
| WS00 Information | Keep source identity and versions; separate observation, report, computation and inference. |
| WS01 Work | State outcome, beneficiary, scope and acceptance first; readiness, approval and execution stay separate. |
| WS02 Inquiry | Investigate consequential uncertainty with named alternatives, a distinguishing observation and a stop condition. |
| WS03 Change | Date every claim; separate observation time from world time before calling anything a change. |
| WS04 Continuity | Resume from authoritative pointers and handoffs; recheck source freshness and reopen affected conclusions. |
| WS05 Learning | Record learning as a scoped candidate; promotion goes through the project's own review workflow. |

`astra check` serves WS00 and WS01 with structural findings, `astra review` binds a human
verdict to that check's exact digest, and `astra handoff` carries the reviewed result forward
under WS04. See the [operating design](docs/MODEL-OPERATING-DESIGN.md) and
[verification record](docs/VERIFICATION.md).

## What Astra refuses to say

Astra's receipts prove local facts. They never stand in for the provider's side of the story.

- **That a model read the context.** Prepared inputs and launch receipts prove the exact supplied bytes, not that a provider received, acknowledged, or followed them.
- **That the context fits.** Astra reports exact UTF-8 bytes and a labeled `ceil(bytes / 4)` heuristic. Provider system text, tools, skills, history, later reads and output reserve stay unknown, so no percentage or fit claim is made without an operator allocation.
- **That a green check means the work is right.** `astra check` finds structural problems and source drift. Semantic acceptance needs an explicit `astra review`.
- **That something was delivered.** A terminal capture shows local effects only. Source truth, unseen model compliance and external delivery are never inferred from it.
- **That the host is hostile-proof.** Local path checks assume a trusted same-user machine, not isolation from a hostile same-UID writer, and an installed provider does not establish account access.

**Screenshots:** the six 0.7.0 SVGs above are generated from a temporary synthetic project and private state; they do not call a guide or provider. They are local UI evidence only, not Orca, provider, compliance, or delivery proof. Reproduce them with `PYTHONPATH=. python3 examples/tui-screenshots/capture.py`. The retained `01`–`07` SVGs are clearly historical 0.5.0 examples in the [TUI walkthrough](docs/TUI.md).

More: [TUI walkthrough](docs/TUI.md) · [session and CLI guide](docs/ASTRA-SESSION.md) · [documentation index](docs/README.md) · [offline examples](examples/README.md). The original WS00–WS05 materials in `sources/` are preserved unchanged.

For the current independent-runtime contract, see [Evergreen runtime operations](docs/EVERGREEN-RUNTIME-OPERATIONS.md).
