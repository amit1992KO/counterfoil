# Counterfoil in the terminal

This guide is for people who work in Counterfoil's full-screen terminal interface (the TUI). It
tours each screen: the Workspace overview, saved sessions, work and evidence, the runtime workbench,
prepared context and project setup. It then lists the key bindings and keeps the earlier screenshots
at the end. For the matching commands, see the [session and CLI guide](cli.md).

## Workspace

The TUI opens on a read-only **Workspace** overview. It lists only the current adopted repository
and explicitly registered repositories. For each project it shows exact identity, availability,
database state, durable update time, default-loadout state, reason codes, lifecycle counts and
provider health, which stays unknown.

Moving the highlight or refreshing does not start a provider, activate a runtime, write Git state or
create a session. The layout keeps the project list, the selected-project detail and the action
hints visible at 60×20, 80×24 and 120×32.

![Synthetic 0.8.0 Workspace start preview with a normalized managed digest field](../images/tui/17-work-session-start.svg)

From Workspace:

- **r** opens the saved-session picker (Resume).
- **n** starts a default managed-session preview.
- **c** selects a saved loadout, or ad hoc package/skill IDs, for a custom managed preview.
- **p** previews an internal-project creation.
- **f** refreshes.
- **?** shows a compact key reminder.

Selected-project status inspects only that repository. A full Workspace refresh runs off the event
loop, with one scan in flight and one coalesced pending refresh. Cached data shows its age, a
refreshing state and any read error. A failed read keeps the prior data and never silently restores
a stale action digest. **Esc** from a picker or form returns to Workspace. These actions use exact
project keys, so changing the project selection discards the Work/provider draft and preview.
Previewing never launches a provider.

For New and Custom, choose file-owned Work and a provider explicitly. The selected-project panel
then shows the loadout, context supply state, requested-skill states, exact start digest and any
blocker. Press **n** again to apply a default preview, or **c** again to apply a custom preview.
Apply revalidates the displayed plan and refuses stale source, checkout or declaration changes. The
TUI never substitutes an unmanaged session when Work or provider is missing.

A skill marked selected or supplied is not provider-confirmed activation. Where that evidence is
absent, the display says **activation unknown**. Omitted source bytes stay explicit. The built-in
`counterfoil-work-session` skill is pinned and supplied for managed launch; only a provider-native
event could show that the provider loaded or used it.

Workspace also counts blocked managed lifecycles, without turning a failed finish preview into a
finish receipt. The TUI has no finish form. Use the explicit `counterfoil session finish` and
`counterfoil session recover` CLI previews, with their revisions, digests and retry keys.
`local-only` never asserts a remote publish; `remote-required` requires a verified non-force push
before local main advances. Cleanup is separate and keeps the finished work checkout and private
state. The capture below shows a synthetic blocked lifecycle row, not a completed finish or an
interactive finish screen.

![Synthetic 0.8.0 Workspace blocked managed lifecycle row](../images/tui/18-work-session-finish-blocked.svg)

The **p** form takes a project ID, slug, display name and existing content scope. Preview writes
nothing and shows its complete digest. Paste that exact digest to apply; changed declarations or
entry cards refuse the stale plan. A created project reports `pending-integration` until the
operator integrates it. Runtime-v2 projects report `runtime-v2-worktree-unsupported`, and New/Custom
create no partial worktree or session.

The Resume and prompt-first work views keep using the same saved session IDs, assignments, guide,
evidence and native-provider boundary described below. Their design draws on
[Lazygit](https://github.com/jesseduffield/lazygit), [K9s](https://k9scli.io/),
[OpenCode](https://opencode.ai/docs/tui/) and [Gum](https://github.com/charmbracelet/gum).
Counterfoil's contract stays the same: exact project identity, cited evidence and explicit operator
action.

## Open a session

Bare `counterfoil` opens Workspace on an interactive terminal with Textual installed. Press **r**
for Resume. If the current directory belongs to an adopted project, that project's saved sessions
appear first. **Tab** toggles between this project and all saved projects. `/` filters the visible
rows by purpose, path or ID. **Enter** resumes the highlighted exact session, and the lower detail
line shows its full ID and path. Rows are ordered by recorded creation time. Counterfoil does not
claim that a session is live or recently used.

A valid coordination session appears once in the picker. Its child IDs stay separate internally and
launch only within their exact project context. Resuming a saved session starts the bounded guide
described below. Opening a native provider needs an explicit action. Entry does not change the work
selected for the next launch.

### Start fresh

The legacy provider-free fresh-session action is available with **n** on Resume (the former
launcher), or with **Ctrl+N** or `/new` on an active session's home. It differs from Workspace
**n**, which previews a managed session with explicit Work/provider and the default loadout. Each
legacy fresh action creates a distinct saved ID, even when an older session has the same purpose.
Literal `n` stays ordinary text in inputs. Outside a bonded project, Resume **n** keeps the project
chooser: choose a known adopted path, or press **a** to enter one, then submit an optional purpose.

Fresh entry prepares the current project context without calling the AI guide or opening a native
provider. Home reports the exact fresh session ID and `context prepared · no provider started`. Ask
a question or choose a provider when ready. A fresh single session started from a coordination child
belongs to that active project, and the existing coordination session stays in the picker.

Press **b** on the launcher to bootstrap a project. Edit the parent directory (initially
`~/Projects`) and enter one project directory name. **Enter** on the name creates and adopts a new
directory, then creates a fresh session and opens its home without the guide. The form refuses an
existing destination and keeps the error visible for correction.

If adoption succeeds but session creation fails, the form names the created project and the session
error. The adopted directory is kept for recovery. If a database error interrupts adoption, the form
names the retained target and shows an exact `counterfoil init PATH` recovery command to use after
you resolve the database error.

### Start a coordination session

Press **m** for a coordination session. Use **Space** or **Enter** to choose two or more exact
adopted paths; **a** adds a path that is absent from saved sessions. **Tab** moves to the optional
purpose, and **Enter** creates the session. Counterfoil validates each project's identity before
creating children and refuses duplicates. The current project, when selected, is the first active
child. Coordination stores references and an active child ID. It does not merge methods, work,
assessments or permissions.

## Work in one active project

The top lines name the active project, saved session, method revision and exact work reference for
the *next* native launch. The guide reads a bounded view of this child only: session identity, up to
12 listed work summaries, selected work, and a recent assessment with bounded source versions. It
runs in the background when you resume an existing session or switch an existing coordination child.
Fresh entry waits for an explicit question. If the guide is unavailable, the prompt and explicit
actions stay usable.

The visible brief names its source IDs, one suggested next action and an unresolved limit. The full
answer is under `/` → **Full AI answer**. A guide answer is a proposal: it never selects work, saves
a check, records a review, switches project or launches a provider. The host validates the guide's
cited source IDs before showing its answer.

Type a question directly into **Ask Counterfoil**. `/` opens a searchable action picker. **Tab**
opens work; moving the highlight inspects a row, and **Enter** explicitly assigns that exact work
reference to the next launch. **Ctrl+P** opens the two-choice native provider picker. Native Claude
or Codex temporarily owns the terminal, and Counterfoil restores its view on exit.
`counterfoil codex` and `counterfoil claude` remain direct bypasses from the shell.

At 60 and 80 columns the interface stays one column. The prompt, assignment, source IDs, limits and
command hint remain visible. You can inspect a long path or record in the focused help or detail
view; shortening on screen never changes the saved identity. The
[80-column capture](../images/tui/06-compact-workbench.svg), listed under
[Earlier versions](#earlier-versions), is included for comparison inside terminal-pane hosts such as Orca.

Guide cancellation signals the owned process group, escalates if needed and reaps the direct child
before releasing the one-job lock. Cleanup also runs after a successful or failed parent exit, so an
owned descendant cannot overlap fallback or replacement work. Cancellation never invokes provider
fallback. Arbitrarily detached descendants fall outside the independently observed cleanup boundary.

## Act with evidence in view

`/` opens the actions below. The picker is searchable, and each choice has a short explanation
before you press Enter. **Esc** returns one level.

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
| Claude / Codex | Suspend Counterfoil for the native CLI, then return. |

The evidence view distinguishes a current or stale structural check from a human review. It lists
the latest findings and says what the local check cannot establish. A stale check blocks review
until an explicit new check, and a saved review stays bound to an exact digest.
`counterfoil inspect SESSION_ID` gives a deeper local chronology. See
[limits](../concepts/limits.md) for what these records do not establish.

In a coordination session, `/` → **Switch project** changes the active child explicitly. The work
list, selected assignment, method pin, assessment and next guide context are read again for that
child through its exact saved `ProjectRef` and private state. Internal context lists only its
selected declaration, method and guide. Internal handoff reports the same explicit
project-scoped-service refusal as the CLI and inspector; it cannot reconstruct main as a fallback.
There is no ambient cross-project search and no silent transfer of facts.

## Work across Evergreen runtimes

You select the additive runtime workbench explicitly:

```sh
counterfoil tui --project /exact/canonical/project --invocation SAVED_INVOCATION_ID
```

The project must already be migrated, and the exact invocation and principal must be saved. This
entry does not guess the latest invocation, adopt or migrate a project, construct authority or
launch a provider. It revalidates the main-project identity and replica through the facade.
Runtime-v2 records are not automatically attached to the ordinary Workspace session path. Legacy
sessions keep the existing guide and native-launch path, and are not reinterpreted as runtime
conversations.

The header keeps project, replica, entity, runtime, invocation, registration, local activation,
provider and transport evidence separate. In particular, registry `active` means registered and
usable, while `dormant` means no local actor is observed. Neither state proves a provider is
running.

Ordinary work and the input stay primary. One visible Counterfoil conversation can contain several
immutable invocation segments. Changing focus from A to B and back to A appends attributed segments.
It does not relabel old text, copy private projection content, or claim that one provider
conversation crossed the runtime boundary.

The runtime commands are progressive disclosure:

| Command | Effect |
|---|---|
| `/runtime` | Inspect exact runtime and invocation status. Opening it does not activate a runtime. Migration remains a separately previewed and digest-confirmed action. |
| `/entity` | Read a bounded entity page. Highlight is inspection-only; Enter sends the exact `counterfoil-runtime-focus-request-v1` through the exact saved-invocation facade adapter. Focus preserves existing grants and creates an attributed successor; it cannot grant target-owner edit rights. |
| `/messages` | Read bounded envelopes and delivery states. Viewing does not drain a mailbox or start a provider. |
| `/why` | Inspect projection identity, exact bytes, selected revisions, reasons, freshness, omissions, staged uses, and bounded delivery evidence. It never changes focus. |

Pages show initial loading, retained-row loading, bounded empty, incomplete **More**, complete and
retryable error states. Opaque cursors are returned unchanged, and a session/focus/filter epoch
discards late results. A dormant target may have durable pending mail without a provider process.

Named use gates block only their named consequential operation. The compact intervention names one
operation and one recovery action, and leaves ordinary work available.

The default provider flow is terminal-first and manual:

- `prepared` means Counterfoil prepared exact local handoff material.
- `launcher-accepted` means the terminal launcher accepted the open request. It does not prove a
  provider command ran.
- `provider-unobserved` means no native provider event was supplied.

Authentication, approvals, tools, native history, subagents, compaction and provider session
identity stay provider-owned, and the TUI does not recreate them. A later bounded event may be
displayed only with exact invocation/runtime attribution; without such evidence, the state stays
unknown. `terminal prepare` remains a manual preview with `delivery: unknown`. Opening a terminal
for an explicit provider and version is a separate strict CLI action that uses the existing terminal
service. Its accepted launcher request still does not start a provider.

Runtime migration preview and apply never share setup confirmation state. Each operation displays
and confirms its own digest, and a failure keeps the reviewed preview and recovery action. Entity
focus, message send and provider-native prompts cannot reuse either confirmation.

## Inspect prepared context

Use `/context` or **Project context** in the action palette. The source list uses the shared context
inventory service. It shows project entry cards, method, guide and manifest sources, and declared
context. Search matches source paths, roles and availability. **Tab** moves between search and list,
and **Enter** opens the selected detail. At 60×20 and 80×24, detail replaces the list; at 100
columns or wider, they appear side by side. **Esc** returns to sources, then home.

Details render project text literally. They show the exact path, role, availability, declared
status, SHA-256 digest, modification time in Unix nanoseconds, and current method revision and
digest. Arrow and page keys scroll details. **r** refreshes while the list or detail owns focus, and
`/` returns to search. Missing entry cards stay visible as unavailable. Invalid or missing declared
context follows the shared service's validation and reports a visible inventory error. A project
context change during collection refuses the inventory; refresh to collect it again. Prepared local
sources do not establish that a provider received, acknowledged or followed them.

## Inspect the Counterfoil budget

The first context row, **Budget and capability evidence**, shows exact UTF-8 prompt bytes, the
`ceil-utf8-bytes-divided-by-4` heuristic, allocation status and the unknown model window. Search
`budget` to reach it. The two-line ledger keeps the Counterfoil measurement separate from
provider-owned context, and the provider chooser repeats it.

Source details also show byte size and the transport: `embedded`, `represented`,
`provider-discovery` or `not-available`. Source sizes overlap, so you cannot add them to recover the
prompt size. Availability, selected/required/declared, loaded/called and applied/validated are
separate evidence states. Missing evidence is unknown, not zero, and not proof that an installed
skill was used.

## Project-local setup

Open `/setup` or **Ctrl+S** from home. On a bonded launcher, **s** opens setup for the highlighted
exact single-project session without asking the guide; create a session with **n** first if none
exists. Literal `s` stays text inside inputs. Setup requires an adopted project. Bootstrap leads to
fresh home, where **Ctrl+S** is available.

Opening the screen makes no provider call and no write. Choose **Off**, **Claude** or **Codex** and
press **Enter** to generate a proposal. Off uses the deterministic shared service. Native headless
generation runs in a background worker, and **Esc** can return while it runs. Late results are bound
to the requesting session and cannot replace another session's plan.

The plan list contains a summary and each proposed target: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and
optional `.counterfoil/SETUP.md`. **Enter** drills into scrollable exact diffs, hashes, full plan
digest, project/provider identity, budget, omissions, conflicts, limits and owner recommendations.
At 60×20 and 80×24, detail replaces the list; wider screens show both. Arrow and page keys scroll,
and **Esc** returns one level. **g** returns to provider selection for another explicit generation.

Press **a** to open a separate confirmation field. Enter the displayed 12-character digest prefix
(or the full digest), then press **Enter** to apply that exact plan. Wrong text writes nothing, and
**Esc** cancels confirmation. Counterfoil first saves the complete plan privately under
`STATE_ROOT/setup-plans/DIGEST.json`, then calls the same journaled apply service as the CLI.
Navigation waits for apply to finish. Applying never launches a provider.

If apply fails, the plan stays available. The summary details contain an exact shell-quoted
`counterfoil setup apply PROJECT --plan FILE --expected-plan-digest DIGEST` recovery or retry
command. Resolve the reported condition first. Changed source or target pins need a new preview; do
not edit the old plan or discard a pending journal. The shared recovery service preserves unknown
external bytes and refuses to overwrite them. You can use a saved recovery copy after the TUI exits.

Recovery details:

- Preview-only plans stay in memory until an apply confirmation.
- If saving the private recovery copy fails, apply does not begin and the plan stays in memory.
  Resolve the storage error and confirm again before closing the app.
- Recovery storage rejects symlinks.
- Reopening setup for the same saved session keeps its plan, snapshot budget and recovery command,
  even while a pending journal blocks project loading. This view does not refresh or revalidate the
  plan, and retrying apply still checks the shared service's exact pins.
- Generation replaces the plan and visible budget together.
- Cancelling confirmation restores detail focus, so compact-screen scrolling stays usable.

Setup writes managed local blocks only, and only after confirmation. It does not change owner
mappings, install tools or skills, authenticate, modify home configuration or perform external
actions. Review model-proposed instructions for suitability as well as the exact diff: strict JSON
and hash checks validate structure and freshness, not the wisdom of the proposed text.

## Keys and fallback

| View | Keys |
|---|---|
| Workspace | `r` Resume · `n` default New · `c` Custom · `p` project creation · `f` refresh · `?` help · `q` quit |
| Workspace Work/provider | `Enter` select exact row · `Esc` Workspace · `n`/`c` after preview revalidate and apply |
| Resume | `Enter` exact saved session · `n` provider-free fresh · `b` bootstrap · `m` multi · `/` filter · `Tab` scope · `?` help · `q` quit |
| New session | `Space`/`Enter` choose path · `a` add path · `Tab` purpose · `Enter` create · `Esc` cancel |
| Work | Type question · `/` actions · `Ctrl+N` fresh · `Tab` work · `Ctrl+P` providers · `?` help · `Esc` sessions |
| Bootstrap | `Tab` next field · `Enter` on name creates · `Esc` cancel |
| Context | `Tab` search/list · `Enter` detail · `↑`/`↓`/`PgDn` scroll · `r` refresh · `/` search · `Esc` back |
| Setup | `Enter` generate/inspect · `a` digest confirmation · `g` choose provider · `Esc` back |
| Runtime | Type ordinary work · `/runtime` · `/entity` · `/messages` · `/why` · `Enter` focus/More · `m` migration preview · `a` separate confirmation · `Esc` conversation |
| Focused view | `↑`/`↓` inspect · `Enter` choose · `/` actions · `Esc` return |

`counterfoil --plain` opens the line-oriented shell. Bare `counterfoil` also uses that path if
Textual is missing or input and output are not interactive terminals. `counterfoil tui` requires the
full-screen interface and reports when it cannot start.

For the automatic guide, set `COUNTERFOIL_TUI_GUIDE=claude`, `codex` or `off`. The default tries a
short-lived, tool-disabled Claude call, then an ephemeral read-only Codex call. Native Claude and
Codex launches default to YOLO permissions, and explicit native permission options take precedence;
see [provider launch details](cli.md#provider-injection). The guide's ability to answer does not
establish model compliance with injected instructions.

## Screenshot provenance

The current `17`–`18` SVGs are Textual captures.
[The capture script](../../examples/tui-screenshots/capture.py) generates them from a temporary
synthetic Git project and private state. `17` shows a real managed start preview without applying
it. `18` shows a synthetic blocked lifecycle after a deliberately failing finish-check fixture; it
visualizes a status and does not claim that every failed preview persists a blocker event. The
script does not call the guide, start a provider, use a user project, connect to Orca or use an
external connector. Regenerate the current pair with:

```sh
PYTHONPATH=. python3 examples/tui-screenshots/capture.py
```

The captures show local rendering only. They do not show AI quality, provider receipt or compliance,
remote credentials or publication, semantic acceptance, hosted behavior or Orca layout. The browser
inspector has its own temporary authenticated capture script, and its PNG is likewise only rendering
evidence. See [verification](../reference/verification.md) for the tested boundary and
[limits](../concepts/limits.md) for what Counterfoil does not establish.

## Earlier versions

These captures come from 0.5.0 through 0.7.0 and show the project's earlier name, Astra: `01`–`07`
are from 0.5.0, and `08`–`16` are from 0.7.0 or earlier. They do not show the current Workspace
first screen.

![Saved-session picker](../images/tui/01-session-picker.svg)

*01: saved-session picker.*

![New multi-project session form](../images/tui/02-new-multi.svg)

*02: new multi-project session form.*

![Work screen with the AI guide brief](../images/tui/03-ai-workbench.svg)

*03: work screen with the guide brief.*

![Work screen in a multi-project session](../images/tui/04-multi-project.svg)

*04: work screen in a multi-project session; only the active project's work shows.*

![Evidence view of a saved assessment](../images/tui/05-assessment.svg)

*05: evidence view with a saved assessment and its findings.*

![Work screen at 80 columns](../images/tui/06-compact-workbench.svg)

*06: work screen at 80 columns.*

![Work screen at 60 columns](../images/tui/07-narrow-workbench.svg)

*07: work screen at 60 columns.*

![Resume picker at 112 by 28 cells, showing legacy new and bootstrap keys](../images/tui/08-bonded-launcher.svg)

*08: Resume picker at 112 by 28 cells, with the legacy new and bootstrap keys.*

![Fresh-session home with its no-provider receipt](../images/tui/09-fresh-session-home.svg)

*09: fresh-session home, with its no-provider receipt.*

![Prepared-context inventory](../images/tui/10-project-context.svg)

*10: prepared-context inventory. No source content is executed or interpreted.*

![Bootstrap form, using only an example temporary parent](../images/tui/11-bootstrap-project.svg)

*11: bootstrap form, using only an example temporary parent.*

![Context budget detail](../images/tui/12-context-budget.svg)

*12: context budget detail.*

![Provider-off setup diff](../images/tui/13-headless-setup.svg)

*13: provider-off setup diff, with no provider or apply action.*

![A to B to A runtime conversation at 120 columns, with a compact status pane](../images/tui/14-entity-runtime.svg)

*14: A to B to A runtime conversation at 120 columns, with a compact status pane.*

![Dormant mailbox at 80 columns with pending delivery](../images/tui/15-runtime-messages.svg)

*15: dormant mailbox at 80 columns, with pending delivery and no provider-start claim.*

![Staged-use intervention at 60 columns](../images/tui/16-staged-context.svg)

*16: staged-use intervention at 60 columns, with one recovery action.*
