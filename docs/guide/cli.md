# Counterfoil 0.7.0 — one command, a method owned by each project

The current Evergreen runtime operator contract is collected in
[Evergreen runtime operations](runtime-operations.md). It defines one logical,
lazy runtime per Evergreen entity over one replica-local store; the store and per-operation
page limits do not cap project knowledge.

For a visual tour of the current terminal screens, begin with the
[illustrated TUI guide](tui.md). This page is the detailed command and state reference.

From a project directory, including an IDE terminal, zsh, tmux or cmux:

```sh
counterfoil
```

On an interactive terminal with Textual installed, Counterfoil first opens a session chooser.
Resume an exact saved session, or create a fresh single-project or multi-project session.
Each member of a multi-project session has its own project identity, method, selected work,
evidence, and review history. Switching the active project is explicit. Resuming an existing
session can request an automatic guide orientation using bounded facts from that active project
only; its source IDs and unknowns are shown. A fresh or bootstrap-created session does not call
the guide until the operator asks a question. Guide proposals never execute automatically.
Native Claude or Codex launch suspends the TUI and restores it after exit.

The TUI is an optional dependency: install it into the Python environment used to install
Counterfoil with `python3 -m pip install 'textual>=8,<9'`, or install this package with its `tui`
extra. `counterfoil tui` requires it. `counterfoil --plain` keeps the line-oriented shell, and bare
`counterfoil` falls back to that shell if Textual is unavailable or the terminal is noninteractive.
The guide uses a separate tool-disabled Claude invocation and falls back to ephemeral,
read-only Codex when Claude is unavailable. Set `COUNTERFOIL_TUI_GUIDE=claude` or `codex` to
choose one, or `COUNTERFOIL_TUI_GUIDE=off` to keep the deterministic TUI without AI answers.
Session creation in the TUI requires an adopted project; use
`counterfoil init /exact/project/path` first if needed.

When `COUNTERFOIL_SESSION_ID` is set, the chooser is skipped: `counterfoil` on a terminal and `counterfoil tui`
open that Saved session's home with a one-line notice that the launch environment bound it, and
refuse to start when it names a session that is unknown, belongs to another project, or whose
project identity changed. See [Session binding](#session-binding).

## Fast local entry and prepared context

The 0.7.0 lifecycle commands separate new local state from provider activity:

```sh
counterfoil new PROJECT --purpose 'optional local note'
counterfoil bootstrap NAME
counterfoil bootstrap NAME --parent /exact/parent
counterfoil context PROJECT --json
counterfoil context PROJECT --budget --session SESSION_ID [--input-budget-tokens N] --json
```

`counterfoil new [PROJECT]` requires an existing adopted project (default `.`) and always creates a
distinct project-bound session. It does not take the purpose-matched reuse route, ignores
`COUNTERFOIL_SESSION_ID`, and does not open a guide or provider. `counterfoil bootstrap NAME` ensures its parent exists, then exclusively
creates and adopts one new directory under `~/Projects` by default; `--parent` chooses an
explicit parent. It creates no session or provider. Enter the result with `counterfoil new` or `counterfoil`.

`counterfoil context PROJECT --json` is a read-only inventory of the project inputs Counterfoil has prepared
for a later local/provider path: root `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` cards; the
manifest, method, guide, and declared context files. Each source reports its absolute path,
role, declared-context status, availability, SHA-256 digest, nanosecond modification time, and
UTF-8 `size_bytes`. Source transport is explicit: root entry cards are `provider-discovery`, the
manifest and method are `represented`, the guide and declared context are `embedded`, and anything
outside those admitted surfaces is `not-available`. These rows are not an additive prompt total.
Missing entry cards remain `unavailable`; symlinks, non-regular files, and a file changed while
being read are `refused` without a digest. Plain `counterfoil context` keeps its established
project-context JSON output.
The inventory rechecks the project manifest and context digest after collection. If they changed,
it reports an error requiring refresh instead of returning sources with mismatched metadata.

`counterfoil context PROJECT --budget --session SESSION_ID [--input-budget-tokens N] --json` requires
that exact saved session (or `COUNTERFOIL_SESSION_ID`) and refuses one that does not belong to the
project (path, project ID, method source or declaration route) with the shared
[Session binding](#session-binding) refusal.
It renders the same `prompt_for()` text as launch with a fixed UUID-width attachment marker. That
marker represents the byte width of a future native launch ID; it is not a reserved launch ID and
does not create a provider session. The report's `utf8_bytes` is exact for that Counterfoil prompt and
its token value is only `ceil(bytes / 4)`. An optional allocation yields `within-estimate` or
`exceeds-estimate`, never a claim that the full provider context fits.

The report excludes provider system instructions, tool schemas/results, skill catalogs and
bodies, conversation history, later repository reads, and output reserve. Those provider-owned
surfaces remain unknown to Counterfoil. Native launch snapshots retain the complete `context_budget`
report and `context_budget_digest`; their launch receipts retain the same digest and
`context_budget_status`. These fields prove what Counterfoil prepared, not provider attention,
acknowledgment, or compliance.

After an explicit runtime-v2 cutover, a launch also requires a saved invocation authority and
uses one immutable runtime projection instead of the legacy project-context concatenation. The
projection records its governing runtime, exact request, structural and record pins, every
selected or omitted applicable input and its reason, exact UTF-8 bytes, SHA-256 digest, and
provider-owned unknown surfaces before native command execution. `launch-required` overflow
blocks; an omitted `use-required` input blocks only its canonical named use until an exact fresh
supplement receipt exists. Cross-runtime retrieval retains the governing runtime, requires a
stored owner-bound grant, uses exact indexed field queries and bound cursors, and never treats
retrieved text, parentage, subjects, messages, or agent IDs as authority. Legacy and unbound
sessions continue to use `prompt_for()` unchanged.

The first project-bound launch after cutover deterministically creates and saves a root-runtime
invocation principal from the refreshed session identity and registered project runtime before any
provider preparation; it does not infer a persistent agent from a worker label. The launcher only
resolves that exact saved principal and refuses caller-expanded scopes or owners. Projection
receipts also retain scoped membership fences for
current records, unresolved mailbox entries, method/manifest sources, structure, and applicable
parent contracts. Launch revalidates those fences, so a newly applicable required input refuses an
old projection while an unrelated sibling change does not. The complete omission ledger remains
in the immutable receipt; the injected prompt carries only fixed-shape counts and digests. Search-
head backfill is a one-time additive migration with a durable marker, after which record publication
maintains the search row transactionally and search pages use the indexed current-head query after
the store's one-time marker verification.

`/context` presents this report as a searchable budget row alongside the prepared sources;
the native provider picker repeats the exact-byte/heuristic ledger. TUI allocation and model
window remain unknown; use the CLI's explicit `--input-budget-tokens` when an operator has
chosen an allocation. No heuristic status blocks a native launch.

Large declared context can consume most of an input allocation before task evidence arrives.
In the worst case, provider-owned instructions, skill bodies, tools, history, later reads and
output reserve exhaust a model's usable window despite a Counterfoil-only `within-estimate` result.
This can cause truncation, compaction or missing deciding evidence; the report cannot measure
those native behaviors. Narrow context through its owning configuration and review required
evidence explicitly; do not silently omit required evidence to make an estimate fit.

Capability lifecycle is evidence-based: availability is unknown without host evidence;
selected, required and declared are assertions; loaded and called require their own provider
observations; applied and outcome-observed remain separate evidence states. The older generic
`validated` field is not treated as outcome observation. A named or installed skill proves none
of the later states. The TUI displays counts only when supplied evidence supports them.

Prepared means Counterfoil read stable local bytes for an inventory. Supplied means a later Counterfoil
launch receipt recorded those bytes/instructions as passed to a native provider. Observed means
an explicit local capture/log recorded a provider event. None of prepared, supplied, or observed
proves provider acknowledgment or compliance. A fresh session's `context prepared · no provider
started` receipt is therefore intentionally narrower than a launch receipt.

The launcher mirrors these local paths: on a bonded project **n** creates and opens a fresh
session; on home **Ctrl+N** and `/new` use the active project; **b** opens the bootstrap form;
and `/context` opens the prepared-source inventory. Literal `n` remains input text. The bootstrap
form creates/adopts first and then creates its fresh session. If the second step fails, it reports
the retained adopted project and session error so the operator can recover with `counterfoil new PATH`.
If adoption encounters a database error, the form retains the target and shows its exact
`counterfoil init PATH` recovery command for use after resolving the database error.

Bootstrap refuses a destination that already exists, including a file, directory, or symlink, and
checks the created directory identity again before adoption. Session creation uses exclusive
directory creation and retries a generated ID collision without replacing existing session bytes.
These defenses make accidental and cooperating-local conflicts fail closed; Counterfoil still assumes a
trusted local host and does not isolate a hostile same-UID writer, especially after an adoption
identity check has completed.

In the plain shell Counterfoil detects the current project, creates missing local primitives, and
opens that project's session. At the prompt type `claude`, `codex` or `gemini`. To launch immediately:

```sh
counterfoil claude
counterfoil codex
counterfoil gemini
```

These shortcuts, like `counterfoil --plain`, ask the [Session binding](#session-binding) for the
project's Saved session: the one `COUNTERFOIL_SESSION_ID` names, otherwise the project's Standing
session, created when missing.
Headless runs that need their own Work attribution create a session (`counterfoil new --purpose ...`),
select Work on it, and launch with `COUNTERFOIL_SESSION_ID=<id> counterfoil claude -- -p ...`. The named
session must belong to the current project; an unknown or foreign session is refused, never
replaced by the Standing session, including an internal Project's session when the shortcut
runs from the repository root. Unset a stale variable with
`env -u COUNTERFOIL_SESSION_ID counterfoil claude`.

Native options follow `--`, for example `counterfoil codex -- -m MODEL_NAME`. Account setup
stays native. A missing executable is reported; Counterfoil does not install a provider, copy
credentials, change connector registrations or authenticate on your behalf.

Claude and Codex launches from the TUI, plain shell, and direct commands default to their
native YOLO modes: `--dangerously-skip-permissions` for Claude and
`--dangerously-bypass-approvals-and-sandbox` for Codex. This skips native approval prompts;
Codex also runs without its native sandbox. An explicit native permission option after `--`
takes precedence, for example `counterfoil claude -- --permission-mode plan` or
`counterfoil codex -- --sandbox workspace-write`. Gemini and custom adapters keep their native
defaults. The TUI's separate AI guide remains tool-disabled/read-only. Counterfoil still does not
authorize a task or external action just by starting a provider; project instructions and
the user's task remain the source of work scope.

`counterfoil init /path/to/project` explicitly adopts that directory without starting a model.
Repeating it preserves project identity and method revision. Bare `counterfoil` uses the nearest
adopted, Git or package root; from home/filesystem roots it uses a picker. Nested repositories
and package roots do not inherit an outer project's Counterfoil state.
Within a checkout, entry reuses a saved session only when its purpose also matches. A bare
entry has an empty purpose, so it does not resume a prior named inquiry by accident.
Use `counterfoil resume SESSION_ID` when continuing that inquiry explicitly. Project-wide work
records remain owned by the checkout and must be corrected at their owner if they were
recorded under the wrong project.

The existing `counterfoil open`, `counterfoil resume`, `counterfoil --plain`, direct provider, and provider-attach
paths retain their behavior, except that `open` now follows the [Session binding](#session-binding).
Without `--purpose`, `open` honours `COUNTERFOIL_SESSION_ID` (an unknown or foreign session is refused,
never replaced by the Standing session; unset it with `env -u COUNTERFOIL_SESSION_ID counterfoil open ...`)
and otherwise reuses or creates the Standing session. A non-empty `--purpose` selects that
purpose's Standing session explicitly, so the environment cannot override it. `open --source`
always creates a fresh unbound session and ignores the environment. Use `new` when a distinct ID
is required.
`resume SESSION_ID` returns to that exact saved session, while `--plain` retains the
line-oriented shell and its explicit provider prompts.

To create or attach a tmux terminal, use `counterfoil open . --terminal tmux --web`. Inside an
existing tmux or ordinary terminal, `counterfoil` is sufficient. Ctrl-B then D detaches tmux
without stopping its worker. `counterfoil resume SESSION_ID --terminal tmux` returns to a saved
session. `--terminal cmux` creates a cmux workspace. Typing `tmux` alone does not invoke Counterfoil.

## Session binding

Every command that acts on a Saved session asks one rule which one, the **Session binding**.
It replaced per-command variants that disagreed about precedence, about what "belongs to this
project" means, and about wording. It selects an existing Saved session, and creates one only
when the entry's intent says so. It never creates a Managed work session, writes lifecycle
receipts, resolves launch policy or records a runtime Invocation. A **Standing session** is the
one reusable Saved session per project and purpose that a project-addressed entry reuses, or
creates when none exists; a Work checkout's managed Saved session is its Standing session.

### Precedence and belonging

The first source that names a session wins:

1. **Attached shell.** Inside a Counterfoil shell, that shell's own session.
2. **Explicit ID.** `--session SESSION_ID`, or the command's `SESSION` argument.
3. **`COUNTERFOIL_SESSION_ID`.** Every Counterfoil launch exports it into its worker's environment, so a
   worker's own commands act on its own session: a binding made at launch, not an ambient guess
   made at read time. An empty value counts as unset.
4. **The entry's intent**, when none of the above names a session.

An attached ID and a different explicit ID are refused as an attached conflict; an explicit ID
beats the environment without conflict. A named ID is never replaced by a fallback: when it is
refused the command stops. In particular a mismatched `COUNTERFOIL_SESSION_ID` never falls back to the
Standing session ([ADR 0003](../design/adr/0003-launch-environment-binds-never-falls-back.md)).

When an entry targets a Project, a session belongs to it only if its repository path, Project ID,
method source (`project`) and declaration route all match the current Project. An internal
Project's session must also match its private state root and Replica ID. A legacy session saved
without a Project belongs to none, so Project-addressed entries refuse it when it is named and
skip it when nothing names one. Session-addressed commands have no Project target and check only
that the session exists and can be read, so old sessions stay usable there. A session saved for
an earlier Project ID of the same place (after a re-adoption, for example) is refused as
`project-identity-changed` when named and skipped when nothing names one. Reuse of the Standing
session then creates a new one, and the stale session stays listed in `counterfoil sessions` without
a mark.

### Intents and the entries that use them

An entry's intent says what to do when nothing names a session:

| Intent | Fallback | Used by |
|---|---|---|
| Reuse standing | The Project's Standing session for the purpose, created under a store-wide lock so concurrent entries share one. An internal Project is refused: Counterfoil does not invent its session. | `counterfoil claude`, `codex`, `gemini` and `run`; `counterfoil --plain` and the plain fallback of bare `counterfoil`; a project typed at the welcome prompt; `counterfoil open PATH`; `work select` and `work clear` when no session is bound |
| Create fresh | None. Always creates one project-bound session; attached, explicit and environment IDs are ignored. | `counterfoil new`; new, bootstrap and multi-project creation in the TUI |
| Existing only | The sole matching session. Several are refused as ambiguous and listed. With none: no session for a Project target, and `no-sessions` without one. | `resume`, `attach`, `status`, `inspect`, `serve`, `stop-inspector`, `observe` and `worker` (no Project target); `work`, `check`, `review` and `handoff` (current Project); TUI startup and the welcome prompt, only when `COUNTERFOIL_SESSION_ID` is set |
| Require explicit | None. | `counterfoil context --budget` and `counterfoil setup propose`; `work list`, which needs no session but checks one that was named |

- `open` with a non-empty `--purpose` selects that purpose's Standing session explicitly, so the
  environment is not consulted. `open --source` is not a binding decision: it always creates a
  fresh unbound session and ignores the environment.
- With a Project target and no session, `check`, `review` and `handoff` act on none, and
  `work select` and `work clear` ask again with reuse standing.
- Concurrent reuse of one Standing session is safe: a second entry finds the first one's session
  instead of creating a duplicate.

### TUI and the welcome prompt

`counterfoil` on a terminal and `counterfoil tui` honour `COUNTERFOIL_SESSION_ID`, so they agree with
`counterfoil --plain` whenever it is set.

- A session of the entry Project opens that session's home directly, with a one-line notice that
  the launch environment bound it. With no entry Project (for example from the home directory)
  any readable saved session binds, as with `counterfoil resume`.
- An unknown, foreign or identity-changed session refuses startup with the same refusal and
  wording as provider entry (`Counterfoil: ...`, exit 1) before the screen renders. The TUI never falls
  back to the chooser.
- Explicit actions inside the TUI (choosing a listed session, creating a fresh session,
  bootstrapping, opening a multi-project coordination) are explicit selections that the
  environment does not override. A listed session that has vanished is refused with the same
  wording.
- `counterfoil tui --project PATH --invocation ID` ignores the environment.
- The welcome prompt (bare `counterfoil` outside any project) opens the named session's shell, or
  refuses, instead of prompting. Without the variable it is unchanged.

Without `COUNTERFOIL_SESSION_ID`, plain entry and the TUI still differ by design: plain entry reuses or
creates the Standing session, while the TUI shows its chooser and never picks one for you.

### Refusals

A refusal prints `Counterfoil: <message>` on stderr and exits 1. It carries one of nine stable kinds
(the refusal is a `ValueError` subclass with `.kind`), so embedded callers and tests branch on
the reason instead of matching English. An entry run with `--json` (`setup propose`,
`context --budget`, `check`, `review`, `handoff`, `work list`, `worker list`) also prints the
kind on stdout as the one-line error object `{"error": "<kind>", "schema":
"counterfoil-cli-error-v1"}`, so a script branches on `error` and still gets the message on stderr.
The message names the source that supplied the ID (the attached shell, `--session`, or
`COUNTERFOIL_SESSION_ID`) and gives that source's recovery step. For an ID from `COUNTERFOIL_SESSION_ID` it
always spells out `env -u COUNTERFOIL_SESSION_ID counterfoil ...`.

| Kind | When | Recovery |
|---|---|---|
| `unknown-session` | The named ID is malformed (wrong format, path separators) or not saved in this state directory. | `counterfoil sessions` lists them; name one. |
| `unreadable-session` | The session file exists but cannot be parsed. Counterfoil leaves it untouched. | `counterfoil sessions`, then pick another. |
| `foreign-project` | The named session belongs to another Project, is a legacy session bound to none (the message says so), or is an internal Project's session named from the repository root. | Name a session of this Project (`--session`, or resume one), or launch from the Project that owns it; the message names its path. |
| `project-identity-changed` | The session was saved for an earlier Project ID (internal Project: Replica ID) of the same place. Named IDs only. | Name a session saved after the change. |
| `ambiguous` | Nothing names a session and several match (several saved sessions without a Project target). The message lists the candidates; Counterfoil does not choose for you. | Name one with `--session ID` or `COUNTERFOIL_SESSION_ID`. |
| `attached-conflict` | `--session` differs from the attached shell's session. | Drop `--session`, or run the command outside that shell. |
| `explicit-session-required` | `context --budget` or `setup propose` got neither `--session` nor `COUNTERFOIL_SESSION_ID`. | `counterfoil sessions`, then pass `--session ID`. |
| `no-sessions` | No Project target and the state directory holds no saved sessions. | `counterfoil open /path/to/project`. |
| `internal-project-needs-explicit-session` | An entry that would reuse the Standing session targets an internal Project (`work select` or `work clear` with nothing bound). | Name a session with `--session ID` or `COUNTERFOIL_SESSION_ID`; `counterfoil sessions` lists them. |

Tests and docs rely on these message phrases, so they stay stable: "is not saved in ... run
counterfoil sessions", "Session belongs to a different project", "Project identity changed", "Counterfoil
does not choose for you" and "This shell is attached to session ...".

### Escaping a stale `COUNTERFOIL_SESSION_ID`

There is no flag that ignores the environment. To run one command without it, use
`env -u COUNTERFOIL_SESSION_ID counterfoil ...`; to clear it for the rest of a shell, run
`unset COUNTERFOIL_SESSION_ID`. Where a command accepts `--session`, that ID outranks the environment
without conflict. Otherwise launch from the Project that owns the session.

### Behaviour changes

Moving every entry onto the binding changed these operator-visible behaviours.

- **An internal Project's session used from the repository root is refused as a foreign
  Project (provider and plain entry).** A Provider worker bound to an internal Project's Saved
  session that ran `counterfoil claude`, `codex`, `gemini`, `run` or `counterfoil --plain` from the
  repository root used to launch the main entry into that session, because the session's stored
  path is the repository root. The binding now refuses it as `foreign-project` and the message
  names the Project that owns the session. Launch from that Project or unset the variable.
- **Main-path `work`, `check`, `review` and `handoff` compare the Project ID.** They used to
  compare it only for an exact project reference, so a command run at the repository root
  accepted an internal Project's session. It is now refused as `foreign-project` whether the ID
  came from an attached shell, `--session` or `COUNTERFOIL_SESSION_ID`. A legacy session saved without a
  Project is refused as well: a shell attached to one now fails `check`, `review`, `handoff` and
  `work list` with "not bound to any Project" where they used to act on it. `work select` and
  `work clear` already refused it.
- **The TUI and the welcome prompt honour `COUNTERFOIL_SESSION_ID`.** `counterfoil` on a terminal,
  `counterfoil tui` and the welcome prompt used to ignore it. They now bind it, and refuse to start on
  an unknown, foreign or identity-changed session instead of showing the chooser (see
  [TUI and the welcome prompt](#tui-and-the-welcome-prompt)).
- **`counterfoil open PATH` honours it unless `--purpose` is given.** It used to ignore it, so an
  unknown or foreign session is now refused instead of being skipped. `open --source` and
  `counterfoil new` still ignore the environment.
- **Refusals name their source and recovery.** A malformed ID reads
  `Invalid session ID 'a/b' from COUNTERFOIL_SESSION_ID; run counterfoil sessions, or unset it with
  env -u COUNTERFOIL_SESSION_ID counterfoil ...`. A session file that cannot be parsed is an
  `unreadable-session` refusal instead of a raw parse error. An unknown session given to
  `context --budget` or `setup propose` reads "is not saved in ..." instead of raw OS error text.
  `work select` on an internal Project with no session now says it is an internal Project and
  names `--session` and `COUNTERFOIL_SESSION_ID`.
- **Deciding which session to use records no runtime Invocation.** Provider and plain entry and
  the review, check, handoff and `work list` commands used to resolve launch policy to make that
  decision, which wrote a runtime Invocation in a runtime-v2 project even for a read. The binding
  no longer does, so the review, check, handoff and `work list` reads record none. Opening the
  shell, launching a provider, `context --budget` and `setup propose` still resolve launch policy
  themselves after binding and can record one.

### Embedded callers

The binding takes the launch environment as an explicit mapping and never reads the process
environment; only the CLI edge passes `os.environ`. `project_cli.enter`,
`project_cli.dispatch`, `review_cli.dispatch`, `setup.propose_setup` and `cli.welcome` require
it as a keyword-only `environment` argument. `tui.run_tui` takes it optionally, and a caller
that passes none (`None`) gets an empty mapping, so no `COUNTERFOIL_SESSION_ID`.

## Managed work-session journal boundary

The managed work-session lifecycle is additive to the saved session. A newly created managed
`session.json` has a validated `work_session_id`; existing saved sessions keep the field absent and
their bytes unchanged. Managed creation requires an existing journal whose project ID and exact
project path match the adopted checkout, and one managed work session can bind only one saved
session. The saved session's ID, project path, project ID, and managed binding cannot be changed
through `Store.update()`. A legacy session with no binding is `legacy-unmanaged` for presentation
purposes; absence is not evidence of a managed attempt or a safe finish.

The private external state contains one journal per work-session ID under
`<state-root>/work-sessions/<id>/events/`. Each committed revision is a separate, mode-`0600`
canonical JSON file named `00000001.json`, `00000002.json`, and so on. Files carry a lower-case
SHA-256 digest of their canonical content and the previous event's digest. The journal validates
the complete ordered chain on every read; a missing, changed, or unsafe file refuses the read.
The optional `.generation` index is updated only after the event file and events directory are
synced. It is a change hint, never the source of lifecycle truth. A malformed index is rebuilt
from committed event files on the next append or exact retry; index repair failure does not revoke
an already committed receipt. An interrupted unnumbered staging file is ignored by readers and
cannot become a success receipt. A directory with no numbered first event is not listed as a work
session; an exact retry can publish a complete matching staged first event only after validating
and fsyncing that private regular stage file.

The lifecycle store accepts an expected revision, request digest, and retry key for each append.
One exact replay returns its original receipt; another request with the same key conflicts. The
derived states follow `planned → provisioning → active → quiescing → ready → integrating →
candidate-ready`; `local-only` proceeds through `integrated-local`, while `remote-required` must
pass through `publishing` first. Both paths may reach `finished` only from `integrated-local`.
Blockers and recovery are separate event-derived conditions, and explicit `abandoned` is never
`finished`. `abandoned` accepts no later lifecycle events; `finished` accepts only an explicit
cleanup receipt. These values and journal mechanics provide the persistence boundary; a provider
exit or successful check is not a finish transition.

### Isolated Git start

An adopted Git project can start managed work only with a committed `work_session` policy in
`.counterfoil/project.json`. Its policy names the exact integration branch, `local-only` or
`remote-required` publication, the remote when required, and at least one finish check. The
selected `file:` Work record must be Git tracked within the declared file owner. A fallback/private
Work owner returns `private-owner-not-portable`; any `runtime_contract` returns
`runtime-v2-worktree-unsupported`. No checkout-local `.counterfoil/state` bytes are copied.
Preview and apply compare the exact working manifest bytes to `HEAD:.counterfoil/project.json`; a clean
Git status alone does not authorize an uncommitted or `assume-unchanged` policy edit.

```sh
counterfoil session start PROJECT --work file:work/item.json --json
counterfoil session start PROJECT --work file:work/item.json --apply \
  --expected-digest DIGEST --retry-key KEY --json
```

Preview returns a read-only `counterfoil-work-session-start-plan-v1` with `ready`, exact Git and Work
pins, a canonical digest, and a generated retry key. Use the displayed digest and key together
for apply. Passing `--retry-key KEY` on preview reproduces the same proposal while its inputs
remain unchanged. A fresh preview without that key intentionally proposes a new work-session ID.
The ID also pins the exact source checkout and Git common-directory identities, selected Work
ref and bytes, policy digest, and external state root. A retry from another clone cannot receive
or resume the original checkout's receipt, even when both clones share a project ID.
Optional `--integration-ref`, `--publication`, and `--remote` values can confirm the committed
policy; they cannot change it. A blocked preview returns findings and exit status 1.

Apply journals the planned identity and provision intent before creating a branch, worktree,
replica, or saved session. It uses branch `counterfoil/<work-session-id>` and checkout
`<state-root>/worktrees/<project-id>/<work-session-id>`, based on the pinned integration commit.
The new saved session is rooted at that checkout and carries the immutable managed ID plus the
selected Work ref. The active receipt pins the committed policy digest and checkout, Git common
directory, branch, commit, and replica identities. An exact retry returns the same receipt or
resumes a published provision intent after a crash; conflicting bytes are preserved for recovery.
Immediately before active publication, apply rereads the managed checkout identity, branch, HEAD,
clean status, committed manifest, exact Work bytes, and replica identity. A late edit leaves the
provisioning evidence for recovery rather than publishing an active receipt.
For `remote-required`, preview observes the remote without fetching. Apply journals intent, fetches
outside lifecycle locks with a non-force refspec, then revalidates local and observed remote refs.
Start does not push, launch a provider, or claim integration or finish.

### Read-only workspace status service

`workspace_status(state_root, entry_repository)` returns frozen repository and project rows.
The current adopted entry checkout appears with zero saved sessions. Additional repositories
appear only after `preview_registry_change(state_root, "register", repository)` followed by
`apply_registry_change(plan, expected_digest=plan.digest, retry_key=KEY)`; removal uses the same
preview/apply contract. The private `workspace-registry.json` lives under the external session
state root, never under a registered repository. Each row pins the exact checkout and Git common
directory identity. An exact retry returns its original receipt; changed input or a stale plan is
refused. A missing, swapped, or malformed registered checkout is shown as unavailable, and one
invalid registry row does not hide valid rows. Status never scans directories for repositories.

Project rows identify the repository, project, checkout, and checkout replica separately, so
linked checkouts of one Git repository have distinct keys and sessions are counted only for their
owning checkout. They expose typed availability reasons, database validation state, the newest
durable record or lifecycle-event revision and timestamp, that revision's replica ID (or explicit
`unknown` provenance), default-loadout state, and managed-session counts by lifecycle bucket.
Contributing replica IDs remain visible with their counts. Reads use existing declarations and
immutable read-only SQLite connections; opening the overview creates no project, database,
SQLite WAL/SHM sidecar, replica, session, or provider process. A database with a live WAL is
`wal-unobserved` and makes no potentially stale record-freshness claim; a valid empty database
has no last-data timestamp. Missing private database state is reported as `not-created`. Provider
and external-owner health remain `unknown` without adapter evidence. An internal declaration
absent from the main project's authorized integration ref is `pending-integration`; if that
policy is missing, uncommitted, or disagrees with its integration tree, integration state is
`unknown`, not inferred from a working policy edit or feature HEAD. The committed integration-tree
root manifest must pass strict duplicate-key, schema, and policy validation against
its pinned committed tree, including owner paths; a feature-checkout-only owner cannot
authorize a `valid` internal declaration. Default-loadout status
validates context sources with the same bounded, no-follow reader used for launch resolution;
only a genuinely absent optional file is omittable, while invalid existing optional content
is unavailable. A main project with a runtime-v2 contract reports
`runtime-v2-worktree-unsupported` for managed start.
An early planned work session without a durable repository association is reported as
`work-session-unattributed` at workspace level until a later event supplies that association;
it is never assigned to a repository by matching project ID alone.

### Workspace and managed-entry CLI

The new CLI commands are adapters over the status, registry, project-creation, loadout, and
managed-launch services. They do not create a separate mutation path. Use `--json` for a
versioned `{schema, result}` response; failures instead return `counterfoil-cli-error-v1` with a
sanitized `error` code. Human output retains availability, `unknown` health, `local-only`
publication, source omissions, and readiness findings. A status read needs no saved session:

```sh
counterfoil workspace status --entry REPOSITORY --json
counterfoil workspace repository register REPOSITORY --json
counterfoil workspace repository register REPOSITORY --apply --expected-digest DIGEST --retry-key KEY --json
counterfoil project list --repository REPOSITORY --json
counterfoil project create --repository REPOSITORY --name Holiday --json
```

Project creation previews the proposed declaration and entry-card bytes without publishing
them. Apply requires the preview's `project_id`, `retry_key`, and digest with the same name,
slug and scopes; the resulting declaration is still `pending-integration` until committed.
`loadout list` and `loadout show ID` select `--repository` and optional `--project-id`/
`--replica-id`. `loadout save --file REQUEST.json --expected-revision N --retry-key KEY`
accepts an exact `counterfoil-loadout-save-request-v1` object containing `definition` and
`packages`; apply adds `--apply --expected-digest DIGEST`. Keep the JSON preview as a file
to replay an already-applied exact save with `--plan-file PREVIEW.json` and the same digest
and retry key. The CLI never prints copied source text in a resolution or launch preview.

`counterfoil session new --repository REPOSITORY --work REF --provider codex --json` previews a
managed default-loadout start; New cannot select another saved loadout. `session custom`
uses either `--loadout ID` for a saved choice or repeated `--package ID` and `--skill ID`
for an ad hoc selection without saving it. These forms cannot be mixed. Both require
`--apply --expected-digest DIGEST
--retry-key KEY` for mutation, support exact `--project-id` and `--replica-id`, and return
`work-required` or `provider-required` before any fallback session is made. The current CLI
requires an explicit provider; a future TUI may supply its separately configured selection.
An unready preview retains its findings and exits nonzero. Existing `counterfoil session start`
remains provider-free; `counterfoil resume SESSION_ID` still selects that exact saved session.
For an exact retry after source bytes have changed, add the preview's
`--work-session-id ID` to the apply command; this reads the private immutable launch
intent and verifies the selected repository, project, Work, provider, selection,
digest, and retry key. It also revalidates the source checkout/common-directory identity
and any started checkout/replica before returning an old receipt. Edited source bytes do
not reselect newer context or spawn twice; a replaced checkout or replica is stale.
Malformed private intents produce a typed JSON refusal without starting a session.
### Checked finish and publication

Finish uses the exact source `ProjectRef`, managed work-session ID, saved session, work checkout,
replica, committed start-policy digest, and Git common-directory identity. The selected Work must
have a committed, clean named work branch. Preview reserves quiescence in the lifecycle journal so
a concurrent launch cannot cross it. Active/unknown Counterfoil workers, an unacknowledged external
worker, and an unresolved launch reservation block finish. A dirty or non-owning main checkout,
changed policy/source pins, stale main, conflict, or failed configured check also blocks it.
Direct legacy provider launches of a managed saved session reserve a starting worker and recheck
the `active` lifecycle state under the repository lock before spawning; finish rereads the saved
worker list under that lock. Unmanaged legacy sessions keep their existing launch path.

```sh
counterfoil session finish WORK_SESSION_ID --project REPOSITORY --json
counterfoil session finish WORK_SESSION_ID --project REPOSITORY --apply \
  --expected-digest DIGEST --expected-revision REV --retry-key KEY --json
counterfoil session recover WORK_SESSION_ID --project REPOSITORY --json
counterfoil session recover WORK_SESSION_ID --project REPOSITORY --apply \
  --expected-digest DIGEST --expected-revision REV --retry-key KEY --json
counterfoil session cleanup WORK_SESSION_ID --project REPOSITORY --json
counterfoil session cleanup WORK_SESSION_ID --project REPOSITORY --apply \
  --expected-digest DIGEST --expected-revision REV --retry-key KEY --json
```

For an internal project, repeat its exact `--project-id ID` on every command. Finish preview may
create a session-owned detached candidate worktree and append check evidence, but never advances
local or remote main. Its read-only structural assessment is serialized in the external lifecycle
journal; it does not create a candidate `work.db` or decide semantic acceptance. Every committed
policy check runs as an argument vector with the candidate as its cwd, a timeout, bounded output,
and a digest receipt. The candidate is built from current main, required remote main, and the frozen
work head without changing the work branch. A second session whose main has advanced needs a new
candidate and fresh checks.

`recover` selects finish recovery when the session has a durable finish intent; otherwise the
existing managed-launch recovery remains available. `--finish` explicitly selects finish recovery.

Apply requires the preview's canonical digest, lifecycle revision, and stable retry key. It
journals intent before publication. `remote-required` uses a normal non-force push first and
verifies the remote ref before advancing local main through its exact clean owner checkout; a
rejection leaves local main unchanged. `local-only` explicitly reports that no remote publication
was attempted or proven. A crash can be retried only against its durable finish intent; recovery
checks exact Git and lifecycle evidence rather than guessing from provider exit or repeating a
merge commit. If the remote accepts a push but its response is lost, an exact remote-ref check
proves that same candidate; it does not create a second integration commit. Cleanup is a separate
digest-pinned operation that removes only clean temporary candidate worktrees whose creation-time
directory, `.git` marker, and Git worktree-metadata identities still match the durable receipt.
The finished work checkout, branch, and `.counterfoil/state` remain intact and the
receipt says `checkout-retained-private-state`.

Set `COUNTERFOIL_WORK_SESSION_WRITES=disabled` to stop managed start, launch, finish, recovery-apply, and
cleanup-apply before mutation; status and journal reads remain available. This switch does not
delete existing branches or worktrees. The bundled `counterfoil-work-session` skill can orient an agent
to the shared previews, but direct Git merge/push/cleanup is not its authority. Managed prompts
supply its exact bytes and SHA-256 and record `supplied`; Counterfoil does not claim a provider loaded or
followed it. The installer copies the skill with the standalone package and records its digest,
without writing provider-home configuration.

## Project ownership

| Path | Responsibility |
|---|---|
| `.counterfoil/project.json` | Project ID, pinned method version, owner bindings, optional provider adapters |
| `.counterfoil/METHOD.md` | Operating method, learned review rules and record workflow |
| `.counterfoil/method.json` | Current WS clauses and revision history |
| `.counterfoil/state/work.db` | Private SQLite fallback primitives and relationships |
| `.counterfoil/.gitignore` | Keeps runtime database and lock out of Git |
| `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` | Managed entry blocks appended to existing instruction text |

Existing project-declared registry, graph and ledger owners are mapped rather than replaced.
Missing primitives use SQLite: work,
evidence, claim, inquiry, change, handoff, review, learning, reuse and shared-resource
accounting. Records have revisions, idempotent write keys and explicit graph links.
Validation checks structure and required evidence declarations, not truth or authorization.
SQLite is this implementation's fallback, not a WS00–WS05 conceptual requirement.

An existing `.counterfoil/work.db` is referenced without opening or migrating it. Arbitrary lane
or graph layouts need explicit owner bindings; directory names alone do not establish their
meaning. Interrupted initialization keeps a private `.counterfoil/.adoption.json` recovery journal;
retry resumes only unchanged original or planned files. Changed partial files and missing or
edited managed entry blocks are reported for reconciliation, never silently overwritten.
New adoptions append navigation links between the three root entry cards; existing adopted
cards remain valid and are not rewritten to add navigation.

Other existing local stores can be bound by project-relative paths in the manifest. Their
write workflows stay authoritative. Counterfoil does not introspect remote databases or migrate
unknown schemas automatically. Each project retains its own method and learning; no central
cross-project knowledge pool or automatic global learning promotion is created; that phrase is
legacy-v1 terminology, not a runtime-v2 lifecycle.

Method files can travel with the repository. Private runtime records are local to the
checkout and ignored by Git. SSH into the same checkout sees the same database; another
machine needs an explicitly selected handoff for private work. A clone's private work is
not synchronized automatically.

Direct internal projects declared under `.counterfoil/projects/<slug>/project.json` retain the
repository's Git owner while selecting their own method, file scope, replica identity,
and `.counterfoil/state/projects/<project-id>/work.db`. Scoped owner validation accepts a
SQLite binding only for that selected database and file bindings only inside the
declared content scope. Unmapped primitive owners use that same selected fallback
database. Assessment and review metadata use the selected database;
their saved IDs and Work IDs can coincide across projects without merging histories.
Internal assessment input descriptors live under the selected declaration's
`review-inputs/` directory. Main-project recursive owner listing omits internal
content scopes. An absent internal database remains absent on read; an explicit
replica identity by itself does not initialize primitive records.
Saved internal sessions are created with the selected project reference and pin its
private state root and checkout replica ID. Native launch, attach, shell Work commands,
inspector Work reads/checks, inspector state and shell status recover the selected
reference from the saved project identity and revalidate its replica before reading
project owners. Associated native logs acquire the session's project ID for read-time
assessment only; an explicit different project ID is refused and saved associations
are not rewritten. Main observer traversal excludes internal content even when a main
owner declares a broad parent directory. Replacing a replica at the same
path cannot adopt an older session; an older internal session without a replica pin must
be started again. Main project `Path` session calls and legacy main-session reads retain
their existing behavior, including an error when the main fallback database is missing.
Internal launch budget checks measure the exact rendered prompt using saved-session metadata;
they do not borrow the main project's source inventory. A main-declared context
file inside an internal content scope blocks both project creation and later main-context
reads, so it cannot enter a main launch. Owner-scope comparison normalizes
case and Unicode components, then confirms that the scope prefix is the same
filesystem directory before excluding internal content from main listing.

Internal project creation has two service calls: `preview_internal_project(repository,
request)` returns the exact proposed declaration, method, guide, entry-card changes, and a
SHA-256 digest without writing; `apply_internal_project(repository, request,
expected_digest, retry_key)` requires that exact digest and a stable retry key. The request names
a stable project ID, slug, display name, and existing repository-relative content directories.
Creation refuses duplicate IDs/slugs, ambiguous or escaping scopes, symlinks, a 129th child
entry under `.counterfoil/projects/` (even if undeclared), and a missing adopted main project. The
complete project directory is staged and published atomically; a private intent journal
recovers an exact retry after a crash, including
missing or byte-prefix partial staged files. Root `AGENTS.md`, `CLAUDE.md`, and
`GEMINI.md` route from the launch snapshot's selected project identity. A main launch uses the
root method and manifest; an internal launch uses its named declaration and method, without
another project's context.

Creation returns `pending-integration`: it makes no commit, Git ref update, remote publication,
provider launch, or managed session. Review and commit the new tracked declaration directory on
the authorized integration branch through the normal Git workflow.

Managed internal start is available through
`counterfoil session start REPOSITORY --project-id ID --work file:PATH --json`, followed by
`--apply --expected-digest DIGEST --retry-key KEY`.
An uncommitted internal declaration returns `project-not-integrated` before a branch, checkout,
replica, or saved session is created. The committed root manifest remains the sole work-session
policy owner; internal declarations cannot override its integration ref, publication mode, remote,
or required checks. The internal v2 plan journals exact root manifest, internal declaration, and
file-owned Work bytes and source path identities, plus the selected project, planned branch,
checkout path, and replica ID. Work must be inside the internal content scope and match the
committed `HEAD` bytes in both source and new checkout. The new checkout creates only the selected
internal replica namespace; private databases are not copied. Omitted `--project-id` retains the
main-project v1 start plan, identity, and receipt shape. Runtime-v2 projects still require an
explicit portable handoff before managed start.

Main managed start reads the root manifest directly. A malformed sibling declaration does not
block a main start with no declared main context. For an internal start, uncommitted declaration
bytes are rejected as `project-not-integrated` before the declaration is parsed. A missing Work
file binding returns `private-owner-not-portable`. On recovery after worktree creation, ignored
private state is inspected before replica or saved-session creation and again before activation:
only the selected internal replica file may be present. Unexpected main, sibling, or selected
database bytes are left in place for explicit recovery and no active receipt is published.

### Context loadout service

The project-owned loadout service is available to the new `counterfoil session launch` command.
The existing TUI entry and provider-free `counterfoil session start` command retain their current
paths. Main projects with no
loadout declarations retain a virtual `default` built from their current project context,
without a manifest write. Internal projects require an explicit default before resolution.
For a managed virtual default, preview reads source checkout bytes while rendering the planned
managed checkout path as `Project root` in the pinned text. Apply rechecks the source and
requires the new checkout to resolve to those same exact bytes before provider spawn;
direct context reads continue to name their actual checkout.

Declarations live only in the selected project's `project.json`: `context_packages` is a map
of package IDs to `{display_name, purpose, revision, sources}`, and `loadouts` is a map of
loadout IDs to `{display_name, purpose, revision, package_ids, requested_skill_ids}`. A source
is `{source_id, path, required, transport}` with `transport` set to `supplied` or
`discoverable`. `default_loadout_id` names one loadout when the map is nonempty. The schema
rejects unknown fields, nested packages, duplicate IDs, unknown package references, invalid
paths and scope escapes. Context files use the existing `.md`/`.txt`, 16,000-byte UTF-8 rule;
the resolver accepts at most 64 distinct source IDs and an explicit source-byte allocation no
larger than 512,000 bytes.

`resolve_loadout(ref, selection, byte_limit=...)` reads bounded regular files without
following links. The frozen resolution pins exact bytes, SHA-256, file identity, and each
selected package ID and revision in declared order. A same-byte package revision edit changes
the resolution digest. Supplied sources also retain their decoded text. Required bytes are
allocated first. An unavailable or over-budget optional source gets an omission receipt; a required one stops
resolution. Discoverable files are visible in the working tree but carry no copied prompt
text and do not count as supplied. Requested provider skills are selected only; provider
activation stays unknown until provider-owned evidence is available. `fully_loaded` requires
all context supplied and confirmation for every requested skill. The pure
`render_loadout_input` function renders only text pinned in the resolution and reports the
exact rendered byte count and digest; it does not reread source files.

To save a reusable definition, `preview_save_loadout` uses the selected project reference,
the expected loadout revision, and a stable retry key to produce a digest-pinned preview.
`apply_save_loadout` rechecks declaration and source pins, including every package being saved,
under the project lock. It writes a private retry journal, atomically replaces the selected
declaration, and fsyncs its directory. On first save it also fsyncs the parent of each new
private journal directory before writing the journal. An exact retry resyncs that parent if a
previous attempt stopped after creating the directory, then returns the same receipt. An ad hoc
package/skill selection resolves without saving. Later edits do not alter an earlier resolution;
the managed-launch snapshot persists its rendered prompt and receipt.

### Loadout-bound managed provider launch

With an explicit eligible Work, `session launch` previews a source-bound managed start plus
selected provider and loadout. The preview contains the plan digest, retry key, source digests,
and omissions; it does not print copied source text. Apply requires the displayed values:

```sh
counterfoil session launch REPOSITORY --work file:work/item.json --provider codex --json
counterfoil session launch REPOSITORY --work file:work/item.json --provider codex \
  --apply --expected-digest DIGEST --retry-key KEY --json
counterfoil session recover WORK_SESSION_ID --json
```

`--project-id ID` selects an internal project. `--loadout ID` selects a saved revision;
repeated `--package ID` and `--skill ID` form an ad hoc selection without saving it.
`--context-byte-limit N` bounds selected source bytes. The root committed manifest still
owns Git policy. Runtime-v2 and private-only Work retain their start refusals before any
managed launch intent or provider process. The earlier `session start` command continues to
create only a worktree, replica, and saved session.

Apply writes an immutable private intent, completes the exact managed start, pins loadout
bytes in the saved session, reserves a launch, atomically publishes a v2 immutable instruction snapshot,
then records `spawn-requested` before creating a provider process. It rechecks source,
checkout, declaration, command, and working directory immediately before spawn. Two
concurrent exact retries can publish only one spawn request. A crash before that request
can resume the exact intent if pins remain fresh; after the request, an uncertain
interruption remains non-respawning and requires observation. A synchronous process-creation
`OSError` instead records digest-bound `spawn-failed` no-process proof and matching saved
launch failure; recovery reconciles only that exact proof. A recorded PID is considered running only
when its captured kernel start identity still matches. An initially missing fingerprint
remains unknown; a mismatch of a captured fingerprint or definite absence is stopped.
Managed and legacy launches share frozen `LaunchCorrelation`, clearing all ten inherited
Counterfoil legacy/runtime correlation names before setting only the exact current session,
launch, project, Work and method values. The terminal launcher clears the same inherited
set before supplying its six explicit runtime bindings. Optional missing IDs stay absent; no task/customer identity is inferred from names or paths.
The final ACTIVE check, process creation and probe, spawned journal event, and saved PID
association share the repository lifecycle lock with finish quiescence. A concurrent finish
therefore waits until the worker is registered, or the launch refuses before spawning.
An existing saved managed session uses its pinned loadout and prompt inputs on later
attachments even after project files change; legacy v1 session readers still work. Before an
attachment or external-worker association, Counterfoil rechecks the pinned checkout directory,
Git repository/branch, selected project route, and replica identity. Source bytes stay pinned,
but a replaced checkout or replica cannot receive them. Main managed launch ignores a malformed
unrelated sibling declaration; valid sibling content scopes still protect main sources.
An exact retry syncs the snapshot directory even when the final file already matches, so an
interruption after publication cannot advance to spawn with an unsynced directory entry.
Main project-reference validation rereads the checkout's replica identity before private
database access without parsing sibling declarations. Interrupted or concurrent snapshot
publication never exposes a partial final file. An uncleared lifecycle blocker or recovery
requirement refuses before consuming the one
`spawn-requested` event.

Requested skills begin as `selected`. Counterfoil does not infer native skill activation from
provider process creation. `fully_loaded` requires all context supplied and provider-owned
confirmation for every requested skill. Optional omissions keep a visible receipt and
prevent the context-fully-supplied label. External workers retain their native provider
identity and can be registered without claiming Counterfoil control. To record an operator's
observation that one has stopped, use `counterfoil session quiesce --session SESSION_ID
--launch LAUNCH_ID --observed-state not-running --expected-revision REV --retry-key KEY`.
This appends a separate quiescence declaration; it does not kill a process or invent a
provider process probe. Running and unknown states are refused.

## Provider injection

Legacy project-bound launches reread current project policy. A v2 managed saved session uses
its pinned resolution instead. Every launch records the exact supplied prompt, project identity,
method digest and revision. Claude uses an appended system prompt; Codex an initial prompt;
Gemini its documented interactive initial prompt. Project entry files also expose the method
when opening native CLIs directly, subject to their instruction discovery and trust rules.

The method checks scope, valid baselines and controls, actual capability loads, evidence
limits, ownership of corrections and learning fit on reuse. It is an operating method, not
model weights, scheduling or universal permission enforcement. Invoke relevant lanes and
tools; a dormant lane does not need to run merely to fill a checklist.

For another CLI, add an explicit adapter to the existing manifest's `providers` object:

```json
{"my-agent": {"command": ["my-agent", "--message", "{prompt}"]}}
```

Then use `counterfoil run my-agent`. Exactly one argument is `{prompt}`. Commands are argument
vectors, not shell snippets. Custom adapter semantics need validation; unsupported native
log capture remains marked unavailable. Ordinary browser ChatGPT has no local process here;
use the project's explicit portable handoff workflow. Tools and credentials do not travel.
Custom executables are trusted project configuration, not isolated programs. Explicit native
permission and tool options remain native; Counterfoil reserves prompt and recorded identity options.

## Records and method revisions

```sh
counterfoil records schema
counterfoil records put --file record.json
counterfoil records list --kind inquiry
counterfoil graph
counterfoil context
```

The schema command prints exact fields and choices. Records use `id`, `kind`,
`expected_revision` (0 for new), `write_key`, `body` and `links`. An identical retry returns
the original receipt. Conflicting keys, stale revisions and unknown graph targets reject.
Writing a primitive mapped to an existing file owner rejects with its owning path.

`counterfoil records` is the legacy v1 fallback contract. Existing adopted projects and
saved sessions continue to use it until an explicit runtime migration. Preview the
complete v2 mapping without mutation, then apply only the exact returned digest:

```sh
counterfoil runtime migrate
counterfoil runtime migrate --apply --expected-digest SHA256_FROM_PREVIEW
```

The migration creates `.counterfoil/state/runtime-v2.db` before publishing the revised
method, guide, and manifest pointer. It preserves `.counterfoil/state/work.db` as a
read-only legacy source. Each mapped revision's isolated legacy metadata retains the
decoded historical body/status and the exact source body and record UTF-8 bytes plus
SHA-256 digests. New v2 writes require explicit scope, semantic classification,
provenance, applicability, uncertainty, and correction references; their JSON objects
reject non-string keys rather than coercing them. Classification does not grant authority.
Candidate/promoted/retired are not v2 lifecycle fields.

Preview pins the directory-validated replica identity and exact `replica.json` bytes,
the raw saved-session file inventory and its cooperative generation, and canonical
planned records and edges. Malformed, unreadable, or unsafe session files are blocking
omissions, not silently skipped. An incomplete session directory or a session whose saved
project path no longer resolves also blocks; a resolvable different project is safely
excluded. Apply holds the project/state/session locks through the final manifest publication.
Recovery verifies every published record and edge prefix against that plan, including each
retry receipt's exact canonical result, authority, legacy metadata, and the revision timestamp
independently pinned from the legacy source's `created_at`; changing the record and retry copy
together still fails recovery.
It resumes the complete logical target and rechecks replica/session pins immediately before
the manifest pointer. The shared session lock covers cooperative session creation and update;
direct hostile filesystem mutation remains outside the trusted-local-host boundary.

If `.counterfoil/state/.runtime-migration.json` exists, project-bound launches and both
legacy and v2 writes stop. Recover with the same apply command and original digest.
Do not delete or edit the journal or either database manually. Unbound sessions keep
their captured v1 policy and cannot write v2 project state until explicitly bound.
Project-bound sessions resolve the new method and runtime-contract pointer on their
next launch while their earlier immutable launch snapshots remain unchanged. After
cutover, a separately validated marker in the complete v2 database keeps the legacy
writer disabled even if the manifest is later missing, symlinked, unreadable, or invalid;
the marker is published only after complete record/edge verification and accompanies an
exact canonical receipt bound to the plan, project, replica, runtime entity, and migrated
counts. The receipt also pins the exact legacy database bytes and canonical digests/counts for
records, heads, authority rows, retries, and edges. The legacy writer recomputes both the v1
mapping and the v2 target before accepting that evidence. The exact canonical project runtime
entity must remain present, while valid entity runtimes registered later do not invalidate the
proof. An empty initialized schema or a self-declared metadata/entity/receipt combination is not
accepted as cutover evidence, so pre-cutover v1 projects stay writable.

Use `counterfoil method show` to inspect policy. To change the six WS clauses explicitly:

```sh
counterfoil method apply --file revised-method.json --expected-revision 1 --reason 'Improve inquiry controls'
```

The inspector's Edit process saves a draft for project-bound sessions and prints its local
`counterfoil method apply --session SESSION_ID --expected-revision N` command. Applying checks
project freshness. `counterfoil method discard --session SESSION_ID` discards the saved draft.
Existing workers retain their launch snapshot; later launches load current project policy.
Updating the application does not silently rewrite a project's adopted method version.

## Observation and existing sessions

```sh
counterfoil sessions
counterfoil inspect SESSION_ID
counterfoil attach SESSION_ID claude
counterfoil discover /path/to/project
counterfoil open /path/to/project --provider claude --source /absolute/session.jsonl --no-shell
counterfoil observe SESSION_ID claude /absolute/session.jsonl --launch LAUNCH_ID
```

`observe` without `--launch` connects a log that carries no work or worker identity, and
assessment ignores it. `--launch` binds it to a saved launch receipt, so the log inherits
that receipt's work reference and native session ID instead of being matched by guesswork.

Work observation reads at most 80 JSON files per snapshot: the declared work root first,
then newest first. `status` names omitted files and counts additional observation issues.
Valid JSON under an observed root that is neither a work record nor `*.counterfoil.json` is
counted as data within the limit, not reported as a broken record. An empty or bounded
list is not evidence of complete project coverage.

For a declared contract ledger, a row with a pre-2026-09-17 `id` field still names that
contract. A row with a nonempty `contracts` list names one event associated with each ID;
rows with no usable contract identity remain unsupported and retain their line number.
A contract's document is read from the latest row's `source`, so an older row's historical
path is not treated as a current missing file.

### Workers started outside Counterfoil

A lane worker is often started by something else — a multiplexer pane, a headless
`claude -p`, an in-process subagent. Counterfoil did not compose that worker's instructions and
never claims it did; what it can own is the identity binding and the log that follows from
it:

```sh
counterfoil worker register --session SESSION_ID --provider claude \
  --provider-session-id 60f8b200-9bdf-4fe3-a2e4-32b434deb168 \
  --vehicle cmux-lane --work file:work/example.counterfoil.json \
  --lane measurement --role analyst --pane wB:p4
counterfoil worker list --session SESSION_ID --json
```

`--vehicle` is one of `cmux-lane`, `headless`, `subagent`, `external`. For `claude` the
native log path is derived from the project and the declared session ID; for `codex` pass
`--log`, and the binding is refused unless that log's header carries the same ID for this
project. Work, lane and role default to the session's current selection. One provider
session ID binds once: a second registration of the same worker is refused, naming the
launch that already owns it, so a restarted or duplicated dispatch cannot rebind ownership.
The receipt records `instructions_supplied: false` and
`instruction_status: supplied-by-external-launcher`; `worker list` reports the liveness of
such a worker as `unobservable`, because Counterfoil never held the process and its own launcher
does.

A worker can bind itself without typing its session ID:

```sh
counterfoil worker register --session SESSION_ID --self --vehicle headless --role operator
```

`--self` uses `CLAUDE_CODE_SESSION_ID` when the provider exports it
(`identity_source: provider-environment`), but only when that session's log is an exact
match for this project or is not written yet; a log that is corroborated, heuristic or
unresolved is refused. Otherwise it binds the one session whose recorded working directory
is this project or a subdirectory (Codex: the project root), updated in the last 10 minutes
(`identity_source: unique-recent-session`). If any other session for the project, of any
confidence, was updated in that window, `--self` refuses rather than guess; `--provider`
narrows the sessions considered. Anything else is refused with exit code 2. The refusal
lists the candidates and the explicit `--provider-session-id` command. `--self` never
binds a heuristic or corroborated match. The receipt adds `identity_source`,
`match_confidence` and `workspace` (`fingerprint`, `relative_cwd`, or `null` outside a Git
checkout).

`counterfoil discover [project] [--json] [--all] [--provider claude|codex] [--since 7d]` lists
native sessions with a confidence for each:

| Confidence | Meaning |
|---|---|
| `authoritative` | The log records a selected-owned cwd without an intervening foreign owner or excluded internal content scope |
| `corroborated` | The recorded directory is a worktree of, or another clone of, this repository |
| `heuristic` | No working directory was found; the Claude folder name matches this project |
| `unresolved` | None of the above; shown only with `--all` |

The newest-300 discovery cap does not limit exact exported
`CLAUDE_CODE_SESSION_ID` validation. That independent bounded exact-filename lookup checks
owned identity and refuses unsafe, unreadable, ambiguous or foreign logs; a genuinely absent
new log can retain the explicit environment identity. Discovery reads the newest 300 logs per provider, 64 KiB from the head and 256 KiB from the
tail, and parses only identity fields and title lines. Message bodies are never parsed.
Skipped files are counted, not hidden. Human output is one row per session (provider, short
ID, update time, confidence, title), an `omitted:` line with the skip counts, and any
`warning:` lines, with control characters in log text stripped; `--json` prints `sessions`,
`omissions` and `warnings`. The repository fingerprint is
`rfp1:` + HMAC-SHA256 of the normalized remote under a private per-user key
(`$XDG_STATE_HOME/counterfoil/fingerprint.key` or `~/.local/state/counterfoil/fingerprint.key`, mode
0600), so a published fingerprint cannot be reversed by hashing known remote URLs.

Explicit-source observation does not initialize the target. Historical unbound sessions
retain session-only revisions; they are not silently migrated. Use cwd entry for a new
project-bound session. Observing an already-running model cannot inject instructions into it.
The inspector covers all six WS and the declared structural owner formats. It does not
contain a client adapter or infer a domain from a directory name.
Calls and reviews retain provenance and do not certify semantic acceptance. Hidden reasoning
and common credential patterns are excluded/redacted. Gemini and custom native log schemas
are not implemented in this version.

## Install and verify

```sh
python3 -m counterfoil_session.install            # refuses a dirty source tree
python3 -m counterfoil_session.install --allow-dirty
python3 -m counterfoil_session.install --no-skills
counterfoil doctor
ruff format --check counterfoil_session session_tests
ruff check counterfoil_session session_tests
python3 -m unittest discover -s session_tests -v
python3 -m unittest discover -s tests -v
```

Each install also places the bundled `counterfoil-work-session` skill where each installed
provider discovers skills natively: `$CLAUDE_CONFIG_DIR/skills` or `~/.claude/skills`, and
`$CODEX_HOME/skills` or `~/.codex/skills`. A provider whose config directory is missing is
reported `provider-absent`, and nothing is created for it; so is a relative
`CLAUDE_CONFIG_DIR` or `CODEX_HOME`, which cannot be resolved. A `.counterfoil-managed.json`
marker records the bytes Counterfoil wrote. Counterfoil updates its copy only while the directory holds
exactly the two files it wrote, unmodified. A skill with the same name that you own, Counterfoil's
copy after you edit it, or Counterfoil's copy after you add a file to it, is left in place and
reported (`conflict`, `locally-modified`); move it out of the skills directory (or delete it)
to let Counterfoil install its copy. Writes are staged in the same directory and renamed into
place, so a crash leaves a complete old or new copy. A leftover that holds exactly Counterfoil's two
files (and is named like Counterfoil's staging names) is removed by the next run; any other
leftover, partly written or partly removed, is left in place for you to delete. If a file
appears in the previous copy during an update, that copy is kept and the reason names its
path. Concurrent installs are not supported: they can misreport an outcome but never lose
user data. An empty directory created at the target in the instant before the rename can be
replaced. The app receipt records each provider's `outcome`, `path` and `sha256` under
`skill_installs` (`null` with `--no-skills`). A skill
outcome, receipt-write failure or target-resolution error never fails the app install;
it prints a `warning:` line. Placement is not activation: it shows the bytes are
there, not that a provider loaded or followed them.

The install receipt (`install-receipt.json`, format 2) records the source git revision,
branch and working-tree status alongside the version. An installation from a tree with
uncommitted changes is refused: the installed copy could not then be tied to any revision
that was tested. `--allow-dirty` performs it anyway and stamps
`installed_from_dirty_tree: true` with the changed paths, so the weaker claim stays visible
rather than being implied by a version number. A source that is not a git checkout records
`source_status: unversioned` — the absence of a VCS is not evidence that the copy matches
anything. The previous application copy remains at `<prefix>/share/counterfoil/previous`.

### counterfoil doctor

`counterfoil doctor` checks what Counterfoil owns and names the owner command for each failure. A plain
run writes nothing (with or without `--json` or `--probe`). It never checks provider auth,
login or accounts, and never starts a model:

```sh
counterfoil doctor                                    # check lines, then any repair plan
counterfoil doctor --json                             # one counterfoil-doctor-v1 object
counterfoil doctor --probe                            # also each found provider's --version (5 s)
counterfoil doctor --repair --expected-digest DIGEST  # apply exactly the reviewed plan
```

The checks run in this order:

- `runtime`: Python 3.11 or newer, the Counterfoil version, the project state root and the user
  state dir.
- `executables`: git, claude, codex, gemini, tmux and cmux. A missing git fails; a missing
  provider, or a failed `--probe`, warns.
- `install`: the receipt next to the running package (format 2, same version); the marked
  shim; `counterfoil` on PATH resolving to that shim, or a small text wrapper (regular file, at most
  64 KiB) that names the shim path, with `$HOME`, `${HOME}` or `~` accepted for the home
  directory (doctor only reads it, never runs it). Running from a source checkout warns.
- `source-drift`: the receipt's source revision against that checkout's HEAD.
- `skills`: the placement plan for each provider, from the same decision the installer makes
  (see the skill paragraph above). A missing or outdated Counterfoil copy fails and has a repair;
  `conflict` and `locally-modified` warn and are left alone; `provider-absent` is ok.
- `state-dirs`: each state root is a real directory you own with no group or other
  permission bits.
- `fingerprint-key`: the per-user key passes its reader.
- `project`: inside a Counterfoil project, the manifest loads, the bridges are intact and the
  method is current.
- `interrupted`: pending adoption, setup, method-upgrade or runtime-migration journals,
  each reported with its owner command and never replayed.

A check whose dependency failed shows `skip` with the reason. That an executable is present
does not show account or connector access. That a skill is placed does not show a provider
loaded it.

Doctor has four repairs:

- place Counterfoil's skill copy through the installer, which still refuses a user-owned or
  edited copy;
- clear the group and other bits of a state directory (owner bits are never widened);
- create a missing fingerprint key (exclusive create, mode 0600);
- clear the group and other bits of the key.

Everything else is report-only: a symlinked or foreign-owned state directory; a key with the
wrong owner, length or type; a state directory without all three owner bits (rwx, for
example 0500 or 0600) or a key without owner read (for example 0200), which the owner cannot
use (the check names the `chmod 700` or `chmod 600` command to run, and while the user state
dir is in that state or unsafe doctor prints no digest, because a repair would be refused); a conflicting or edited skill; a failed project or interrupted
journal (run the named owner command). The key is never regenerated or overwritten. Doctor
never follows a symlink when it chmods or creates. It deletes only its own files (the
journal, its journal and key temp files) and, through the skill installer, directories that
hold exactly Counterfoil's two skill files and partial staging directories.

**The plan and its digest.** When a repair is available, doctor prints the plan and its
`plan_digest`, the sha256 of the plan's canonical JSON. Each step records what its check saw
(skill digests, or the `lstat` mode, owner and inode), so any change on disk changes the
digest. Repairs need the digest: `--repair` runs only when `--expected-digest` equals the
digest computed now (or resumes a journaled plan that hashes to it; see Resuming). If it
is missing or differs, doctor writes nothing, prints the current
plan and exits 2. With nothing to repair there is no digest, so `--repair` exits 2 as well.

**The lock and the journal.** A repair holds an exclusive lock at
`<user state dir>/doctor-repair.lock`; a second repair started meanwhile exits 2. The state
dir is opened once without following a link and must be a real directory you own; the lock
and the journal are created relative to that descriptor. A lock path that is a symlink or a
directory, or a journal that cannot be written at first, refuses the repair with exit 2. A
later journal write or removal that fails is reported as `journal_error`, the journal is
kept and the remaining steps still run. It keeps a 0600 journal, `counterfoil-doctor-repair-v1`, at `<user state dir>/doctor-repair.json`. Just before
each step, doctor runs that step's check again:

- the check already passes: `already-done`;
- the recorded precondition no longer holds: `changed-since-plan`, and nothing is written;
- otherwise the step is applied and checked again: `repaired` or `failed`.

A failed or changed step skips the steps that depend on it. Chmods go through a descriptor
opened without following symlinks, after the owner and inode are rechecked. A repair that
fixes the `skills` check works like `counterfoil install`: it never overwrites a copy you own or
edited.

**Resuming.** If a repair is interrupted, run the same `--repair --expected-digest DIGEST`
again. A partial repair changes the fresh plan, so the journal keeps the full plan: doctor
accepts the digest when the fresh plan matches it, or when the journal's `plan_digest`
equals it and its stored plan hashes to it. A journaled step is run only when the current inputs could plan it
themselves (a state root, the key, or a provider's skill dir); otherwise the whole resume is
refused with exit 2. Every step is rechecked now, so steps that
already finished report `already-done`. A journal from a different plan is reported and
replaced. Doctor deletes the journal once every step is `repaired` or `already-done`. The
only other deletions are the skill installer's: it sweeps directories that hold exactly
Counterfoil's two skill files and removes the old copy when it updates its own.

**Output and exit codes.** `--repair` prints each step's result, then a fresh check report;
with `--json` it prints one `counterfoil-doctor-repair-result-v1` object. The exit code is 0 when
no check fails (a `warn` never fails the run), 1 when any check fails, and 2 for a refused
repair or a usage error. After a repair, the code comes from the fresh report.

Python 3.11+ and standard SQLite are sufficient for the plain shell; the TUI adds the
optional Textual dependency above. Installation uses
`~/.local/share/counterfoil/app` and `~/.local/bin/counterfoil`; the latter must be on PATH. `--prefix`
selects another installation root. Execution metadata, launch snapshots and inspector
credentials live at `~/.local/state/counterfoil`, keyed by session and project path.
The private `.project-sessions.lock` serializes first-session selection and creation there.

The inspector binds authenticated HTTP to 127.0.0.1. Use SSH port forwarding remotely; no
public relay or voice service is installed. `counterfoil stop-inspector SESSION_ID` stops only
that inspector. `counterfoil inspect` checks the authenticated server's application version;
an older or original versionless inspector is stopped through its authenticated endpoint
and replaced before returning its new URL. Unknown or newer versions refuse automatic
replacement. Failed shutdown does not start another server. Native workers and session
records stay intact; open the newly printed URL after an application update.

Fixture tests prove argv, cwd and supplied instructions, not model obedience or connector
health. Gemini is currently absent here; its adapter is documented and fixture-tested.
Verification, reviews and preservation receipts were kept as local files under the ignored
`outputs/` directory and are not published.

The 2026-09-06 installed build also passed a native Claude synthetic activation: four visible
Read calls opened the task and project method files, with matching identity/revision and no
write or connector calls. The full delivery record is a local, unpublished receipt.

## Work, explicit checks and review-bound handoffs

The CLI and resumed interactive shell expose the same project-bound commands:

```sh
counterfoil work list --json
counterfoil work select file:work/example.counterfoil.json --lane measurement --worker analyst
counterfoil check --read-only --json
counterfoil check --input-template
counterfoil check --input .counterfoil/review-inputs/example.json --json
counterfoil review --work file:work/example.counterfoil.json --json
counterfoil review --work file:work/example.counterfoil.json --assessment assessment:EXACT_ID \
  --verdict accepted-with-gaps --reviewer 'Named reviewer' \
  --rationale 'Explicit limits and unresolved findings for this continuation' \
  --expected-digest EXACT_ASSESSMENT_DIGEST
counterfoil handoff preview --budget 256000 --json
counterfoil handoff pack --output handoffs/next-worker.json --budget 256000
counterfoil handoff verify --file handoffs/next-worker.json
counterfoil work clear
```

### Which session these commands act on

`work select`, `work clear`, `check`, `review` and all three `handoff` actions use the
[Session binding](#session-binding) for the current Project: the attached shell's session, then
`--session SESSION_ID`, then `COUNTERFOIL_SESSION_ID`, which every Counterfoil launch exports into its
worker's environment. That is an explicit binding made at launch, not an ambient guess made at
read time. When none is named and more than one session is bound to this project, the command
refuses and prints the candidates with their creation times; it does not pick the first. With
none named and none bound, `check`, `review` and `handoff` act on no session, while
`work select` and `work clear` reuse or create the project's Standing session (an internal
Project is refused). Inside a resumed shell the attached session wins, and a `--session` naming a
different one is refused as an attached conflict rather than silently redirected. A project-wide
`counterfoil work list` needs no session at all, but a session named explicitly is still checked
against the project before the listing is read. A named session must belong to this exact
Project, Project ID included even for a main-path target, so an internal Project's session or a
legacy session saved without a Project is refused as a foreign Project.

Replace the example reference/IDs with listed owner work and the saved assessment's
actual digest; `handoffs/` must already exist and the output filename must be new.
`check` defaults to the selected work and persists unless `--read-only` is supplied.
Its text output names findings, owners and next corrections; proven blocking errors
return exit code 1. `--input-template` emits a source-pinned descriptor without any
writes. Save it explicitly under `.counterfoil/review-inputs/`, populate its `checks` using
the documented check schema, then apply it with `--input`. This keeps strict domain
record schemas unchanged. No descriptor is automatically applied.

`review` without a verdict inspects the latest saved assessment and its decision.
A mutation requires reviewer, rationale and expected digest. Unqualified acceptance
refuses errors and material questions; accepted-with-gaps retains unresolved findings
and limits. Neither grants permission for external action. A newer assessment or
changed source/method needs its own explicit review before another current handoff.

The exact UTF-8 JSON envelope includes method, metadata, mandatory source/evidence
content and optional omission descriptors. The default 256,000-byte transport budget
is configurable, and includes all envelope overhead. Required evidence is never
truncated to fit. Redacted required evidence blocks packing even with a qualified
review. Preview explains overflow/missing review; pack refuses and preserves existing
files. Verify checks exact canonical bytes against current saved review/source/method
state. A copied packet still needs the corresponding project identity and local saved
assessment to be verified; it is not an independent authorization or a state importer.

Work/lane/worker selection affects subsequent launch prompts and receipts. Old launches
and old unassigned logs stay unchanged. Explicit launch-linked native logs carry work
and separate Counterfoil launch/native session identities. Only matching native events
inherit that work association; manual sources remain unassigned. Old launch-linked
source formats can be read through their own saved receipt without rewriting them
or borrowing the current selection. Related work records' required file dependencies
and their transitive evidence remain mandatory and freshness-pinned in handoffs.
A resumed shell uses its saved project and session even when started in another
checkout. Native tool permissions and
provider arguments retain their existing behavior; checks run only when requested.

## Explicit method upgrades

New projects adopt method version 2.1.0. Existing projects retain their pinned method
until an explicit preview and apply:

```sh
counterfoil method upgrade --json
counterfoil method upgrade --apply --expected-revision 1 --expected-digest EXACT_PREVIEW_DIGEST
```

The preview includes exact file changes and any conflicts. Apply preserves custom
content around the known unchanged 2.0.0 base clauses and guide. Unknown or edited
base content requires explicit reconciliation; it is never silently overwritten.
A fresh preview of an already-current method is an explicit no-op. Old expected pins
cannot apply after the method changes. Existing worker instruction snapshots stay intact.

Method/guide/manifest replacement uses the project lock and a durable recovery journal.
On a write failure, originals are restored. An interrupted rollback blocks policy reads;
retry the explicit apply with the interrupted operation's original revision/digest to
recover and retry. If external edits no longer match either journaled version, recovery
stops and preserves them for reconciliation. These guarantees cover cooperating Counterfoil
readers; native processes retain their own reads and permissions.

## Inspector work review

The scoped workstream read service accepts an exact project reference and explicit
work scope, then captures typed Work, Evidence, Claim, Inquiry, Change, Handoff,
Learning, Review, Reuse, and Resource owners. It keeps shared context and native
sources lacking an exact saved launch association separate from work-owned items.
Each page reports six streams with enumerated, eligible, returned, omission reasons,
and `has_more`; an enumeration or byte ceiling leaves the total unknown. Selected
and directly declared references are read first. Before the capture ceiling,
file discovery alternates declared roots and admission alternates root/schema
groups; SQLite record heads alternate primitive kinds in one read snapshot.
Nonregular owner files, invalid direct fragments, and malformed typed schemas
are explicit omissions, never promoted into typed evidence. A direct dependency
owned by another work retains `other-work` ownership alongside its
`declared-dependency` relation; a directly cited `shared:true` owner without
a stated `work_ref` remains `project`-owned, and one without an explicit owner
remains `unknown`. Captured
items are then paged deterministically without duplicate IDs across workstreams,
owners, and types. Its authenticated cursor is tied to
repository, project, replica, scope, page size, source pins, and membership heads;
changed bytes or record revisions stale the cursor. This backend service is separate
from the legacy `/api/state` observer and never changes the saved work selection.

The authenticated `GET /api/workstreams` route serves those pages from the exact
saved session's project/replica and requested Work. It rejects a mismatched
project, replica, work-session ID, out-of-scope file Work, or signed cursor
before opening native source bytes. Missing native project/replica fields are
bound only when an immutable saved launch receipt matches the source provider,
path, and Work; otherwise the candidate remains unattributed metadata. The
route accepts an explicit `scope=project` compatibility projection. It does
not call `/api/state`, select Work, refresh source-change bookkeeping, or
invoke a provider.

The inspector also exposes authenticated, read-only `GET /api/workspace`,
`/api/project`, `/api/loadouts`, and `/api/loadout`. Each requires the exact
repository, project, and checkout IDs from the selected `WorkspaceProjectKey`;
`replica_id` is required when that project has a replica and otherwise omitted.
`/api/loadout` adds one `loadout_id`. Query fields, Host, Origin, and token are
strictly checked. The workspace read serializes only that selected project row,
even if the local registry contains other repositories or a sibling declaration
is corrupt. Loadout detail reports the versioned resolution and source pins
without copied context text. These reads create no project, registry entry,
saved session, launch, or Git change. The selected project must still be a
verifiable Git checkout; a legacy non-Git session retains its older Work detail
but receives `identity-mismatch` for these scoped reads.

Primitive-shaped file Handoffs use `counterfoil-handoff-record-v1`. The pre-existing
`counterfoil-handoff-v1` identifies a different object: the canonical review-bound
packet produced by `counterfoil handoff pack`. When its directory is declared as a
Handoff owner, the projection accepts that packet in WS04 only if its structure,
self-seal, project/work identity across the embedded review and work snapshot,
repeated method pins, and each admitted or omitted evidence source-pin copy
validate against the captured pin list. This is a
captured owner assertion, not a fresh verification of the persisted assessment,
review, or underlying sources; `verify_handoff()` performs that stronger check.

The existing `/api/state` observer remains a project-wide compatibility overview.
Its 80-record and 180-item bounds remain in force, and its new `legacy-capped`
coverage label explicitly marks totals unknown. A selected work's scoped page does
not infer Change or Learning from wiki text, or Handoff from a work `next_action`.

In the inspector, the evidence-scope strip starts at the saved Work only as an
initial view. Choosing another Work in **Work & review** changes only the
browser's read scope; **Saved work** and **Project context** switch views
explicitly. Six workstream tabs show `N captured`, `N of M`, or `N captured;
total unknown` from server coverage. **Load next captured page** uses the
server cursor, with no browser-side slicing of a capped event list. Shared
project context and unattributed inputs remain separate from work-owned items.
The session map and chronology are labeled legacy project context rather than
selected-work evidence. A changed scope discards stale in-flight page results.
If the saved project identity cannot be verified (including a legacy non-Git
project), the scoped page is unavailable: the inspector clears prior scoped
counts and evidence instead of showing zero captured. The Work & review owner
details and legacy project context remain visible. Resume a Git-backed project
and refresh to retry the scoped read; the API still rejects the unverified
project reference before reading native source bytes.

Open **Work & review**, then choose an existing owner work record. The index is bounded
to 500 records; it never selects arbitrary work. The launch-assignment strip always
shows the separate saved work, lane and worker for the next provider launch. Viewing
another work has no assignment effect. Use `counterfoil work select` or `counterfoil work clear`
explicitly in the project terminal to change that assignment.

The view reads current source pins and saved assessment history without creating an
assessment. It retains your chosen historical receipt as sources refresh, showing its
capture date, exact digest, method revision and stale reasons. Source/version differences
remain visible. Six concurrent WS rows separate owner declarations, public observations,
structural assessments and explicit whole-assessment review. Expand a row or filter work
nodes, findings, events, dependency links and source pins. A finding opens the correction
owner, next action, and captured source context; no generic domain editor is provided.

**Check current work** explicitly persists a new assessment through the same engine as
the CLI. For unadopted or legacy unbound sessions the action is **Check without saving**;
it creates no project paths and cannot record reviews. Existing domain ownership remains
authoritative. Where strict owner schemas cannot carry typed checks, the view shows
the exact session resume command and `check --work REF --input-template --json`,
and lists matching project-local
`.counterfoil/review-inputs/NAME.json` descriptors. Prepare and save those through the terminal
and existing owner workflow. Select an exact descriptor before checking; nothing is
silently selected or applied. Checking validates its project/work/method/source bindings,
and the resulting receipt exposes its exact path, source pin and owner-assertion provenance.
Missing typed checks remain questions; Counterfoil does not infer semantic checks from prose.

**Record review** requires an explicit verdict, reviewer and rationale against the exact
selected saved assessment digest. Errors or material questions block unqualified
acceptance. Qualified acceptance retains unresolved findings, rationale and named limits.
Stale receipts and second decisions are refused; run a new check for a later decision.
The reviewer name is a local assertion, not verified identity or external authorization.
Execution, bounded capture coverage, dated remote receipts and artifact acceptance are
displayed separately. The inspector performs no fresh remote verification.

**Preview handoff** evaluates the latest saved assessment and explicit accepted review
against a 1–32,000,000-byte complete-envelope transport budget. It shows readiness,
required size, refusal reasons, explicit omissions and carried review limits. It writes
no handoff file; packing remains an explicit terminal command with a new output path.
**Edit method draft** opens the existing six-clause draft editor. Project drafts still
require local application; running workers retain their launch snapshots.

## Project-local setup service

The TUI exposes the same service through `/setup` or **Ctrl+S** on home and **s** for the
highlighted exact session in a bonded launcher. Opening setup reads only. **Enter** chooses
an explicit provider-off or headless generation; a Textual worker runs the service off the
UI thread. Plan summary and target diffs are scrollable and render untrusted text literally.
Press **a**, type the displayed 12-character digest prefix (or full digest), then **Enter**
for the distinct apply action. The shared service receives the full exact digest.

On that confirmation the TUI saves a private `STATE_ROOT/setup-plans/DIGEST.json` recovery
copy before any project write. Failures retain the plan and show the exact CLI apply command
in summary details. Resolve the underlying condition before retrying; changed source/target
pins require a fresh preview. No native launch or project-load call is needed for the retained
plan's recovery. Exiting the app before apply discards its in-memory plan. If private plan
storage fails, project apply does not begin; correct the storage error and confirm again while
the plan is still in memory. Recovery storage refuses symlinks and paths into the project,
and syncs the private copy and its directories before project writes.

`counterfoil setup propose PROJECT --provider off|claude|codex --session SESSION --json`
returns a proposal, exact plan, budget report and receipt without writing project files.
The selected session (`--session` or `COUNTERFOIL_SESSION_ID`; one is required) must belong to that
exact adopted project, or the command refuses with the shared
[Session binding](#session-binding) refusal. The bounded source
inventory is pinned before generation and checked again afterwards; every admitted input
remains pinned even when the model omits its citation. Provider `off` is deterministic.
Each source's supplied content, hash and byte count come from the same captured bytes.
Both previews must retain those original pins. Native proposal persistence and the
validated receipt state occur only after the final freshness check succeeds.

Use `counterfoil setup preview PROJECT --proposal FILE --json` to preview a saved proposal,
then `counterfoil setup apply PROJECT --plan FILE --expected-plan-digest DIGEST` for a separate
explicit apply. Plans authorize only managed local setup blocks in the three entry cards
and optional `.counterfoil/SETUP.md`. Recommendations do not change owner mappings. Apply consumes
the reviewed after bytes, preserves surrounding bytes, line endings and file modes, and
checks every source, target, project, manifest and method pin under the project lock.

The private `.counterfoil/state/.setup-apply.json` journal is persisted and directory-synced
before target writes. Project loading refuses while it exists. Interrupted applications
recover with the same saved plan and digest; rollback touches only exact journaled after
bytes and preserves unfamiliar external edits for manual reconciliation. A completed
no-op reports `applied: false`. Concurrent changing applications have one winner.

Headless generation uses its own fixed native argv, disabled stdin and a 90-second
deadline. Claude uses restricted safe mode, plan permissions and no tools; Codex uses
noninteractive read-only isolation with approval prompts disabled and user configuration
and rules ignored. Custom adapters and Gemini are refused. Stdout and the proposal are
limited to 1,000,000 bytes; stderr is limited to 80,000 bytes. The supplied setup prompt
is limited to 120,000 UTF-8 bytes and an over-limit input is refused explicitly.
Strict JSON rejects duplicate keys, nonstandard numeric constants and unknown proposal
fields before preview. Native auth and sandbox enforcement remain provider-owned.

Receipts live under the selected external private Counterfoil state directory, with prepared,
supplied, exited and validated states. They retain metadata rather than raw malformed
output; only validated proposals are saved. These states do not prove model attention,
instruction compliance, external delivery or semantic acceptance. Tests exercise local
fixture executables and native CLI help; no live model execution is implied.


## Local audit repair boundaries — 2026-10-07

The exact saved `ProjectRef`, replica and private state now accompany TUI/guide Work,
assessment/evidence/review and context reads, including an explicit nondefault private root.
Internal context inventories include only that selected declaration/method/guide, not main
entry cards or other owner context. Internal handoff reports the existing explicit
project-scoped-service refusal instead of silently reconstructing main.

Native evidence admits ordinary owned descendants but checks intervening owners and
Codex turn-context cwd. An internal project log at repository root requires explicit
immutable project/replica/Work/native-run association; it remains supplied association,
not native attestation. An explicit foreign `excluded_cwds` slice retains excluded line,
cwd and run coverage, resets cross-slice call joins and pins the whole log. Unqualified
acceptance is blocked; qualified review preserves the omission. Native source pins also
recheck path identities and owner marker/declaration bytes. Ordinary JSON Work and selected
step fragments retain their transitive mandatory source/hash closure through shared schemas.

Managed starts compare exact Work bytes with HEAD and the integration/base OID before
provisioning, including hidden local changes. Routine lifecycle append/retry uses a synced
pending generation increment and validates the complete selected chain; damaged disposable
metadata rebuilds from all authoritative histories. This reduces unrelated reads, not
selected-chain validation or damage-recovery work.

Guide subprocesses own a separate process group through all exits. Cancellation terminates,
escalates and reaps the child before one-job ownership releases; successful/failed parent
exit also cleans the owned group. Canceled work does not invoke fallback. Scoped status
inspects one selected repository; full Workspace status is single-flight background work
with one pending refresh and explicit cache age/error. It still validates bounded shared
private lifecycle metadata to attribute relevant sessions.

The additive runtime workbench requires exact
`counterfoil tui --project PATH --invocation ID` against an already migrated main project;
normal TUI entry remains Workspace. Production mutation routes recover saved authority
and retain existing grants. `terminal prepare` v1 is a `manual-preview` with invocation
`prepared` and delivery unknown. Separate CLI `terminal open` supplies explicit
provider/version and uses the existing capability-backed terminal service. Launcher
acceptance never proves provider start, authentication, terminal visibility or compliance.
These additions are locally tested transport/adapter boundaries; final integrated checks
and installed/live acceptance remain distinct in [verification](../reference/verification.md).
