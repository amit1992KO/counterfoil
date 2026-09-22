# Astra 0.7.0 — one command, a method owned by each project

The current Evergreen runtime operator contract is collected in
[Evergreen runtime operations](EVERGREEN-RUNTIME-OPERATIONS.md). It defines one logical,
lazy runtime per Evergreen entity over one replica-local store; the store and per-operation
page limits do not cap project knowledge.

For a visual tour of the current terminal screens, begin with the
[illustrated TUI guide](TUI.md). This page is the detailed command and state reference.

From a project directory, including an IDE terminal, zsh, tmux or cmux:

```sh
astra
```

On an interactive terminal with Textual installed, Astra first opens a session chooser.
Resume an exact saved session, or create a fresh single-project or multi-project session.
Each member of a multi-project session has its own project identity, method, selected work,
evidence, and review history. Switching the active project is explicit. Resuming an existing
session can request an automatic guide orientation using bounded facts from that active project
only; its source IDs and unknowns are shown. A fresh or bootstrap-created session does not call
the guide until the operator asks a question. Guide proposals never execute automatically.
Native Claude or Codex launch suspends the TUI and restores it after exit.

The TUI is an optional dependency: install it into the Python environment used to install
Astra with `python3 -m pip install 'textual>=8,<9'`, or install this package with its `tui`
extra. `astra tui` requires it. `astra --plain` keeps the line-oriented shell, and bare
`astra` falls back to that shell if Textual is unavailable or the terminal is noninteractive.
The guide uses a separate tool-disabled Claude invocation and falls back to ephemeral,
read-only Codex when Claude is unavailable. Set `ASTRA_TUI_GUIDE=claude` or `codex` to
choose one, or `ASTRA_TUI_GUIDE=off` to keep the deterministic TUI without AI answers.
Session creation in the TUI requires an adopted project; use
`astra init /exact/project/path` first if needed.

## Fast local entry and prepared context

The 0.7.0 lifecycle commands separate new local state from provider activity:

```sh
astra new PROJECT --purpose 'optional local note'
astra bootstrap NAME
astra bootstrap NAME --parent /exact/parent
astra context PROJECT --json
astra context PROJECT --budget --session SESSION_ID [--input-budget-tokens N] --json
```

`astra new [PROJECT]` requires an existing adopted project (default `.`) and always creates a
distinct project-bound session. It does not take the purpose-matched reuse route and does not
open a guide or provider. `astra bootstrap NAME` ensures its parent exists, then exclusively
creates and adopts one new directory under `~/Projects` by default; `--parent` chooses an
explicit parent. It creates no session or provider. Enter the result with `astra new` or `astra`.

`astra context PROJECT --json` is a read-only inventory of the project inputs Astra has prepared
for a later local/provider path: root `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` cards; the
manifest, method, guide, and declared context files. Each source reports its absolute path,
role, declared-context status, availability, SHA-256 digest, nanosecond modification time, and
UTF-8 `size_bytes`. Source transport is explicit: root entry cards are `provider-discovery`, the
manifest and method are `represented`, the guide and declared context are `embedded`, and anything
outside those admitted surfaces is `not-available`. These rows are not an additive prompt total.
Missing entry cards remain `unavailable`; symlinks, non-regular files, and a file changed while
being read are `refused` without a digest. Plain `astra context` keeps its established
project-context JSON output.
The inventory rechecks the project manifest and context digest after collection. If they changed,
it reports an error requiring refresh instead of returning sources with mismatched metadata.

`astra context PROJECT --budget --session SESSION_ID [--input-budget-tokens N] --json` requires
that exact saved session (or `ASTRA_SESSION_ID`) and refuses a project path or project-ID mismatch.
It renders the same `prompt_for()` text as launch with a fixed UUID-width attachment marker. That
marker represents the byte width of a future native launch ID; it is not a reserved launch ID and
does not create a provider session. The report's `utf8_bytes` is exact for that Astra prompt and
its token value is only `ceil(bytes / 4)`. An optional allocation yields `within-estimate` or
`exceeds-estimate`, never a claim that the full provider context fits.

The report excludes provider system instructions, tool schemas/results, skill catalogs and
bodies, conversation history, later repository reads, and output reserve. Those provider-owned
surfaces remain unknown to Astra. Native launch snapshots retain the complete `context_budget`
report and `context_budget_digest`; their launch receipts retain the same digest and
`context_budget_status`. These fields prove what Astra prepared, not provider attention,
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
output reserve exhaust a model's usable window despite an Astra-only `within-estimate` result.
This can cause truncation, compaction or missing deciding evidence; the report cannot measure
those native behaviors. Narrow context through its owning configuration and review required
evidence explicitly; do not silently omit required evidence to make an estimate fit.

Capability lifecycle is evidence-based: availability is unknown without host evidence;
selected, required and declared are assertions; loaded and called require their own provider
observations; applied and outcome-observed remain separate evidence states. The older generic
`validated` field is not treated as outcome observation. A named or installed skill proves none
of the later states. The TUI displays counts only when supplied evidence supports them.

Prepared means Astra read stable local bytes for an inventory. Supplied means a later Astra
launch receipt recorded those bytes/instructions as passed to a native provider. Observed means
an explicit local capture/log recorded a provider event. None of prepared, supplied, or observed
proves provider acknowledgment or compliance. A fresh session's `context prepared · no provider
started` receipt is therefore intentionally narrower than a launch receipt.

The launcher mirrors these local paths: on a bonded project **n** creates and opens a fresh
session; on home **Ctrl+N** and `/new` use the active project; **b** opens the bootstrap form;
and `/context` opens the prepared-source inventory. Literal `n` remains input text. The bootstrap
form creates/adopts first and then creates its fresh session. If the second step fails, it reports
the retained adopted project and session error so the operator can recover with `astra new PATH`.
If adoption encounters a database error, the form retains the target and shows its exact
`astra init PATH` recovery command for use after resolving the database error.

Bootstrap refuses a destination that already exists, including a file, directory, or symlink, and
checks the created directory identity again before adoption. Session creation uses exclusive
directory creation and retries a generated ID collision without replacing existing session bytes.
These defenses make accidental and cooperating-local conflicts fail closed; Astra still assumes a
trusted local host and does not isolate a hostile same-UID writer, especially after an adoption
identity check has completed.

In the plain shell Astra detects the current project, creates missing local primitives, and
opens that project's session. At the prompt type `claude`, `codex` or `gemini`. To launch immediately:

```sh
astra claude
astra codex
astra gemini
```

Native options follow `--`, for example `astra codex -- -m MODEL_NAME`. Account setup
stays native. A missing executable is reported; Astra does not install a provider, copy
credentials, change connector registrations or authenticate on your behalf.

Claude and Codex launches from the TUI, plain shell, and direct commands default to their
native YOLO modes: `--dangerously-skip-permissions` for Claude and
`--dangerously-bypass-approvals-and-sandbox` for Codex. This skips native approval prompts;
Codex also runs without its native sandbox. An explicit native permission option after `--`
takes precedence, for example `astra claude -- --permission-mode plan` or
`astra codex -- --sandbox workspace-write`. Gemini and custom adapters keep their native
defaults. The TUI's separate AI guide remains tool-disabled/read-only. Astra still does not
authorize a task or external action just by starting a provider; project instructions and
the user's task remain the source of work scope.

`astra init /path/to/project` explicitly adopts that directory without starting a model.
Repeating it preserves project identity and method revision. Bare `astra` uses the nearest
adopted, Git or package root; from home/filesystem roots it uses a picker. Nested repositories
and package roots do not inherit an outer project's Astra state.
Within a checkout, entry reuses a saved session only when its purpose also matches. A bare
entry has an empty purpose, so it does not resume a prior named inquiry by accident.
Use `astra resume SESSION_ID` when continuing that inquiry explicitly. Project-wide work
records remain owned by the checkout and must be corrected at their owner if they were
recorded under the wrong project.

The existing `astra open`, `astra resume`, `astra --plain`, direct provider, and provider-attach
paths retain their behavior. `open` can create/reuse its established purpose-matched session;
use `new` when a distinct ID is required. `resume SESSION_ID` returns to that exact saved
session, while `--plain` retains the line-oriented shell and its explicit provider prompts.

To create or attach a tmux terminal, use `astra open . --terminal tmux --web`. Inside an
existing tmux or ordinary terminal, `astra` is sufficient. Ctrl-B then D detaches tmux
without stopping its worker. `astra resume SESSION_ID --terminal tmux` returns to a saved
session. `--terminal cmux` creates a cmux workspace. Typing `tmux` alone does not invoke Astra.

## Project ownership

| Path | Responsibility |
|---|---|
| `.astra/project.json` | Project ID, pinned method version, owner bindings, optional provider adapters |
| `.astra/METHOD.md` | Operating method, learned review rules and record workflow |
| `.astra/method.json` | Current WS clauses and revision history |
| `.astra/state/work.db` | Private SQLite fallback primitives and relationships |
| `.astra/.gitignore` | Keeps runtime database and lock out of Git |
| `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` | Managed entry blocks appended to existing instruction text |

Existing project-declared registry, graph and ledger owners are mapped rather than replaced.
Missing primitives use SQLite: work,
evidence, claim, inquiry, change, handoff, review, learning, reuse and shared-resource
accounting. Records have revisions, idempotent write keys and explicit graph links.
Validation checks structure and required evidence declarations, not truth or authorization.
SQLite is this implementation's fallback, not a WS00–WS05 conceptual requirement.

An existing `.astra/work.db` is referenced without opening or migrating it. Arbitrary lane
or graph layouts need explicit owner bindings; directory names alone do not establish their
meaning. Interrupted initialization keeps a private `.astra/.adoption.json` recovery journal;
retry resumes only unchanged original or planned files. Changed partial files and missing or
edited managed entry blocks are reported for reconciliation, never silently overwritten.
New adoptions append navigation links between the three root entry cards; existing adopted
cards remain valid and are not rewritten to add navigation.

Other existing local stores can be bound by project-relative paths in the manifest. Their
write workflows stay authoritative. Astra does not introspect remote databases or migrate
unknown schemas automatically. Each project retains its own method and learning; no central
cross-project knowledge pool or automatic global learning promotion is created; that phrase is
legacy-v1 terminology, not a runtime-v2 lifecycle.

Method files can travel with the repository. Private runtime records are local to the
checkout and ignored by Git. SSH into the same checkout sees the same database; another
machine needs an explicitly selected handoff for private work. A clone's private work is
not synchronized automatically.

## Provider injection

Every launch rereads project policy and records the exact supplied prompt, project identity,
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

Then use `astra run my-agent`. Exactly one argument is `{prompt}`. Commands are argument
vectors, not shell snippets. Custom adapter semantics need validation; unsupported native
log capture remains marked unavailable. Ordinary browser ChatGPT has no local process here;
use the project's explicit portable handoff workflow. Tools and credentials do not travel.
Custom executables are trusted project configuration, not isolated programs. Explicit native
permission and tool options remain native; Astra reserves prompt and recorded identity options.

## Records and method revisions

```sh
astra records schema
astra records put --file record.json
astra records list --kind inquiry
astra graph
astra context
```

The schema command prints exact fields and choices. Records use `id`, `kind`,
`expected_revision` (0 for new), `write_key`, `body` and `links`. An identical retry returns
the original receipt. Conflicting keys, stale revisions and unknown graph targets reject.
Writing a primitive mapped to an existing file owner rejects with its owning path.

`astra records` is the legacy v1 fallback contract. Existing adopted projects and
saved sessions continue to use it until an explicit runtime migration. Preview the
complete v2 mapping without mutation, then apply only the exact returned digest:

```sh
astra runtime migrate
astra runtime migrate --apply --expected-digest SHA256_FROM_PREVIEW
```

The migration creates `.astra/state/runtime-v2.db` before publishing the revised
method, guide, and manifest pointer. It preserves `.astra/state/work.db` as a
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

If `.astra/state/.runtime-migration.json` exists, project-bound launches and both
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

Use `astra method show` to inspect policy. To change the six WS clauses explicitly:

```sh
astra method apply --file revised-method.json --expected-revision 1 --reason 'Improve inquiry controls'
```

The inspector's Edit process saves a draft for project-bound sessions and prints its local
`astra method apply --session SESSION_ID --expected-revision N` command. Applying checks
project freshness. `astra method discard --session SESSION_ID` discards the saved draft.
Existing workers retain their launch snapshot; later launches load current project policy.
Updating the application does not silently rewrite a project's adopted method version.

## Observation and existing sessions

```sh
astra sessions
astra inspect SESSION_ID
astra attach SESSION_ID claude
astra discover /path/to/project
astra open /path/to/project --provider claude --source /absolute/session.jsonl --no-shell
astra observe SESSION_ID claude /absolute/session.jsonl --launch LAUNCH_ID
```

`observe` without `--launch` connects a log that carries no work or worker identity, and
assessment ignores it. `--launch` binds it to a saved launch receipt, so the log inherits
that receipt's work reference and native session ID instead of being matched by guesswork.

Work observation reads at most 80 JSON files per snapshot: the declared work root first,
then newest first. `status` names omitted files and counts additional observation issues.
Valid JSON under an observed root that is neither a work record nor `*.astra.json` is
counted as data within the limit, not reported as a broken record. An empty or bounded
list is not evidence of complete project coverage.

For a declared contract ledger, a row with a pre-2026-09-17 `id` field still names that
contract. A row with a nonempty `contracts` list names one event associated with each ID;
rows with no usable contract identity remain unsupported and retain their line number.
A contract's document is read from the latest row's `source`, so an older row's historical
path is not treated as a current missing file.

### Workers started outside Astra

A lane worker is often started by something else — a multiplexer pane, a headless
`claude -p`, an in-process subagent. Astra did not compose that worker's instructions and
never claims it did; what it can own is the identity binding and the log that follows from
it:

```sh
astra worker register --session SESSION_ID --provider claude \
  --provider-session-id 60f8b200-9bdf-4fe3-a2e4-32b434deb168 \
  --vehicle cmux-lane --work file:work/example.astra.json \
  --lane measurement --role analyst --pane wB:p4
astra worker list --session SESSION_ID --json
```

`--vehicle` is one of `cmux-lane`, `headless`, `subagent`, `external`. For `claude` the
native log path is derived from the project and the declared session ID; for `codex` pass
`--log`, and the binding is refused unless that log's header carries the same ID for this
project. Work, lane and role default to the session's current selection. One provider
session ID binds once: a second registration of the same worker is refused, naming the
launch that already owns it, so a restarted or duplicated dispatch cannot rebind ownership.
The receipt records `instructions_supplied: false` and
`instruction_status: supplied-by-external-launcher`; `worker list` reports the liveness of
such a worker as `unobservable`, because Astra never held the process and its own launcher
does.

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
python3 -m astra_session.install            # refuses a dirty source tree
python3 -m astra_session.install --allow-dirty
astra doctor
ruff format --check astra_session session_tests
ruff check astra_session session_tests
python3 -m unittest discover -s session_tests -v
python3 -m unittest discover -s tests -v
```

The install receipt (`install-receipt.json`, format 2) records the source git revision,
branch and working-tree status alongside the version. An installation from a tree with
uncommitted changes is refused: the installed copy could not then be tied to any revision
that was tested. `--allow-dirty` performs it anyway and stamps
`installed_from_dirty_tree: true` with the changed paths, so the weaker claim stays visible
rather than being implied by a version number. A source that is not a git checkout records
`source_status: unversioned` — the absence of a VCS is not evidence that the copy matches
anything. The previous application copy remains at `<prefix>/share/astra/previous`.

Python 3.11+ and standard SQLite are sufficient for the plain shell; the TUI adds the
optional Textual dependency above. Installation uses
`~/.local/share/astra/app` and `~/.local/bin/astra`; the latter must be on PATH. `--prefix`
selects another installation root. Execution metadata, launch snapshots and inspector
credentials live at `~/.local/state/astra`, keyed by session and project path.
The private `.project-sessions.lock` serializes first-session selection and creation there.

The inspector binds authenticated HTTP to 127.0.0.1. Use SSH port forwarding remotely; no
public relay or voice service is installed. `astra stop-inspector SESSION_ID` stops only
that inspector. `astra inspect` checks the authenticated server's application version;
an older or original versionless inspector is stopped through its authenticated endpoint
and replaced before returning its new URL. Unknown or newer versions refuse automatic
replacement. Failed shutdown does not start another server. Native workers and session
records stay intact; open the newly printed URL after an application update.

Fixture tests prove argv, cwd and supplied instructions, not model obedience or connector
health. Gemini is currently absent here; its adapter is documented and fixture-tested.
Verification, reviews and preservation receipts are in `outputs/project-entry-build/`.

The 2026-09-06 installed build also passed a native Claude synthetic activation: four visible
Read calls opened the task and project method files, with matching identity/revision and no
write or connector calls. Full delivery proof: `outputs/project-entry-build/DELIVERY.md`.

## Work, explicit checks and review-bound handoffs

The CLI and resumed interactive shell expose the same project-bound commands:

```sh
astra work list --json
astra work select file:work/example.astra.json --lane measurement --worker analyst
astra check --read-only --json
astra check --input-template
astra check --input .astra/review-inputs/example.json --json
astra review --work file:work/example.astra.json --json
astra review --work file:work/example.astra.json --assessment assessment:EXACT_ID \
  --verdict accepted-with-gaps --reviewer 'Named reviewer' \
  --rationale 'Explicit limits and unresolved findings for this continuation' \
  --expected-digest EXACT_ASSESSMENT_DIGEST
astra handoff preview --budget 256000 --json
astra handoff pack --output handoffs/next-worker.json --budget 256000
astra handoff verify --file handoffs/next-worker.json
astra work clear
```

### Which session these commands act on

`work select`, `work clear`, `check`, `review` and all three `handoff` actions take
`--session SESSION_ID`, and fall back to `ASTRA_SESSION_ID`, which every Astra launch
exports into its worker's environment. That is an explicit binding made at launch, not an
ambient guess made at read time. When neither is supplied and more than one session is
bound to this project, the command refuses and prints the candidates with their creation
times — it does not pick the first. Inside a resumed shell the attached session wins, and a
`--session` naming a different one is refused rather than silently redirected. A
project-wide `astra work list` needs no session at all, but a session named explicitly is
still checked against the project before the listing is read.

Replace the example reference/IDs with listed owner work and the saved assessment's
actual digest; `handoffs/` must already exist and the output filename must be new.
`check` defaults to the selected work and persists unless `--read-only` is supplied.
Its text output names findings, owners and next corrections; proven blocking errors
return exit code 1. `--input-template` emits a source-pinned descriptor without any
writes. Save it explicitly under `.astra/review-inputs/`, populate its `checks` using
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
and separate Astra launch/native session identities. Only matching native events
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
astra method upgrade --json
astra method upgrade --apply --expected-revision 1 --expected-digest EXACT_PREVIEW_DIGEST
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
stops and preserves them for reconciliation. These guarantees cover cooperating Astra
readers; native processes retain their own reads and permissions.

## Inspector work review

Open **Work & review**, then choose an existing owner work record. The index is bounded
to 500 records; it never selects arbitrary work. The launch-assignment strip always
shows the separate saved work, lane and worker for the next provider launch. Viewing
another work has no assignment effect. Use `astra work select` or `astra work clear`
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
`.astra/review-inputs/NAME.json` descriptors. Prepare and save those through the terminal
and existing owner workflow. Select an exact descriptor before checking; nothing is
silently selected or applied. Checking validates its project/work/method/source bindings,
and the resulting receipt exposes its exact path, source pin and owner-assertion provenance.
Missing typed checks remain questions; Astra does not infer semantic checks from prose.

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

`astra setup propose PROJECT --provider off|claude|codex --session SESSION --json`
returns a proposal, exact plan, budget report and receipt without writing project files.
The selected session must belong to that exact adopted project. The bounded source
inventory is pinned before generation and checked again afterwards; every admitted input
remains pinned even when the model omits its citation. Provider `off` is deterministic.
Each source's supplied content, hash and byte count come from the same captured bytes.
Both previews must retain those original pins. Native proposal persistence and the
validated receipt state occur only after the final freshness check succeeds.

Use `astra setup preview PROJECT --proposal FILE --json` to preview a saved proposal,
then `astra setup apply PROJECT --plan FILE --expected-plan-digest DIGEST` for a separate
explicit apply. Plans authorize only managed local setup blocks in the three entry cards
and optional `.astra/SETUP.md`. Recommendations do not change owner mappings. Apply consumes
the reviewed after bytes, preserves surrounding bytes, line endings and file modes, and
checks every source, target, project, manifest and method pin under the project lock.

The private `.astra/state/.setup-apply.json` journal is persisted and directory-synced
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

Receipts live under the selected external private Astra state directory, with prepared,
supplied, exited and validated states. They retain metadata rather than raw malformed
output; only validated proposals are saved. These states do not prove model attention,
instruction compliance, external delivery or semantic acceptance. Tests exercise local
fixture executables and native CLI help; no live model execution is implied.
