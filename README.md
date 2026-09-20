# Astra

**A quiet terminal home for AI work across projects.** Pick up an exact session, see what local evidence supports, ask what matters, and continue in Claude or Codex without losing the project's identity.

![Astra's compact session picker with an exact single-project session and a two-project coordination session](docs/images/tui/01-session-picker.svg)

Bare `astra` opens this picker in an interactive terminal. **Enter** resumes the highlighted session; **n** starts a fresh session in the current project; **m** starts a coordination session. Nothing launches a model merely because you open a row.

## The daily path

```text
astra  →  Enter a session  →  Ask Astra or Ctrl+P to continue in a native CLI
```

![Astra's single-column work view with exact next-launch work, a cited sample brief, and one question input](docs/images/tui/03-ai-workbench.svg)

The work view keeps three things in sight: **which project and session are active**, **which work is assigned to the next native launch**, and **what Astra can currently say from bounded local sources**. The guide gives a short answer with source IDs, a proposed next move, and an explicit limit. Its suggestion never performs an action.

Type a question directly. Type `/` for a searchable action list. **Tab** opens work, where moving the highlight only inspects; **Enter** explicitly selects it for the next launch. **Ctrl+P** chooses Claude or Codex, pauses Astra, and gives that native CLI the terminal. Astra returns when it exits. In a tight Orca pane, the same flow remains one column at 60 or 80 characters.

Native Claude and Codex launches start in YOLO mode by default. Pass an explicit native
permission option after `--` to override it; the [session guide](docs/ASTRA-SESSION.md)
lists the exact flags. The short AI orientation in the work view remains read-only.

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

### More than one project, without mixed context

![Astra's focused multi-project chooser with one exact project selected and another available](docs/images/tui/02-new-multi.svg)

Press **m**, select two or more known adopted projects with **Space**, or press **a** to add an exact adopted path. Give the coordination an optional purpose. Astra creates a separate child session for each project; switching the active child changes the method, work, evidence, and AI context together. The picker shows the coordination as one row, without duplicating its child rows. A question or launch uses only the active project's context.

## Keys worth remembering

| Where | Keys | Result |
|---|---|---|
| Sessions | `Enter`, `n`, `m` | Resume exact session, create single, or create multi. |
| Sessions | `/`, `Tab`, `?`, `q` | Filter, switch this/all project scope, see exact details, quit. |
| Work view | Type, `/`, `Tab`, `Ctrl+P` | Ask, open actions, choose work, open native provider. |
| Work view | `Esc`, `?` | Return to sessions or inspect help and exact scope. |
| Focused views | `↑`/`↓`, `Enter`, `Esc` | Inspect, explicitly choose, or return. |

The action list includes check, review, handoff preview, evidence, project switch, refresh, and native provider launch. **Check** saves a structural assessment of selected work. **Review** records a human verdict against the exact current assessment digest. **Handoff preview** checks readiness without writing a packet. The [TUI guide](docs/TUI.md) shows these views and their evidence boundaries.

![Astra's focused evidence view with assessment freshness, digest, structural findings, and explicit limits](docs/images/tui/05-assessment.svg)

## Direct terminal paths remain

| Command | Use |
|---|---|
| `astra codex` / `astra claude` / `astra gemini` | Enter the current project and launch a native provider directly. |
| `astra --plain` | Use the line-oriented session shell. |
| `astra tui` | Require the TUI and report clearly if this is not an interactive terminal. |
| `astra sessions` / `astra resume SESSION_ID` | List or resume exact saved sessions. |
| `astra inspect SESSION_ID` | Open the authenticated local inspector for deeper observation. |

The automatic guide uses a short-lived, tool-disabled Claude call, then an ephemeral read-only Codex call if needed. Set `ASTRA_TUI_GUIDE=claude`, `codex`, or `off` to choose one or disable guide calls. Guide availability never blocks the session picker or explicit actions. A provider being installed does not establish account access.

## What Astra keeps separate

| Owner | Data |
|---|---|
| Each `.astra/` project | Project identity, method revision, owner mappings, and local fallback records. |
| Private Astra state | Session IDs, launch receipts, and coordination references. |
| Native Claude/Codex | Authentication, tools, permissions, and provider session history. |

The six WS00–WS05 responsibilities are concurrent lenses, not mandatory stages or six agents. Astra can check local structure and source freshness. It cannot infer source truth, unseen model compliance, or external delivery from a terminal capture. See the [operating design](docs/MODEL-OPERATING-DESIGN.md) and [verification record](docs/VERIFICATION.md).

**Screenshots:** these are SVG captures of the running 0.5.0 Textual interface using temporary synthetic projects. The AI answer is a labelled offline demo fixture, not a live model result. Reproduce them with `PYTHONPATH=. python3 examples/tui-screenshots/capture.py`.

More: [TUI walkthrough](docs/TUI.md) · [session and CLI guide](docs/ASTRA-SESSION.md) · [documentation index](docs/README.md) · [offline examples](examples/README.md). The original WS00–WS05 materials in `sources/` are preserved unchanged.
