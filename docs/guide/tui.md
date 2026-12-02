# Counterfoil in the terminal

The TUI opens on a read-only **Workspace** overview. It lists only the current adopted
repository and explicitly registered repositories, with exact project identity, availability,
database state, durable update time, default-loadout state, reason codes, lifecycle counts,
and unknown provider health. Moving the highlight or refreshing does not start a provider,
activate a runtime, write Git state, or create a session. The layout keeps the project list,
selected-project detail, and action hints visible at 60×20, 80×24, and 120×32.

![Synthetic 0.8.0 Workspace start preview with a normalized managed digest field](../images/tui/17-work-session-start.svg)

Captures labeled historical below predate the rename and show the project's earlier name,
Astra.

From Workspace, **r** opens the preserved saved-session picker (Resume), **n** starts a
default managed-session preview, **c** selects a saved loadout or ad hoc package/skill IDs
for a custom managed preview, **p** previews an internal-project creation, **f** refreshes,
and **?** shows a compact key reminder. Selected-project status inspects only that
repository; full Workspace refresh runs off the event loop with one in-flight scan and
one coalesced pending refresh. Cached data shows age, refreshing state and any read error.
A failed read retains prior data and does not silently restore a stale action digest. **Esc** from a picker or form returns to Workspace.
These actions use exact project keys; a changed project selection discards the Work/provider
draft and preview. No provider is launched merely by previewing.

For New and Custom, choose file-owned Work and a provider explicitly. The selected-project
panel then shows the loadout, context supply state, requested-skill states, exact start digest,
and any blocker. Press **n** again to apply a default preview, or **c** again to apply a custom
preview. Apply revalidates the displayed plan; stale source, checkout, or declaration changes
are refused. The TUI does not substitute an unmanaged session if Work or provider is missing.
A skill marked selected or supplied is not provider-confirmed activation; where that evidence
is absent, the display says **activation unknown**. Omitted source bytes remain explicit.
The built-in `counterfoil-work-session` skill is pinned and supplied for managed launch; only a
provider-native event could establish that the provider loaded or used it.

Workspace also counts blocked managed lifecycles, without turning a failed finish preview
into a finish receipt. The current TUI has no finish form: use the explicit
`counterfoil session finish` and `counterfoil session recover` CLI previews, revisions, digests and retry
keys. `local-only` never asserts a remote publish; `remote-required` requires a verified
non-force push before local main advances. Cleanup is separate and retains the finished
work checkout and private state. The capture below shows a synthetic blocked lifecycle
row, not a completed finish or an interactive finish screen.

![Synthetic 0.8.0 Workspace blocked managed lifecycle row](../images/tui/18-work-session-finish-blocked.svg)

The **p** form takes a project ID, slug, display name, and existing content scope. Preview
writes nothing and shows its complete digest. Paste that exact digest to apply; changed
declarations or entry cards refuse the stale plan. A created project reports
`pending-integration` until the operator integrates it. Runtime-v2 projects report
`runtime-v2-worktree-unsupported`; New/Custom do not create a partial worktree or session.

The preserved Resume and prompt-first work views continue to use the same saved session IDs,
assignments, guide, evidence, and native provider boundary described below. Their design
draws on [Lazygit](https://github.com/jesseduffield/lazygit),
[K9s](https://k9scli.io/), [OpenCode](https://opencode.ai/docs/tui/), and
[Gum](https://github.com/charmbracelet/gum); Counterfoil's contract remains exact project identity,
cited evidence, and explicit operator action.

## Open a session

![Historical synthetic Resume picker at 112 by 28 cells, showing legacy new and bootstrap keys](../images/tui/08-bonded-launcher.svg)

Bare `counterfoil` opens Workspace on an interactive terminal with Textual installed. Press **r**
for Resume. If the current directory belongs to an adopted project, that project's saved
sessions appear first there. **Tab** toggles between this project and all saved projects;
`/` filters the visible rows by purpose, path, or ID. **Enter** resumes the highlighted
exact session. The lower detail line shows its full ID and path. Rows are ordered by
recorded creation time; Counterfoil does not claim a session is currently live or recently used.

A valid coordination session appears once in the picker. Its child IDs remain separate internally and can be launched only within their exact project context. Resuming a saved session starts the bounded guide described below; opening a native provider requires an explicit action. Entry does not change the work selected for the next launch.

### Start fresh

The older provider-free fresh-session action remains available with **n** on Resume (the
former launcher), or **Ctrl+N** / `/new` on an active session's home. It is distinct from
Workspace **n**, which previews a managed session with explicit Work/provider and default
loadout. Each legacy fresh action creates a distinct saved ID, even when an older session has
the same purpose. Literal `n` remains ordinary text in inputs. Outside a bonded project,
Resume **n** retains the project chooser: choose a known adopted path or press **a** to
enter one, then submit an optional purpose.

Fresh entry prepares the current project context without calling the AI guide or opening a native provider. Home reports the exact fresh session ID and `context prepared · no provider started`. Ask a question or explicitly choose a provider when ready. A fresh single session started from a coordination child belongs to that active project; the existing coordination session remains available in the picker.

![Historical synthetic 0.7.0 fresh-session home, with its no-provider receipt](../images/tui/09-fresh-session-home.svg)

Press **b** on the launcher to bootstrap a project. Edit the parent directory (initially `~/Projects`) and enter one project directory name. **Enter** on the name creates and adopts a new directory, then creates a fresh session and opens its home without the guide. Existing destinations are refused and the form keeps the error visible for correction.

If adoption succeeds but session creation fails, the form names the created project and the session error. The adopted directory is retained for recovery.
If a database error interrupts adoption, the form names the retained target and shows an exact
`counterfoil init PATH` recovery command to use after resolving the database error.

![Historical synthetic 0.7.0 bootstrap form, using only an example temporary parent](../images/tui/11-bootstrap-project.svg)

Press **m** for a coordination session:

Use **Space** or **Enter** to choose two or more exact adopted paths; **a** adds a path absent from saved sessions. **Tab** moves to the optional purpose and **Enter** creates. Counterfoil validates each project's identity before creating children and refuses duplicates. The current project, when selected, is the first active child. Coordination stores references and an active child ID; it does not merge methods, work, assessments, or permissions.

## Work in one active project

The top lines name the active project, saved session, method revision, and exact work reference for the *next* native launch. The guide reads a bounded view of this child only: session identity, up to 12 listed work summaries, selected work, and a recent assessment with bounded source versions. It runs in the background when resuming an existing session or switching an existing coordination child; fresh entry waits for an explicit question. If it is unavailable, the prompt and explicit actions stay usable.

The visible brief names its source IDs, one suggested next action, and an unresolved limit. The full answer is available through `/` → **Full AI answer**. A guide answer is a proposal; it never selects work, saves a check, records a review, switches project, or launches a provider. The host validates the guide's cited source IDs before showing its answer.

Type a question directly into **Ask Counterfoil**. `/` opens a searchable action picker. **Tab** opens work; moving the highlight inspects a row, while **Enter** explicitly assigns that exact work reference to the next launch. **Ctrl+P** opens the two-choice native provider picker. Native Claude or Codex temporarily owns the terminal; Counterfoil restores its view on exit. `counterfoil codex` and `counterfoil claude` remain direct bypasses from the shell.

At 60 and 80 columns, the interface remains one column. The prompt, assignment, source IDs, limits, and command hint remain visible. A long path or record can be inspected in the focused help or detail view; display shortening never changes the saved identity. The [80-column capture](../images/tui/06-compact-workbench.svg) is included for Orca and terminal-pane comparison.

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
| Claude / Codex | Suspend Counterfoil for the native CLI, then return. |

The evidence view distinguishes a current or stale structural check from a human review. It lists the latest findings and says what the local check cannot establish. A stale check blocks review until an explicit new check; a saved review remains bound to an exact digest. `counterfoil inspect SESSION_ID` provides deeper local chronology. None of these records proves source truth, unseen provider behavior, or external delivery.

In a coordination session, `/` → **Switch project** changes the active child explicitly:

The work list, selected assignment, method pin, assessment, and next guide context are read again for that child through its exact saved `ProjectRef` and private state. Internal context lists only its selected declaration/method/guide. Internal handoff reports the same explicit project-scoped-service refusal as CLI/inspector; it cannot reconstruct main as a fallback. There is no ambient cross-project search or silent transfer of facts.

## Work across Evergreen runtimes

The additive runtime workbench is selected explicitly:

```sh
counterfoil tui --project /exact/canonical/project --invocation SAVED_INVOCATION_ID
```

The project must already be migrated and the exact invocation/principal must be saved.
This entry does not guess the latest invocation, adopt/migrate, construct authority or
launch a provider; main-project identity and replica are revalidated through the facade.
Runtime-v2 records are not automatically attached to the ordinary Workspace session path. Legacy sessions keep the existing
guide and native-launch path; they are not reinterpreted as runtime conversations. The header keeps
project, replica, entity, runtime, invocation, registration, local activation, provider, and
transport evidence separate. In particular, registry `active` means registered and usable, while
`dormant` means no local actor is observed. Neither state proves a provider is running.

Ordinary work and the input remain primary. One visible Counterfoil conversation can contain multiple
immutable invocation segments. Changing focus from A to B and back to A appends attributed
segments; it does not relabel old text, copy private projection content, or claim that one provider
conversation crossed the runtime boundary.

![Historical synthetic 120-column A to B to A runtime conversation with a compact status pane](../images/tui/14-entity-runtime.svg)

The runtime commands are progressive disclosure:

| Command | Effect |
|---|---|
| `/runtime` | Inspect exact runtime and invocation status. Opening it does not activate a runtime. Migration remains a separately previewed and digest-confirmed action. |
| `/entity` | Read a bounded entity page. Highlight is inspection-only; Enter sends Task 9's exact `counterfoil-runtime-focus-request-v1` through the exact saved-invocation facade adapter. Focus preserves existing grants and creates an attributed successor; it cannot grant target-owner edit rights. |
| `/messages` | Read bounded envelopes and delivery states. Viewing does not drain a mailbox or start a provider. |
| `/why` | Inspect projection identity, exact bytes, selected revisions, reasons, freshness, omissions, staged uses, and bounded delivery evidence. It never changes focus. |

Pages show initial loading, retained-row loading, bounded empty, incomplete **More**, complete, and
retryable error states. Opaque cursors are returned unchanged, and a session/focus/filter epoch
discards late results. A dormant target may have durable pending mail without a provider process:

![Historical synthetic 80-column dormant mailbox with pending delivery and no provider-start claim](../images/tui/15-runtime-messages.svg)

Named use gates block only their named consequential operation. The compact intervention names one
operation and one recovery action while leaving ordinary work available:

![Historical synthetic 60-column staged-use intervention with one recovery action](../images/tui/16-staged-context.svg)

The default provider flow is terminal-first and manual. `prepared` means Counterfoil prepared exact local
handoff material. `launcher-accepted` means the terminal launcher accepted the open request; it
does not prove a provider command ran. `provider-unobserved` means no native provider event was
supplied. Authentication, approvals, tools, native history, subagents, compaction, and provider
session identity remain provider-owned and are not recreated in the TUI. A later bounded event may
be displayed only with exact invocation/runtime attribution; absence of such evidence stays
unknown. `terminal prepare` remains a manual preview with `delivery: unknown`; explicit
provider/version terminal opening is a separate strict CLI action and uses the existing
terminal service. Its accepted launcher request still does not start a provider.

Guide cancellation signals the owned process group, escalates if needed and reaps the
direct child before releasing the one-job lock. Cleanup also runs after successful or
failed parent exit, so an owned descendant cannot overlap fallback/replacement work.
Cancellation never invokes provider fallback. Arbitrarily detached descendants remain
outside the independently observed cleanup boundary.

Runtime migration preview and apply never share setup confirmation state. Each operation displays
and confirms its own digest; failure retains the reviewed preview and recovery action. Entity
focus, message send, and provider-native prompts cannot reuse either confirmation.

## Inspect prepared context

Use `/context` or **Project context** in the action palette. The source list uses the shared context inventory service and shows project entry cards, method/guide/manifest sources, and declared context. Search matches source paths, roles, and availability. **Tab** moves between search and list; **Enter** opens the selected detail. At 60×20 and 80×24, detail replaces the list; at 100 columns or wider they appear side by side. **Esc** returns to sources, then home.

Details render project text literally and expose the exact path, role, availability, declared status, SHA-256 digest, modification time in Unix nanoseconds, and current method revision/digest. Arrow and page keys scroll details; **r** refreshes while the list or detail owns focus, and `/` returns to search. Missing entry cards remain visible as unavailable. Invalid or missing declared context follows the shared service's validation and reports a visible inventory error. Prepared local sources do not establish that a provider received, acknowledged, or followed them.
A project context change during collection refuses the inventory; refresh to collect it again.

![Historical synthetic 0.7.0 prepared-context inventory; no source content is executed or interpreted](../images/tui/10-project-context.svg)

## Inspect the Counterfoil budget

The first context row, **Budget and capability evidence**, shows exact UTF-8 prompt bytes,
the `ceil-utf8-bytes-divided-by-4` heuristic, allocation status and the unknown model window.
Search `budget` to reach it. The two-line ledger keeps the Counterfoil measurement separate from
provider-owned context; the provider chooser repeats it. Source details also show byte size
and `embedded`, `represented`, `provider-discovery` or `not-available` transport. Source sizes
overlap and cannot be added to recover prompt size. Availability, selected/required/declared,
loaded/called and applied/validated are separate evidence states; missing evidence is unknown,
not zero or proof that an installed skill was used.

![Historical synthetic 0.7.0 context budget detail](../images/tui/12-context-budget.svg)

## Project-local setup

Open `/setup` or **Ctrl+S** from home. On a bonded launcher, **s** opens setup for the
highlighted exact single-project session without asking the guide; create a session with **n**
first if none exists. Literal `s` stays text inside inputs. Setup requires an adopted project;
bootstrap leads to fresh home, where **Ctrl+S** is available.

Opening the screen performs no provider call or write. Choose **Off**, **Claude**, or **Codex**
and press **Enter** to generate a proposal. Off uses the deterministic shared service. Native
headless generation runs in a background worker; **Esc** can return while it runs. Late results
are bound to the requesting session and cannot replace another session's plan.

The plan list contains a summary and each proposed target: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`
and optional `.counterfoil/SETUP.md`. **Enter** drills into scrollable exact diffs, hashes, full plan
digest, project/provider identity, budget, omissions, conflicts, limits and owner recommendations.
At 60×20 and 80×24, detail replaces the list; wider screens show both. Arrow/page keys scroll;
**Esc** returns one level. **g** returns to provider selection for another explicit generation.

Press **a** to open a separate confirmation field. Enter the displayed 12-character digest
prefix (or full digest), then **Enter** to apply that exact plan. Wrong text writes nothing;
**Esc** cancels confirmation. Counterfoil first saves the complete plan privately under
`STATE_ROOT/setup-plans/DIGEST.json`, then calls the same journaled apply service as the CLI.
Navigation waits for apply to finish. Applying never launches a provider.

On apply failure the plan remains available; summary details contain an exact shell-quoted
`counterfoil setup apply PROJECT --plan FILE --expected-plan-digest DIGEST` recovery/retry command.
Resolve the reported condition first. Changed source or target pins require a new preview;
do not edit the old plan or discard a pending journal. The shared recovery service preserves
unknown external bytes and refuses to overwrite them. A saved recovery copy can be used after
the TUI exits. Preview-only plans remain in memory until an apply confirmation. If saving the
private recovery copy fails, apply does not begin and the plan remains in memory; resolve the
storage error and confirm again before closing the app. Recovery storage rejects symlinks.
Reopening setup for the same saved session retains its plan, snapshot budget and recovery
command even while a pending journal blocks project loading. This view does not refresh or
revalidate the plan; retrying apply still checks the shared service's exact pins. Generation
replaces the plan and visible budget together. Cancelling confirmation restores detail focus
so compact-screen scrolling remains usable.

![Historical synthetic provider-off setup diff; no provider or apply action](../images/tui/13-headless-setup.svg)

Setup only writes managed local blocks after confirmation. It does not change owner mappings,
install tools or skills, authenticate, modify home configuration or perform external actions.
Review model-proposed instructions for suitability as well as the exact diff: strict JSON and
hash checks validate structure and freshness, not the wisdom of the proposed text.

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

`counterfoil --plain` opens the line-oriented shell. Bare `counterfoil` also uses that path if Textual is missing or input/output are not interactive terminals. `counterfoil tui` requires the full-screen interface and reports when it cannot start.

For the automatic guide, set `COUNTERFOIL_TUI_GUIDE=claude`, `codex`, or `off`. The default tries a short-lived, tool-disabled Claude call and then an ephemeral read-only Codex call. Native Claude and Codex launches default to YOLO permissions, with explicit native permission options taking precedence; see [provider launch details](cli.md#provider-injection). The guide's ability to answer does not establish model compliance with injected instructions.

## Screenshot provenance

The current `17`–`18` SVGs are Textual captures generated by
[the capture script](../../examples/tui-screenshots/capture.py) from a temporary synthetic Git
project and private state. `17` shows a real managed start preview without applying it;
`18` shows a synthetic blocked lifecycle after a deliberately failing finish-check fixture.
The latter is a status visualization, not a production claim that every failed preview
persists a blocker event. The script does not call the guide, start a provider, use a user
project, connect to Orca, or use an external connector. Regenerate the current pair:

```sh
PYTHONPATH=. python3 examples/tui-screenshots/capture.py
```

The current images demonstrate local rendering, not AI quality, provider receipt or compliance,
remote credentials/publication, semantic acceptance, hosted behavior, or Orca layout. `08`–`16`
are retained **historical 0.7.0 or earlier** captures; `01`–`07` are **historical 0.5.0**.
They do not document the current Workspace first screen. The browser inspector has its own
temporary authenticated capture script; its PNG is likewise only rendering evidence.
See [verification](../reference/verification.md) for the tested boundary and
[session guide](cli.md) for the full CLI.
