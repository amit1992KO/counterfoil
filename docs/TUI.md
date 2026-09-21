# Astra in the terminal

The 0.6.0 TUI is a small front door to exact saved sessions, provider-free fresh entry,
prepared-context inspection, and a prompt-first work view. It uses [Lazygit](https://github.com/jesseduffield/lazygit)'s keyboard context, [K9s](https://k9scli.io/)'s drill-down, [OpenCode](https://opencode.ai/docs/tui/)'s prompt and command pattern, and [Gum](https://github.com/charmbracelet/gum)'s focused choices. Astra's own contract is project identity, next-launch assignment, cited evidence, and explicit operator action.

## Open a session

![Synthetic 0.6.0 bonded launcher at 112 by 28 cells, showing new and bootstrap keys](images/tui/08-bonded-launcher.svg)

Bare `astra` opens the picker on an interactive terminal with Textual installed. If the current directory belongs to an adopted project, that project's sessions appear first. **Tab** toggles between this project and all saved projects; `/` filters the visible rows by purpose, path, or ID. **Enter** resumes the highlighted exact session. The lower detail line shows its full ID and path. Rows are ordered by recorded creation time; Astra does not claim a session is currently live or recently used.

A valid coordination session appears once in the picker. Its child IDs remain separate internally and can be launched only within their exact project context. Resuming a saved session starts the bounded guide described below; opening a native provider requires an explicit action. Entry does not change the work selected for the next launch.

### Start fresh

Press **n** on the launcher to immediately create and activate a fresh session for its bonded project. On home, **Ctrl+N** or `/new` creates a fresh session for the currently active project. Each action creates a distinct ID, even when an older session has the same purpose. Literal `n` remains ordinary text in inputs. Outside a bonded project, **n** retains the project chooser: choose a known adopted path or press **a** to enter one, then submit an optional purpose.

Fresh entry prepares the current project context without calling the AI guide or opening a native provider. Home reports the exact fresh session ID and `context prepared · no provider started`. Ask a question or explicitly choose a provider when ready. A fresh single session started from a coordination child belongs to that active project; the existing coordination session remains available in the picker.

![Synthetic 0.6.0 fresh-session home, with its no-provider receipt](images/tui/09-fresh-session-home.svg)

Press **b** on the launcher to bootstrap a project. Edit the parent directory (initially `~/Projects`) and enter one project directory name. **Enter** on the name creates and adopts a new directory, then creates a fresh session and opens its home without the guide. Existing destinations are refused and the form keeps the error visible for correction.

If adoption succeeds but session creation fails, the form names the created project and the session error. The adopted directory is retained for recovery.
If a database error interrupts adoption, the form names the retained target and shows an exact
`astra init PATH` recovery command to use after resolving the database error.

![Synthetic 0.6.0 bootstrap form, using only an example temporary parent](images/tui/11-bootstrap-project.svg)

Press **m** for a coordination session:

Use **Space** or **Enter** to choose two or more exact adopted paths; **a** adds a path absent from saved sessions. **Tab** moves to the optional purpose and **Enter** creates. Astra validates each project's identity before creating children and refuses duplicates. The current project, when selected, is the first active child. Coordination stores references and an active child ID; it does not merge methods, work, assessments, or permissions.

## Work in one active project

The top lines name the active project, saved session, method revision, and exact work reference for the *next* native launch. The guide reads a bounded view of this child only: session identity, up to 12 listed work summaries, selected work, and a recent assessment with bounded source versions. It runs in the background when resuming an existing session or switching an existing coordination child; fresh entry waits for an explicit question. If it is unavailable, the prompt and explicit actions stay usable.

The visible brief names its source IDs, one suggested next action, and an unresolved limit. The full answer is available through `/` → **Full AI answer**. A guide answer is a proposal; it never selects work, saves a check, records a review, switches project, or launches a provider. The host validates the guide's cited source IDs before showing its answer.

Type a question directly into **Ask Astra**. `/` opens a searchable action picker. **Tab** opens work; moving the highlight inspects a row, while **Enter** explicitly assigns that exact work reference to the next launch. **Ctrl+P** opens the two-choice native provider picker. Native Claude or Codex temporarily owns the terminal; Astra restores its view on exit. `astra codex` and `astra claude` remain direct bypasses from the shell.

At 60 and 80 columns, the interface remains one column. The prompt, assignment, source IDs, limits, and command hint remain visible. A long path or record can be inspected in the focused help or detail view; display shortening never changes the saved identity. The [80-column capture](images/tui/06-compact-workbench.svg) is included for Orca and terminal-pane comparison.

## Act with evidence in view

`/` opens the actions below. The picker is searchable and each choice has a short explanation before Enter. **Esc** returns one level.

| Action | Effect |
|---|---|
| New session | Create a distinct session for the active project with current context and no provider startup. |
| Project context | Read local source inventory, filter by path/role/availability, and inspect exact metadata. |
| Choose work | Inspect rows and explicitly set the next-launch assignment. |
| Check selected work | Save a structural assessment of the exact selected work and admitted source versions. |
| Review assessment | Record a verdict, reviewer, and rationale against the latest current assessment digest. |
| Preview handoff | Check readiness and freshness without writing a handoff packet. |
| Evidence | Show the saved assessment's digest, freshness, review, findings, and limits. |
| Switch project | In a coordination session, choose one exact child and refresh its context. |
| Claude / Codex | Suspend Astra for the native CLI, then return. |

The evidence view distinguishes a current or stale structural check from a human review. It lists the latest findings and says what the local check cannot establish. A stale check blocks review until an explicit new check; a saved review remains bound to an exact digest. `astra inspect SESSION_ID` provides deeper local chronology. None of these records proves source truth, unseen provider behavior, or external delivery.

In a coordination session, `/` → **Switch project** changes the active child explicitly:

The work list, selected assignment, method pin, assessment, and next guide context are read again for that child. There is no ambient cross-project search or silent transfer of facts.

## Inspect prepared context

Use `/context` or **Project context** in the action palette. The source list uses the shared context inventory service and shows project entry cards, method/guide/manifest sources, and declared context. Search matches source paths, roles, and availability. **Tab** moves between search and list; **Enter** opens the selected detail. At 60×20 and 80×24, detail replaces the list; at 100 columns or wider they appear side by side. **Esc** returns to sources, then home.

Details render project text literally and expose the exact path, role, availability, declared status, SHA-256 digest, modification time in Unix nanoseconds, and current method revision/digest. Arrow and page keys scroll details; **r** refreshes while the list or detail owns focus, and `/` returns to search. Missing entry cards remain visible as unavailable. Invalid or missing declared context follows the shared service's validation and reports a visible inventory error. Prepared local sources do not establish that a provider received, acknowledged, or followed them.
A project context change during collection refuses the inventory; refresh to collect it again.

![Synthetic 0.6.0 prepared-context inventory; no source content is executed or interpreted](images/tui/10-project-context.svg)

## Keys and fallback

| View | Keys |
|---|---|
| Sessions | `Enter` resume · `n` fresh · `b` bootstrap · `m` multi · `/` filter · `Tab` scope · `?` help · `q` quit |
| New session | `Space`/`Enter` choose path · `a` add path · `Tab` purpose · `Enter` create · `Esc` cancel |
| Work | Type question · `/` actions · `Ctrl+N` fresh · `Tab` work · `Ctrl+P` providers · `?` help · `Esc` sessions |
| Bootstrap | `Tab` next field · `Enter` on name creates · `Esc` cancel |
| Context | `Tab` search/list · `Enter` detail · `↑`/`↓`/`PgDn` scroll · `r` refresh · `/` search · `Esc` back |
| Focused view | `↑`/`↓` inspect · `Enter` choose · `/` actions · `Esc` return |

`astra --plain` opens the line-oriented shell. Bare `astra` also uses that path if Textual is missing or input/output are not interactive terminals. `astra tui` requires the full-screen interface and reports when it cannot start.

For the automatic guide, set `ASTRA_TUI_GUIDE=claude`, `codex`, or `off`. The default tries a short-lived, tool-disabled Claude call and then an ephemeral read-only Codex call. Native Claude and Codex launches default to YOLO permissions, with explicit native permission options taking precedence; see [provider launch details](ASTRA-SESSION.md#provider-injection). The guide's ability to answer does not establish model compliance with injected instructions.

## Screenshot provenance

The four current 0.6.0 SVGs above are Textual captures generated by [the capture script](../examples/tui-screenshots/capture.py). It creates a temporary synthetic `atlas` project and private state, creates sessions through the local service, and opens the launcher, fresh home, prepared-context, and bootstrap-form views. It does not call the guide, start a provider, use a user project, connect to Orca, or use an external connector. Regenerate them from the repository root:

```sh
PYTHONPATH=. python3 examples/tui-screenshots/capture.py
```

The current images demonstrate local UI behavior and fit, not AI quality, provider receipt or compliance, external delivery, or a real-case acceptance result. The retained `01`–`07` SVGs are **historical 0.5.0** captures; they do not document 0.6.0 fast entry or the context viewer. See [verification](VERIFICATION.md) for the tested boundary and [session guide](ASTRA-SESSION.md) for the full CLI.
