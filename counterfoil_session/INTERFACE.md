# Application interface — Counterfoil 0.7.0

Application release, independently pinned method versions and stable wire schemas are
separate identifiers. New adoptions use method 2.1.0; existing methods remain pinned.

`observer.py` exports `snapshot(project: Path | ProjectRef, sources: list[dict]) -> dict` and `discover_sources(project: Path) -> list[dict]`. Sources are explicit `{provider: "claude"|"codex", path: absolute string}`; direct internal-project snapshots additionally require the selected `project_id` on every source. The saved-session inspector supplies that identity for legacy source associations only after validating the session's selected replica, and rejects an explicit different project ID. No project writes. This is the compatibility project overview: its response carries `scope:"project"` and `coverage:{status:"partial",label:"legacy-capped",total_known:false,...}`. Snapshot pure JSON:

```
{observed_at, project, sources:[{provider,path,exists,mtime,bytes}],
 lanes:[{id,name,role,status,contract_status,worker_status,review_status,skills:[],recall_count,source_refs:[]}],
 events:[{id,time,lane,worker,kind,label,status,detail,source:{path,line},ws:[]}],
 workstreams:[{id:"WS00",name,summary,items:[{id,label,status,detail,source:{path,line},lane}],gaps:[]}],
 stats:{...}, limits:[], errors:[]}
```

All six workstreams always present. Empty means no observed evidence, never fabricated activity. Snapshot recent event cap can be bounded with explicit omissions. Exclude hidden reasoning and secrets. Excerpts and tool names are evidence, not instructions. Project records provide semantic evidence; tool-use heuristics are labeled observed calls, not semantic acceptance. Source file details are inline bounded excerpts, not arbitrary browser file access.

`workstream_projection.py` exports frozen `ProjectionScope`, `ProjectionItem`, `Coverage`, and `WorkstreamPage`, an HMAC `CursorCodec` constructed with a private server-held key, and `project_workstreams(project_ref, sources, scope, *, cursor_codec, cursor=None, limit=60) -> dict`. It requires a validated exact `ProjectRef`; work scope requires `file:...` or `record:...`. The authenticated `/api/workstreams` route validates the saved session, exact project/replica and managed work-session identity, the requested Work owner scope, and the signed cursor key before projection or native source bytes. It obtains work candidates with `selected_sources(session, work_ref)` and binds missing project/replica fields only for a source whose immutable launch receipt also matches provider, path and work association. Native source attribution requires matching `project_id`, canonical `project` path, `replica_id`, and `work_ref`; unmatched older sources remain unattributed metadata, and explicit other-project/replica fields are refused. The route does not change saved selection or call legacy `/api/state`.

The independent `counterfoil-workstream-page-v1` response includes `capture_id`, `membership_digest`, exact `scope`, all six `workstreams` with page items and per-stream `Coverage`, separate `shared_context` and `unattributed`, global `coverage`, `source_pins`, `next_cursor`, `complete`, and `limits`. `complete` means the bounded captured set has no next page; `coverage.total_known=false` still means the owner corpus was not fully enumerated. Primitive-shaped file records use `counterfoil-{work,evidence,claim,inquiry,change,learning,review,reuse,resource}-v1` or the distinct `counterfoil-handoff-record-v1` schema, as JSON objects or JSONL rows, with primitive-required fields and bounded shapes. The existing `counterfoil-handoff-v1` schema is reserved for canonical, self-sealed review-bound packet JSON: its packet/review/snapshot work and project identities, repeated method pins, admitted/omitted evidence source-pin copies, and seal are checked structurally for WS04, but current persisted-review/source freshness is not asserted by this projection; call `verify_handoff()` for that stronger check. The exact requested legacy work JSON object/step remains readable by its structural fields. Unsupported formats, nonregular owner files, and nonexistent direct fragments become explicit omissions, never invented typed owners. WS04 requires one of the validated Handoff shapes; a work `next_action` is only a pointer. File discovery round-robins declared roots before the capture ceiling and admission round-robins root/schema groups; SQLite head capture round-robins primitive kinds in one read snapshot. Selected and directly declared refs have priority; citation changes the `relation`, never ownership: explicit other-work stays `other-work`, an owner marked `shared:true` without a stated `work_ref` stays `project`, and an owner without attribution stays `unknown`. Pages are deterministic and duplicate-free across WS/owner/type groups. The bounded enumerators do not relax the older whole-owner `declared_files()` or `list_records()` limits. Cursor scope/key mismatches are `invalid-cursor`; a changed capture is `stale-cursor`.

`app.py` serves static `web/index.html`, `web/app.js`, `web/style.css`. Entry `/` with token in URL fragment. API auth header `X-Counterfoil-Token`; page must read fragment token and retain in sessionStorage. Backend GET `/api/state` returns observer fields plus `session:{id,project,created_at,method_revision,method:{WS00:string,...WS05:string},purpose}`, `revisions:[]`. POST `/api/revision` body `{expected_revision:int,method:{WS00:string,...WS05:string},reason:string}` persists a new complete method revision outside project, returns `{revision,method}`. Errors JSON `{error}` and status. UI refresh GET every 5 seconds and button; no canned fallback data. Read-only observer; revision save affects next user-started worker launch, never current worker or project source. Backend handles source version deltas across snapshots.

Frontend must use textContent / safe DOM for untrusted values, no unsafe markdown HTML. All six workstreams have actual items, source references, gaps. Session view must expose chronology, lane/worker mapping, failure states and capture freshness. Process editor is a real persisted revision form. API and UI share the authenticated boundary described below.


## Project-owned entry

`project.py` owns discovery and project-local initialization. `.counterfoil/project.json` maps primitive owners; `primitives.py` supplies only fallback SQLite records. `project_cli.py` routes default cwd entry, explicit init, fast lifecycle commands, providers, records, graph and method apply. `providers.py` supplies native Claude/Codex/Gemini and explicit custom argv adapters.

`Store.create(..., project_bound=True)` pins a session to the project identity. Internal sessions also pin the private state root and checkout replica ID; `Store.project_ref_for_session` recovers their selected reference, and `Store.for_launch` validates it before refreshing context. Legacy main `Path` sessions retain their existing reads. `Store.project_session(project, purpose="")` is `standing_session` plus launch-time resolution of a reused session (a newly created one comes back as saved), so reuse-or-create has one lock-held loop. `Store.belongs_to(session, identity)` is the read-only identity check (path, Project ID, method source, declaration route, and for internal projects private state root and replica ID) and `Store.standing_session(project, purpose)` the lock-held reuse-or-create of a main project's Standing session; both return stored records without launch-time resolution or an Invocation write, and `session_binding.bind_session` composes them into the one entry-path binding rule. Launch snapshots preserve the exact supplied prompt and method; receipts distinguish prepared from supplied and never assert model compliance. Main context files inside an internal content scope are refused before context assembly.

### Session binding

`session_binding.py` is the one rule that selects the Saved session an entry path acts on.
Everything below is public; the operator-facing rule is in `docs/COUNTERFOIL-SESSION.md` ("Session
binding").

- `BindingRequest(store, intent, environment, project=None, attached=None, explicit=None,
  purpose="")` is a frozen request. `environment` is a mapping; only `COUNTERFOIL_SESSION_ID` is read
  from it and an empty value is absent. `project` is an exact `ProjectRef`, an adopted main
  `Path`, or `None` for session-addressed commands. `purpose` is capped as before. A request an
  intent cannot serve is a caller error (plain `ValueError`, never a refusal): create fresh with
  an explicit ID, reuse standing or create fresh with no Project, or an unadopted Project
  (binding never adopts).
- `Intent` (`reuse-standing`, `create-fresh`, `existing-only`, `require-explicit`) is what the
  entry wants when nothing names a session.
- `BindingSource` (`attached`, `explicit`, `environment`, `sole`, `standing-reused`, `created`)
  is how the Saved session was chosen. Precedence is attached shell, then explicit ID, then the
  environment, then the intent's fallback.
- `bind_session(request)` returns `Bound(session, source)` (`session` is the stored record as
  saved, never launch-resolved; `session_id` is its ID) or `Unbound()`, and raises
  `SessionBindingRefusal`. Only `existing-only` with a Project target answers `Unbound`.
- `require_bound(request)` returns a `Bound` for every request that cannot be unbound, so an
  entry that never wants `Unbound` needs no narrowing of its own. It refuses with the same
  `SessionBindingRefusal`s; asking it for `existing-only` with a Project target is a caller
  error, and it writes nothing.
- `names_session(request)` says whether the attached shell, an explicit ID or the environment
  names a session (a non-empty purpose on `reuse-standing` shields the Standing session from
  the environment). `environment_session_id(mapping)` applies the empty-is-absent rule;
  `SESSION_ENVIRONMENT_NAME` is the variable's name.
- `SessionBindingRefusal` is a `ValueError` whose `str()` is the operator message with its
  next action, with `.kind` (`RefusalKind`) and `.source` (the `BindingSource` that supplied
  the refused ID, or `None`). `RefusalKind` has nine stable kebab-case values:
  `unknown-session`, `unreadable-session`, `foreign-project`, `project-identity-changed`,
  `ambiguous`, `attached-conflict`, `explicit-session-required`, `no-sessions` and
  `internal-project-needs-explicit-session`. The CLI edge prints `Counterfoil: <message>` and exits 1;
  an entry run with `--json` also prints `{"error": "<kind>", "schema": "counterfoil-cli-error-v1"}`
  on stdout (`workspace_cli.error_object`).

Binding writes nothing except a Saved session it creates on purpose: no launch-time policy
resolution, no runtime Invocation, no Managed work session. An entry that needs a
launch-resolved record (context budget, setup proposal, provider launch) calls
`Store.for_launch` on the bound ID itself.

The process environment is read only by `cli.py`'s edge, which passes `os.environ` as the
`environment` mapping. Below it `environment` is a required keyword-only parameter on
`project_cli.enter`, `project_cli.dispatch`, `review_cli.dispatch`, `setup.propose_setup` and
`cli.welcome`. `tui.run_tui` and `tui_state.startup_binding` take `environment=None` for
positional callers, and `None` means an empty mapping (nothing is named), as everywhere else.

Entry helpers built on the binding:

- `cli.addressed_session(store, explicit, attached=None) -> str` is the session ID a
  session-addressed command (`resume`, `attach`, `status`, `inspect`, `serve`,
  `stop-inspector`, `observe`, `worker`) acts on: existing-only with no Project target and the
  process environment, through `require_bound`.
- `tui_state.startup_binding(store, project, environment) -> Bound | None` is the session the
  launch environment names for TUI startup (existing-only against the entry Project, or none),
  or `None` to show the launcher when `COUNTERFOIL_SESSION_ID` is absent. A refusal propagates so
  startup stops instead of falling back to the launcher.
- `tui_state.bind_chosen_session(store, session_id) -> Bound` binds a launcher pick by its exact
  ID (existing-only, no Project, empty environment); the launch environment never overrides an
  explicit pick.

`project_creation.py` exports frozen `InternalProjectRequest`, `ProjectCreatePlan`, and
`ProjectCreateReceipt` values. `preview_internal_project(repository, request)` reads the exact
Git top level and adopted main project, validates a direct slug/ID/content scope, and returns a
canonical SHA-256 `digest` with proposed project files and root-card replacements. It writes
nothing. `apply_internal_project(repository, request, expected_digest, retry_key)` requires the
same request and exact digest. It journals intent in the root checkout's ignored `.counterfoil/state/`,
fsyncs a complete staged `project.json`, `method.json`, and `METHOD.md` directory, then renames
the directory into `.counterfoil/projects/<slug>`. An exact retry completes missing staged files or
their byte-matching prefixes after an interrupted write. The resolver's 128-child cap counts
declared and undeclared entries and is checked before publication. A substituted source at
rename is moved into private quarantine before an exact retry rebuilds the intended stage.
A crash before or after the rename resumes only with
the original request, digest, and retry key; changed reuse fails. Both bridge versions remain
valid for existing main projects, while explicit creation updates the managed block in all three
root entry cards without altering surrounding bytes.

The creation receipt reports `integration_status: pending-integration`. This service does not
commit or publish Git refs, launch a provider, or create a managed session. The new declaration
needs review and a normal commit on the authorized integration branch before a managed start can
be eligible. The required managed internal-start gate for an uncommitted declaration is
`project-not-integrated`; managed internal start is outside this creation service. The main
`.counterfoil/project.json` retains ownership of the repository work-session policy.

`loadouts.py` validates optional main or required internal declaration fields
`context_packages`, `loadouts`, and `default_loadout_id` at the project read boundary. Each map
has at most 32 entries. A package value has exactly `display_name`, `purpose`, `revision`, and
ordered `sources`; a source has exactly `source_id`, repository-relative `path`, boolean
`required`, and `transport: supplied|discoverable`. A loadout value has exactly
`display_name`, `purpose`, `revision`, ordered `package_ids`, and ordered
`requested_skill_ids`. IDs are bounded stable identifiers, revisions start at one, package and
skill references are unique, every package reference exists, and a nonempty loadout map has
exactly one `default_loadout_id`. Packages are flat. A source ID repeated across packages must
retain the same path, requirement, and transport. Sources are `.md`/`.txt`, at most 16,000 UTF-8
bytes each and 64 distinct IDs; paths obey owner-path and selected content-scope checks.

`resolve_loadout(ref, selection, *, byte_limit)` accepts a named loadout, `None` for the
declared default, or an ad hoc mapping with exactly `package_ids` and `requested_skill_ids`.
It expands packages in declared order and supplies a repeated source only once. Required source
bytes receive budget priority; missing or over-budget required sources block. Optional missing
or over-budget sources retain `unavailable` or `context-budget` omission receipts. No-follow
reads pin file identity, exact UTF-8 byte length, SHA-256, and text for supplied sources;
the result also pins each selected package ID and revision in declared order, so a package
revision edit changes the canonical resolution digest even when its source bytes are unchanged.
Discoverable or omitted sources carry no copied text. `context_fully_supplied` requires every
selected source to be supplied and no omission. Requested skills begin as selected with unknown
provider confirmation; no provider activation is inferred. A main project without declarations
has a read-only virtual `default` containing `project_context_for(ref)`; internal projects
without a declared default cannot resolve one. `context_budget.render_loadout_input` renders
only pinned supplied text and returns the exact rendered byte count and digest. The managed
orchestration service consumes this result; the provider-free `session start` command remains
available independently.
For a managed virtual default, preview reads the source checkout but renders the planned
managed checkout as `Project root`, so source revalidation and checkout resolution compare
the same exact supplied bytes before provider spawn. Direct project-context reads still name
their actual checkout.

`session_orchestration.py` exports frozen `ManagedSessionPlan` and `ManagedSessionReceipt`,
`preview_managed_session(project, work_ref, state_root=..., provider=..., selection=...)`,
`apply_managed_session(plan, expected_digest=..., retry_key=...)`, and
`recover_managed_session(work_session_id, state_root=...)`. Preview pins the selected project,
tracked Work, loadout revision and exact source identity. Apply rechecks those pins before start,
then journals `work-session-started`, `loadout-pinned`, `launch-reserved`, `launch-rendered`,
`spawn-requested`, and `provider-spawned` as ordered lifecycle events. An immutable private
intent and atomically published v2 launch snapshot preserve exact supplied text, omissions,
provider argv/cwd, and prompt digest. An interrupted or competing snapshot writer cannot expose
partial final bytes; an exact retry fsyncs the snapshot directory before accepting an already
published matching final file. A contender-specific event key gives the spawn-request CAS exactly
one winner across processes; recovery after that request returns unknown liveness and never spawns again.
An active lifecycle blocker or recovery requirement refuses before consuming that one request.
Pre-spawn recovery continues the same intent only while its source and checkout pins remain
current; main selection does not require malformed sibling declarations to parse, while valid
internal content scopes still guard main context. Existing v1 snapshots remain readable.
Main `ProjectRef` validation also rereads its current replica identity without scanning sibling
declarations, rejecting stale references before private database access.
`Store.pin_managed_launch` refuses a changed pin, and subsequent attachments to that saved session
render its pinned context without
`Store.for_launch` refresh. Before a v2 attachment or external-worker association, Counterfoil checks
the pinned checkout directory, Git common repository/branch, project route, and replica identity;
later source edits do not replace the pinned prompt bytes.

`register_external_worker` also journals an explicitly selected managed Work association.
`acknowledge_external_worker_quiescence(store, session_id, launch_id,
observed_state="not-running", expected_revision=..., retry_key=...)` records a distinct
operator declaration without terminating or claiming process observation. Running or unknown
external liveness cannot be acknowledged as quiescent. The project CLI exposes `session
launch`, `session recover`, and `session quiesce`; CLI previews omit copied source text while
retaining source digests and omission receipts. No current provider adapter proves native skill
activation, so requested skills remain selected/unknown and never gain a `fully loaded` claim
merely from a command launch.

`preview_save_loadout(ref, definition, packages, *, expected_revision, make_default,
retry_key)` proposes one loadout revision and optional package revisions without writing. It
pins the complete selected declaration bytes, selected sources, and every source in a package
being saved, including packages the named loadout does not currently select.
`apply_save_loadout(ref, plan, *, expected_digest)` rechecks those pins under the project lock,
then journals the stable retry key in that project's private state, atomically replaces only
the selected declaration, and fsyncs its directory. Newly created journal directories have
their parent directories fsynced before a journal write, preserving the retry path after a
power loss. A retry resyncs an existing journal directory's parent if a prior sync stopped
before publication. An exact retry returns the same receipt;
changed reuse returns `retry-key-conflict`. An edit to declaration or source after preview
returns stale. Existing resolutions are frozen values and are not updated by a later save.

`lifecycle.new_project_session(store, project, purpose="")` requires an adopted canonical
project and creates through the Session binding's create-fresh intent, which ignores the
launch environment and calls `Store.create(..., project_bound=True)`, so it always allocates a
fresh session ID instead of using the purpose-reuse path. Store creation anchors directory
operations below no-follow descriptors, creates each ID exclusively, and retries an ID collision
without replacing existing bytes.

`lifecycle.bootstrap_project(name, parent=None)` creates exactly one new empty child of `parent`
(default `~/Projects`), refuses an existing destination (including a symlink), rechecks that the
created directory is its own resolved identity, then adopts it with that expected identity. It
returns `{project,manifest}` and starts neither a session nor a provider. The terminal bootstrap
flow separately calls `new_project_session`; if that second operation fails, it retains and names
the successfully adopted project. This is a trusted-local-host safety boundary, not filesystem
isolation against a hostile same-UID writer after the in-lock identity check.
The terminal also catches adoption database errors, names the retained target, and supplies an
exact `counterfoil init PATH` recovery command while leaving the form usable.

`lifecycle.context_inventory(project)` is read-only and returns
`{project,project_id,manifest,method_revision,method_digest,declared_context_status,
prepared_status:"prepared",observed_status:"not observed",sources,limits}`. A source row is
`{path,role,declared_context,availability,digest,modified_at,size_bytes,transport}`.
`availability` is `available`,
`unavailable`, or `refused`; source reads use one no-follow file descriptor and refuse a changed,
symlinked, or non-regular source. After collection, the manifest and context digest are rechecked;
a change refuses the inventory with a refresh error. Its prepared inputs do not prove that a
provider received, acknowledged, or complied with them. `counterfoil new [PROJECT] [--purpose TEXT]`,
`counterfoil bootstrap NAME [--parent PATH]`, and `counterfoil context PROJECT --json` expose these services;
the existing no-argument `counterfoil context` remains the project-context JSON route.

The Textual launcher uses the same services. On a bonded launcher, `n` creates and activates a
fresh session; home `Ctrl+N` and `/new` use the active project; `b` opens bootstrap; `/context`
opens the searchable inventory. Fresh/bootstrap session entry opens home without a guide or
provider call and reports local preparation only. Input focus suppresses the literal `n` shortcut.

For project-bound sessions POST `/api/revision` saves a draft and returns `{draft:true,revision,method,apply_command}`. The UI must not present it as active policy. Local `counterfoil method apply` checks project identity, expected revision and context digest. GET `/api/state` returns current project method/history plus `method_source`, `project_id`, `method_digest`, and pending-draft indication. Historical unbound sessions retain the original session-only behavior documented above.

Generic primitive rows are projected into the existing six-workstream result; SQLite sources carry record IDs/revisions, not fictitious text line numbers. `primitive_owners` identifies external file owners. Gemini/custom log schemas remain unsupported; their project records and launch receipts can still be inspected.

## Managed work-session policy and reserved wire contracts

An adopted project's manifest may omit `work_session`; that preserves legacy
reads but is not permission to start managed work. `require_work_session_policy()`
returns `policy-required` when it is absent. When present, the exact policy is:

```json
{
  "work_session": {
    "integration_ref": "refs/heads/main",
    "publication": "local-only",
    "remote": null,
    "required_checks": [
      {"id": "unit", "argv": ["python3", "-m", "unittest"], "timeout_seconds": 120}
    ]
  }
}
```

`publication` is exactly `local-only` or `remote-required`. Local-only requires
`remote: null`; remote-required requires a safe named remote that cannot contain
`..` or end in `.` or `.lock`. `integration_ref`
must be an exact, safe `refs/heads/...` branch ref. Policy and check objects reject
unknown or missing keys. There are 1–16 uniquely identified checks; each has an
argv array of 1–32 strings, starting with a nonblank executable; later arguments
may be empty. Each string is at most 1,000 characters and excludes control or
unencodable surrogate characters. Each check has an integer timeout of 1–3,600
seconds. `project.py` validates the raw manifest and exposes
immutable `WorkSessionPolicy` and `CheckCommand` values. Future check execution
must pass these arrays with `shell=False` in the exact integration-candidate
checkout. A configured Git remote does not infer publication. Future CLI options
may confirm the committed policy but cannot downgrade it or retarget the ref;
changing policy requires a separately reviewed manifest edit.

The `counterfoil-work-session-*-v1` schema family is reserved for typed managed
start, lifecycle, candidate, publication, finish, and cleanup plans/receipts.
Its start preview is `counterfoil-work-session-start-plan-v1` with a canonical digest.
The separate `counterfoil-workstream-page-v1` schema is the authenticated,
read-only `/api/workstreams` page with explicit `scope: work|project`, project and selected-work
identities, method/source pins, WS00–WS05 items, shared and unattributed context,
coverage, and an integrity-bound cursor or `complete` marker. Work-owned evidence
must carry explicit ownership and relationship; project-wide capped results cannot
be described as complete scoped totals. The existing `/api/state` remains the
project-overview compatibility read with `scope:"project"`, `legacy-capped`, and
`coverage.total_known:false`; it may retain observer bookkeeping writes, while the
new scoped GET does not call it or write session state.

Managed and legacy launches use frozen `LaunchCorrelation`: all ten inherited Counterfoil
legacy/runtime correlation environment names are cleared before the five exact current
legacy launch fields are set; absent optional IDs stay absent. The terminal launcher
clears the same inherited set before supplying six explicit runtime bindings. Synchronous process-creation `OSError` publishes a
digest-bound `spawn-failed` no-process event and matching saved-launch failure. Recovery
reconciles only that exact proof; uncertain interruptions remain non-respawning and an
initially missing process fingerprint remains unknown. Work start compares owner bytes with
both HEAD and the exact integration/base OID before provisioning.

A synced private `.generation-pending` marker records one journal-index increment before
authoritative event publication. Ordinary append/exact retry validate the complete selected
chain and CAS while avoiding unrelated histories. Marker recovery avoids double increments;
missing/malformed disposable metadata reconstructs all authoritative retained chains.
Selected-chain length and damaged-index reconstruction remain unbounded by unrelated-history
optimizations.

## Evergreen runtime CLI and inspector wire contract

Runtime diagnostics are optional and require an already migrated `counterfoil-runtime-v2` project.
Opening a read facade verifies the canonical project, checkout replica, cutover evidence and
existing SQLite schema with read transactions only. It never installs or repairs schema, changes
the saved session assignment, activates a runtime, drains a mailbox, builds a projection, changes
focus or starts a provider. Mutation services are composed only for an explicit action. The
`records` command remains the **legacy v1 fallback interface**.

The project CLI adds `entity resolve|children|register|reparent|tombstone|restore`,
`runtime status|activate|release|drain`, `message page|status|enqueue|edit-request|import`,
`projection build|retrieve|why|use-gate`, `invocation prepare|focus|status`, and
`terminal prepare|open|status`. `counterfoil runtime migrate [--apply --expected-digest DIGEST]` retains its
legacy migration implementation. Registration is a read-only preview unless `--apply` and the
preview's lowercase SHA-256 `--expected-digest` are supplied together. `counterfoil context` also
accepts the exact tuple `--invocation ID --projection ID --expected-digest DIGEST`, plus
`--cursor`, `--limit 1..100`, and `--why`; projection inspection cannot be combined with
`--budget`. JSON mode prints one service object. Human mode is a bounded summary and never prints
message payloads, projection prompt bytes, transcripts, environment, credentials or provider
controls. Request files are unchanged regular non-symlink UTF-8 JSON objects no larger than
64,000 bytes and reject duplicate keys, nonfinite values, deep nesting and changed-during-read
content.

Every runtime address is the complete object
`{project_id,replica_id,runtime_id}`. Public pages have
`{schema,project_id,replica_id,target_runtime?,structural_revision?,items,next_cursor,complete,source_revisions,limits}`;
`limits` includes `requested_page_size` and `max_page_size:100`. Cursors are opaque URL-safe Base64
canonical `counterfoil-runtime-cursor-v1` objects bound to operation, project, replica, target runtime,
subject/query, page size, source revision and last position. They are at most 8,000 bytes. A scope
mismatch is `invalid-cursor`; a changed structural/mailbox/projection source is `stale-cursor`.
Clients must not decode, edit or reuse cursors across pages, runtimes, operations, replicas,
invocations, projections, queries or page sizes.

Registration preview returns
`{schema:"counterfoil-entity-registration-preview-v1",project_id,replica_id,entity_id,runtime,parent_runtime,owner_ref,retry_key,structural_revision,owner_status,ready,expected_digest}`.
The digest covers canonical sorted-key UTF-8 JSON with `expected_digest` omitted. Apply rechecks
that digest before delegating to the configured owner service. Only the project-configured local
fallback owner is composed automatically; an unavailable external owner returns the successful
outcome `ready:false,owner_status:"needs-owner"`. Parentage and client input never construct an
owner adapter. Stable retry keys are mandatory; exact replay returns the original owning-service
receipt and changed content is a `retry-conflict`.

The existing authenticated loopback server adds these routes:

- `GET /api/runtimes?parent_runtime_id=ID[&cursor=CURSOR&limit=N]` returns
  `counterfoil-runtime-page-v1` with full addresses, structural revision and source pins.
- `GET /api/runtime?runtime_id=ID` returns `counterfoil-runtime-detail-v1` with entity/address,
  parent, owner references, durable state/tombstone, structural revision, checkpoint and pending
  summaries. `active:false` means the inspector did not activate it; process state is not inferred.
- `GET /api/messages?runtime_id=ID[&cursor=CURSOR&limit=N]` reads current
  `runtime_mailbox` delivery states as `counterfoil-runtime-message-page-v1`, not legacy append-only
  enqueue observations.
- `GET /api/projection?invocation_id=ID&projection_id=ID&expected_digest=SHA256[&cursor=CURSOR&limit=N]`
  returns `counterfoil-runtime-projection-page-v1` metadata and attributed selection/omission reasons.
  It excludes the raw prompt and record bodies.
- `POST /api/message` accepts only ordinary `event|query|command|response` messages;
  `POST /api/edit-request` accepts only `edit-request`. Both enqueue only and never drain.
- `POST /api/runtime/focus` is the sole browser focus mutation. It delegates one strict request to
  the injected invocation owner and returns the new runtime-bound invocation/manual terminal
  handoff receipt. It never edits legacy `work_ref`, `lane_ref`, `worker_ref` or launch assignment.

All GET query strings are at most 8,192 characters and reject blank, repeated, unknown or malformed
fields. All POSTs require one decimal `Content-Length` from 1 through 64,000, no
`Transfer-Encoding`, and `Content-Type: application/json`. Bodies must be one exact strict JSON
object. Every route retains exact loopback `Host`, optional exact loopback `Origin`, and
`X-Counterfoil-Token` checks plus `no-store`, `nosniff`, no-referrer and restrictive CSP headers.

`counterfoil-runtime-message-request-v1` has exactly
`{schema,project_id,replica_id,invocation_id,target_runtime_id,target_entity_id,message_id,retry_key,kind,payload,related_work_refs,related_record_refs,source_revision,expected_target_revision,response_to_message_id}`.
The authenticated service derives the governing source runtime/entity. Clients cannot supply
source attribution, delivery state, result, owner adapter, routing authority, provider-required
state or provider controls. A receipt is
`{schema:"counterfoil-runtime-message-receipt-v1",project_id,replica_id,sequence,envelope,digest,state,attempt_count,lease,result,refusal_reason,import_handoff_ref,awaiting_external,external_owner_ref,expected_owner_version,resulting_owner_version,observations}`.

`counterfoil-runtime-focus-request-v1` has exactly
`{schema,project_id,replica_id,invocation_id,target_runtime_id,target_entity_id,expected_revision,retry_key}`.
The canonical facade method is `RuntimeFacade.invocation_focus(InvocationFocusRequest)` and its
mutation port is `RuntimeMutationServices.invocation_focus(InvocationFocusRequest)`. The owner
creates the new runtime-bound invocation and terminal handoff preparation; no Task 9 route runs a provider.
Provider executable, argv, cwd, environment, native session, prompt, permissions,
approval, authentication, history, tool, subagent, compaction and checkpoint controls are absent.

Normal production mutation factories lazily compose `runtime_mutations.py` over the
existing message/projection/invocation services. Ordinary message sources and named-use
checks recover exact saved invocation/principal authority; absent or mismatched saved
identity refuses. Use gates delegate to `UseGate`, including latest projection, named
requirement membership/revision, applicability and exact supplements. New projections
bootstrap only the registered project root with its existing fixed non-agent scopes and
owner refs. Focus preserves grants and uses the authoritative successor ledger; no DTO
can add scopes, owner grants or provider execution.

`counterfoil-terminal-prepare-request-v1` retains exactly
`{schema,project_id,replica_id,invocation_id,expected_revision,retry_key}`.
Its production result is `counterfoil-terminal-handoff-preview-v1`, `status: manual-preview`,
with durable invocation `prepared`, `terminal_opened: false`, `provider_started: false`,
`delivery: unknown`, `capabilities: not-supplied` and
`reason_code: capability-selection-required`. It checks exact private projection file
identity/bytes and fresh saved authority; it supplies no command choice or terminal effect.
The additive CLI-only `counterfoil terminal open --file REQUEST --project PATH [--json]`
uses `counterfoil-terminal-open-request-v1` with exactly the prepare fields plus
`provider,provider_version`. Existing exact version-pinned capability manifests and
`RuntimeTerminalService` verify the supported native surface with its bounded version
probe, projection/file freshness and terminal reservation/retry/uncertain boundaries.
`MacOSTerminalLauncher` accepts only project cwd and the six existing COUNTERFOIL variables.
`counterfoil-terminal-open-receipt-v1` reports `status/delivery: launcher-accepted`,
`terminal_opened: unobserved`, `provider_started: false`; the core handoff retains false
terminal-visibility/provider-event/projection-read/model-compliance observations.
No browser terminal-open route or caller-supplied argv/env/grant fields are added.
The operator starts the provider manually; neither version selection nor launcher
acceptance is proof of authentication or native execution.

`runtime_tui_adapter.py` composes only the explicit
`counterfoil tui --project PATH --invocation ID` route over a saved invocation and exact main
`ProjectRef`/replica/private-root identity. It works for adopted Git and non-Git roots
and refuses reads that would adopt, migrate, bootstrap authority or choose a latest
invocation. Ordinary TUI entry retains Workspace. Entity/message pages keep bounded
opaque cursors; projection metadata shows the first bounded page and an explicit remaining
omission, and historical pins require a fresh named-use gate. Native history/execution
remain unobserved. Explicit focus creates a saved successor, preserving visible thread,
existing scopes/owner refs and prior attribution.

Projection metadata pages use indexed ordinal pagination with `limit + 1` rows and never
select prompt bytes. SQLite count work and old denormalized JSON parsing remain source-size
dependent; no Python-row improvement implies constant total SQL work. Handler effects and
completion recheck the scheduler's trusted clock in their transaction. Exact provider
outcomes and terminal mailbox completion publish together; historical separately staged
outcomes recover their saved identity/result without replaying the handler.

New runtime route errors are bounded `{error,code}` objects. Status/code pairs are: 400
`invalid-request|invalid-cursor|identity-mismatch|cross-replica-envelope-required`; 404
`runtime-not-found|message-not-found|projection-not-found`; 409
`revision-conflict|retry-conflict|stale-cursor|stale-projection|runtime-unavailable`; and sanitized
500 `local-operation-failed`. `needs-owner` and `unsupported` are ordinary 200 service outcomes.
New resources may return 201; exact idempotent replay may return 200. No success response implies
delivery, owner application, provider start, model attention or native acceptance beyond its exact
receipt.

## Budget and setup presentation

`context_budget.measure_launch_context(session, prompt, inventory, *,
allocated_input_tokens=None, capability_lifecycle=None)` returns `counterfoil-context-budget-v1`.
`prompt.utf8_bytes` measures the supplied UTF-8 string; `token_estimate` reports
`ceil-utf8-bytes-divided-by-4`, `exact:false`. Absent allocation gives `not-evaluated`;
an explicit positive allocation gives only `within-estimate` or `exceeds-estimate`.
No model window is inferred. Excluded provider surfaces and unknown capability lifecycle
states remain explicit. TUI context and provider summaries consume this report.

`setup.propose_setup(store, project, provider, session_id, *, environment)` returns a
validated proposal, receipt, exact plan and budget using captured source bytes. It binds the
session through Session binding (current Project, explicit session required): `session_id`,
else `COUNTERFOIL_SESSION_ID` in the `environment` mapping the caller passes (an empty mapping names
none); it never reads the process environment, and a foreign or unknown session is a typed
refusal.
`preview_setup(project, proposal)` produces the hash-pinned plan without writes. `apply_setup(project, plan, expected_plan_digest)`
owns locking, stale-pin checks, managed-byte preservation and journaled recovery. The strict
`counterfoil-project-setup-plan-v1` allows only three entry cards plus optional `.counterfoil/SETUP.md`;
owner recommendations never change the manifest.

The TUI `/setup` action calls these shared services through `asyncio.to_thread` in Textual
workers. Opening the view does not call a provider, create a session or write a plan.
`off` previews locally; `claude` and `codex` invoke the separate bounded read-only runner.
Apply requires the exact displayed 12-character digest prefix or full digest in a separate
field; the service receives the full digest. Before apply, `atomic_json` saves a mode-0600
copy under the private store's `setup-plans/DIGEST.json`, refusing symlinks and project-local
destinations and syncing its directories before apply. A storage failure prevents project
apply and retains the in-memory plan. An application failure retains the saved copy and plan
and shows an exact CLI retry command. An in-progress apply holds the screen until completion.
Provider generation remains navigable, and late results cannot cross session identities.

These reports are measurements and proposals, not project work records, skill-load evidence
or semantic acceptance. The service contract and recovery limits are in
[the session guide](../docs/COUNTERFOIL-SESSION.md#project-local-setup-service).

## Evidence assessment service

`assessment.py` is the shared CLI/inspector entry point; it performs no automatic
adoption or business operation. `assessment_sources.py` normalizes bounded public
sources; `assessment_rules.py` evaluates the frozen projection. The executable
fixture and check contract are in `session_tests/fixtures/assessment/`.

```python
list_work(project: Path) -> list[dict]
work_listing(project: Path) -> dict  # {works, coverage}
list_assessment_inputs(project: Path, work_ref: str) -> list[dict]
assessment_input_template(project: Path, work_ref: str, *,
                          sources: list[dict] | None = None,
                          checks: dict | None = None) -> dict
inspect_work(project: Path, work_ref: str, *, sources: list[dict] | None = None,
             input_file: str | Path | None = None) -> dict
assess(project: Path, work_ref: str, *, sources: list[dict] | None = None,
       persist: bool = True, input_file: str | Path | None = None) -> dict
assessment_history(project: Path, work_ref: str) -> list[dict]
read_assessment(project: Path, assessment_id: str) -> dict
review_assessment(project: Path, assessment_id: str, verdict: str, reviewer: str,
                  rationale: str, *, expected_digest: str) -> dict
assert_fresh(project: Path, receipt_or_id: dict | str) -> dict
```

Work references are `record:ID`, `file:relative/record.json`,
`file:relative/container.json#STEP-ID`, and `legacy:ID`. Listings return
`{work_ref,title,owner,lane}` and stop at 500 items. An unadopted canonical checkout
has a deterministic `readonly:` identity and supports inspection and
`persist=False`; persistence requires explicit adoption. Reads create no paths. Assessment services and context inventory accept the existing
exact `ProjectRef` alongside Path-compatible callers. TUI/guide/check/review/source reads
retain selected internal identity and nondefault private state. Internal handoff retains
its explicit project-scoped-service refusal; it never falls back to main.

Native source specs are `{provider:"claude"|"codex",path:absolute_JSONL_path,
work_ref?:explicit_reference,run_id?:selected_run,coverage?:declared_status,
project_id?:explicit_project,project?:canonical_repository_path,replica_id?:explicit_replica,
excluded_cwds?:[absolute_canonical_foreign_scope,...]}`.
Launch-linked specs additionally carry `launch_id` (Counterfoil identity) and
`provider_session_id` (native identity). In those specs the historical saved-source
`run_id` is retained as a Counterfoil launch alias, and is never used to select a native
run. Event sources expose native `run_id`/`provider_session_id`; `launch_id` and
`work_ref` are assigned only after the observed native identity matches the mapping.
Missing or different native identities remain unassigned and cannot reconcile a
capability. Coverage distinguishes `declared_work_ref` from the actually observed
`work_ref` and lists `associated_native_runs`.
Native cwd admission includes ordinary selected-owned descendants but refuses intervening
`.git`/`.counterfoil/project.json` owners and excluded internal content scopes. Codex turn-context
cwd is checked alongside session metadata and Claude cwd. Selected internal root-cwd logs
require exact supplied project/replica/Work/native-selector binding recovered from the
immutable saved source/launch association; this is supplied association, not independent
native ownership attestation. Later Work selection cannot relabel an earlier source.

Default mixed-owner capture refuses. Up to 32 explicit canonical foreign `excluded_cwds`
boundaries can select a slice; excluding selected-owned evidence refuses. Excluded line/cwd/
native-run coverage remains visible, call correlation resets across slices, and the entire
raw-log hash/length stays pinned. `native.source-exclusions` blocks unqualified acceptance;
a qualified review retains that coverage limit. Additive `native_scope` source-pin rows carry
canonical cwd, selected admission and `ownership_sha256`; freshness rechecks directory
identity, owner marker presence/absence and exact root/internal declaration bytes.

`sources=[]` disables discovery. `None` discovers native project logs, whose work
association remains unknown until explicitly provided. Provider/path/run scopes
isolate call correlation. Native capture remains partial even at EOF or a terminal
result. An invoked Skill/Read is a call observation. A load additionally requires
an associated result containing the exact nonempty bytes of the owner-declared,
project-relative capability definition. Structured `checks.capabilities.observed`
entries are separately labeled owner observations, not independent confirmation.

The snapshot (`counterfoil-work-snapshot-v1`) contains project identity/method metadata,
`work:{work_ref,title,owner,lane,body}`, `checks`, `owner_assertions`,
`source_versions`, `evidence`, `events`, `graph:{nodes,edges}`, `coverage`,
`trace_assertions`, `declared_hash_mismatches`, `source_specs`, `limits` and
`method_projection`. Related records include inbound work associations and
outbound/transitive dependency closure. File work dependencies retain their
mandatory evidence closure. Ordinary `.json` Work uses the existing shared Work-entry
schema and selected step fragments traverse only their dependencies, while pinning container
bytes. Mandatory transitive hash contradictions/missing files remain blocking; arbitrary
JSON does not become Work from an evidence key. Historical minimal `.counterfoil.json` dependency
envelopes remain compatible; exact shared file pins do not erase distinct selected fragments. Graph edges come from actual declared links, evidence
references and dependency fields; timestamps do not create edges.
Explicit `file:` dependencies and `{path: ...}` declarations use the same path
admission checks at the project root as in nested directories. Bare text-file paths
(including `child.counterfoil.json`) are captured too; ordinary bare IDs and typed
`record:`/`legacy:` references remain owner graph references. Transitive child
evidence retains mandatory status, original-byte pins and the declaring child's
hash assertions. Dependencies in every retained related record body seed the same
file traversal, including record-to-file-to-file chains. Graph edges keep the
declaring record identity; unresolved typed owner references reach the handoff
closure gate. A changed child invalidates the assessment and its review.

Pins have one of these shapes:

```json
{"kind":"file","path":"work/evidence.md","sha256":"...","bytes":42}
{"kind":"log","provider":"codex","path":"/absolute/log.jsonl","sha256":"...","bytes":42}
{"kind":"record","id":"work-id","revision":1,"sha256":"..."}
{"kind":"legacy","id":"work-id","revision":1,"sha256":"..."}
```

File hashes cover the original bytes actually read. Record hashes cover canonical
JSON of the exact current row. A missing log is pinned with `sha256:null,bytes:0`.
These are current captured versions, never inferred worker-read versions. A
changed related-record membership also makes an assessment stale.

Evidence entries are `{ref,role,mandatory,content,projection,source_version}`.
`projection` is `exact` or `redacted`; redacted projections are incomplete, despite
retaining the full source hash. Method/context metadata receives the same redaction
policy and reports `method_projection`. Nothing is silently truncated. Handoff
consumers must enforce mandatory-content completeness and explicit omission rules;
a qualified assessment review alone does not restore redacted required bytes.
Source data and provider metadata are untrusted. Hidden reasoning and secrets are
redacted, not executed. Bounds fail closed: 1 MB text files, 4 MB native logs,
8 MB original capture, 1000 public events, 12 MB normalized snapshot and 14 MB
assessment receipt. Check families contain at most 80 entries. No live connectors.
Assignment redaction scans whole keys before matching sensitive values, preserving
long Unicode/ASCII source words without truncation and detecting sensitive assignments
inside nonsecret values. The observer still redacts before excerpt truncation.

An assessment (`counterfoil-assessment-v1`) returns:

```text
{id,created_at,project_id,work_ref,method_digest,method_revision,
 source_versions,coverage,findings,workstreams,distinctions,states,
 accounting_partitions,learning_lineage,limits,snapshot,digest,
 persisted,review,stale,stale_reasons}
```

Every finding is `{id,rule,ws,severity,message,evidence_refs,owner,next_action}`;
severity is `error|question|info`. `workstreams` always has WS00–WS05 entries with
`{id,status,finding_ids,reviewed}`. Its clean status means “no structural
contradiction observed”, never semantic certification. `distinctions` preserves
`declared`, `observed`, `assessed`, `reviewed`. `states` separates `execution`,
`capture`, `remote_verification`, `artifact_acceptance`. Remote verification exposes
dated legacy assertions with `fresh_remote_check:false`; matching run/ledger
metadata admits `.counterfoil/runs/RUN/verification.json`, whose supplied identity fields
must match. No remote check is performed. Domain acceptance remains its owner's
assertion and never follows from trace completion.

`digest` binds immutable receipt content, including the frozen snapshot. Dynamic
`persisted/review/stale/stale_reasons` are excluded. `assert_fresh` verifies receipt
integrity and current work/method/source versions; any attached review must also
match its saved explicit decision. Consumers should pass the saved assessment ID
or the result of `read_assessment`, not synthesize a review.

Persistence uses separate append-only `counterfoil_assessments` and
`counterfoil_assessment_reviews` tables in `.counterfoil/state/work.db`; primitive schema stays
version 1 and the legacy owner database/review tables are untouched. Transactional
project identity checks and a project lock serialize reviews with method changes;
source pins are rechecked under the write transaction. External owner files are
not locked by Counterfoil, so the trusted-local-host concurrent-file-write limit remains.

History returns newest-first summaries `{id,created_at,digest,project_id,work_ref,
method_revision,review,findings,stale,stale_reasons}` (maximum 100). Reading a receipt
computes stale status without saving. Review returns an
`counterfoil-assessment-review-v1` receipt with `id,assessment_id,assessment_digest,
project_id,work_ref,method_digest,method_revision,source_versions,verdict,reviewer,
rationale,created_at,limits,unresolved_findings,authorization`. Verdicts are
`accepted|accepted-with-gaps|returned|rejected`. Reviewer and rationale must be
nonblank; the exact `expected_digest` is mandatory. Errors and material questions
block unqualified acceptance. A qualified review retains the rationale, exact
unresolved findings and named limits. One assessment gets one explicit decision;
concurrent second decisions fail rather than overwrite. A later decision needs a
new assessment. Stale or unrelated-project receipts cannot be reviewed or reused.
All service validation failures raise `ValueError` (filesystem failures may raise
`OSError`); callers must report them rather than presenting fallback success.


### Separate inputs for strict existing owners

If an existing work schema forbids `checks`, supply the optional `input_file`
argument. It admits only a project-relative `.counterfoil/review-inputs/NAME.json` file:

```json
{
  "schema": "counterfoil-assessment-input-v1",
  "project_id": "the exact inspected project ID",
  "work_ref": "file:documents/example/work.json",
  "base_source_versions": [],
  "method_digest": "optional exact current method digest",
  "checks": {}
}
```

Use `assessment_input_template(project, work_ref, sources=selected_sources,
checks=check_input)` to prepare exact current descriptor bindings. It returns
JSON-compatible metadata only and does not create directories, files or adoption
state. Omitting `checks` yields an empty check object with no domain-family obligations
and no semantic certification. Supplied checks must be sanitized; the returned descriptor is an independent
JSON value. The helper pins the current method digest and selected sources, and
requires an explicit caller write before it can be applied. Keep the same selected
native sources when applying the resulting descriptor. The example's empty array is a
placeholder, not a valid binding for existing work. All base pins must equal the
current base capture, in order; wrong project/work IDs, stale pins and a changed
optional method digest fail closed. The descriptor becomes a mandatory pinned
source. Its structured fields replace the assessment check input only, leaving
domain work/review schemas and files unchanged. Findings reference the descriptor;
`snapshot.input_file` and `checks_provenance` preserve its owner-assertion status.
Freshness reconstructs with that exact descriptor. Capability definition files
added by descriptor checks are separately captured and pinned.

`list_assessment_inputs` lists up to 100 matching descriptors as
`{path,schema,work_ref,project_id,freshness}` without applying them or creating a
directory. Its `freshness` explicitly says not assessed; only applying the selected
input validates all current base pins. No descriptor is silently selected.


Accounting only treats an explicitly supplied `calls:[]` with declared complete
coverage as a zero-call assertion. An absent collection produces a material
question. Connector, account, period, lane and evidence references must be nonblank
strings of at most 500 characters; invalid or unknown values produce an identity
gap and are excluded from partitions. Their indices and invalid fields remain in
`distinctions.observed.accounting_unpartitioned_calls`, and their original assertions
remain in the snapshot. No missing/null identity is coerced into an account key.

Declared source hashes are compared for every admitted direct, related-owner and
nested dependency evidence item. Mismatches retain `declaring_owner`, `path`,
`declared`, and `actual`. Their error findings reference both the declaring owner
and the file, and assign correction to that declaring owner. Retaining the current
bytes does not waive an incompatible hash declaration elsewhere in the closure.

## CLI, session work, exact handoffs and method 2.1.0 upgrades

`review_cli.configure(commands)` and `review_cli.dispatch(args, store, project,
session_id=None, *, environment)` serve top-level CLI and the interactive shell.
A resumed shell passes its exact session ID and canonical project; ambient cwd never
chooses a second project/session. The session a command acts on is chosen by
`session_binding.bind_session` (existing-only, Project target an exact `ProjectRef` or
adopted `Path`): attached shell, then `--session`, then the `environment` mapping's
`COUNTERFOIL_SESSION_ID`, which the CLI edge passes in as `os.environ`; `dispatch` itself never
reads the process environment. A binding refusal is a typed `ValueError`. `work select`
and `work clear` with no bound session ask again for the Project's Standing session
(refused for an internal Project); `work list` only checks a session that was named.
Read routes never adopt, create session state, or choose an input descriptor; in an
unadopted project they act on no session. CLI check passes only
`selected_sources(session, work_ref)`: explicitly work-associated logs, never discovery
or a relabeling of old logs.

`Store.select_work(session_id, work_ref, *, lane=None, worker=None)` returns
`{session_id,project_id,work_ref,lane_ref,worker_ref}` and requires an already
project-bound session and a valid owner reference. `work_ref=None` clears all
three association fields. These fields are explicit nulls for unassigned sessions
and appear in future launch prompts, immutable snapshots and receipts.
`Store.add_source(session_id,provider,path,*,launch_id=None)` resolves work/run
from the saved matching launch receipt when supplied. New Codex receipts retain the
native session ID from the project-matching header of the uniquely prompt-linked
log; Claude receipts already retain the explicitly launched session ID. Existing
source associations never change. `selected_sources` upgrades old source shapes in
memory only, using a matching saved receipt and the source's historical work ref.
For old Codex receipts without a native ID, this requires the exact saved log path,
the unique-prompt linkage receipt and its current project-matching native header.
Missing receipts or native mappings fail unassigned. No association is derived from
today's selection, and manual/old unassigned sources stay unassigned. Frozen
assessment source specs retain the mapping used for that assessment; old receipts
are not rewritten or retroactively reinterpreted by session lookup.

`handoff.py` public JSON-compatible services:

```python
preview_handoff(project: Path, work_ref: str, budget: int = 256000) -> dict
pack_handoff(project: Path, work_ref: str, output: str | Path,
             budget: int = 256000) -> dict
verify_handoff(project: Path, packet_path: str | Path,
               work_ref: str | None = None) -> dict
```

Preview returns `{ready,budget,required_bytes?,bytes?,packet?,reason?}`. Invalid
budget types/ranges raise; missing/stale/unreviewed assessments, incomplete required
projections and overflow return `ready:false`. Pack refuses these states. It reads
the latest saved assessment ID through `assert_fresh`, requires its persisted
accepted/accepted-with-gaps decision, and checks freshness again before commit.
A qualified review retains its full rationale, unresolved findings and limits.
A redacted required method/check/evidence projection cannot become an exact packet.

Envelope `counterfoil-handoff-v1` has `budget`, `declared_bytes`, `digest`, project/work/
assessment/method IDs and digests, source versions, exact persisted review, limits,
full snapshot metadata, structural assessment fields, admitted `evidence`, and
`omissions:[{path,reason,sha256,mandatory:false}]`. Evidence is sorted by reference;
mandatory items and their actual dependency closure remain. Traversal starts from
the selected work graph identity as well as mandatory evidence; a registry step
fragment maps to its captured owner file without dropping the step's outgoing
dependencies. Unresolved required targets block preview and pack. Optional items are
admitted greedily in reference order only with exact projections and their dependency
closure. The required-byte lower bound already includes optional omission descriptors.
The transport limit is configurable from 1 to 32,000,000 bytes and defaults to
256,000. It does not bound native providers' implicit context or allow removing
required deciding evidence. Source capture retains its narrower upstream limits.

The wire format is canonical sorted-key JSON, `ensure_ascii=False`, separators
`(',', ':')`, no NaN and no trailing newline. `declared_bytes` reaches a fixed point
including its own digits and the 64-character digest. SHA-256 covers the canonical
whole envelope with only `digest` removed. Verify reconstructs the canonical packet
from the latest fresh persisted assessment/review and the declared budget, and
requires identical bytes. Reformatting, reordering evidence, recalculating a forged
digest, changing omissions or review fields, new unreviewed assessments, and source/
method/project changes all fail verification. Historical packets remain files but
are no longer current handoffs after those changes.

Output policy deliberately preserves **all existing files**: pack requires a new
`.json` filename and an existing parent, rejects symlinks, secret/state/excluded
paths and native instruction names, stages a private file, then atomically links
it into the final destination without overwriting. Relative output/input packet
paths resolve against the selected project. Failure leaves no new empty destination.
External owners do not share Counterfoil's lock; source pins are rechecked before commit,
not protected by a global filesystem transaction. Verify is read-only.

`method_upgrade.preview_upgrade(project)` returns `counterfoil-method-upgrade-v1`:
`{from_version,to_version,expected_revision,expected_digest,conflicts,changes,ready,
already_current?}`. Changes are exact `{path:{before,after}}` previews.
`apply_upgrade(project,expected_revision,expected_digest)` requires those current
pins and returns `{applied,method_version?,...project_context}`. Reapplying old pins
fails; explicitly applying a fresh already-current preview is a no-op.

New adoptions use 2.1.0. Existing adoption never upgrades automatically. Known 2.0.0
base clauses and guide are retained in code for three-way comparison. A base clause
must appear exactly once, unchanged, in each corresponding current clause/guide;
custom prefix/suffix content survives insertion of the new clause. Unknown/edited/
ambiguous bases produce conflicts and no writes. No launch snapshot is rewritten.

`project_lock(project, *, write=True)` is reentrant per thread and serializes policy
readers/writers via a project directory flock; writers also retain the existing
`.project.lock`. Directory locking permits read-only clones without creating ignored
lock files. `load_project` and `project_context` participate. Upgrade stages a bounded
private `.counterfoil/.method-upgrade.json` rollback journal and fsyncs it before replacing
method, guide and manifest. Exceptions restore the original exact bytes; if rollback
itself is interrupted, reads fail closed until explicit apply with the original pins
restores the old state and retries. Unknown external edits stop recovery without
clobbering them. This protects cooperating Counterfoil readers, not arbitrary native reads
or external owner writers. No cross-filesystem atomicity is claimed.

Machine schema: `session_tests/fixtures/assessment/handoff.schema.json`. The check
input schema remains `session_tests/fixtures/assessment/schema.json`.

## Authenticated inspector review API

`web/review.js` supplies the work-review surface within the existing vanilla project
shell; static routes include `/review.js`. The module renders untrusted reads using
DOM/textContent, keeps inspection selection browser-local, and exposes no assignment
or generic domain-write endpoint. Work reference, lane/worker and current method are
shown separately from the saved next-launch assignment. The four review distinctions
and four execution/capture/remote/artifact states remain separate.

All routes below require exact loopback Host, same Origin when present, and the current
`X-Counterfoil-Token`, including GET reads. Errors are JSON `{error}`. POST bodies require
application/json, 1–64,000 bytes and an exact object key set; duplicate JSON fields,
nonfinite numbers, malformed types and extra authority fields fail closed. Work-query
strings are bounded to 8,192 characters with single, nonblank expected parameters.

| Route | Input | Result / side effect |
| --- | --- | --- |
| GET `/api/health` | none | `{session,status:"ready",app_version}` |
| GET `/api/works` | no query | `{project_id,adopted,writable,works,coverage,limit:500,assignment:{work_ref,lane_ref,worker_ref}}` |
| GET `/api/work` | `work_ref` | `{project_id,writable,snapshot,inputs,history,input_template}`; current inspect_work, matching descriptor paths, newest-first history; no assessment creation |
| GET `/api/assessments` | `work_ref` | `{history}`; at most 100 saved summaries and dynamic stale reasons |
| GET `/api/assessment` | `work_ref,assessment_id` | exact read_assessment receipt; rejects another work or project |
| GET `/api/workstreams` | `project_id,scope,replica_id?`; work scope also requires `work_ref`; optional `work_session_id,ws,cursor,limit` | independent `counterfoil-workstream-page-v1` projection, six WS, shared/unattributed context, truthful coverage and backend cursor; no session/selection/provider write |
| POST `/api/check` | `{project_id,work_ref,persist:bool,input_file:null|string}` | shared assess result; descriptor admission/freshness is validated by the engine |
| POST `/api/review` | `{project_id,work_ref,assessment_id,expected_digest,verdict,reviewer,rationale}` | shared explicit review receipt; stale/wrong digest preflight returns 409; other service validation returns 400 |
| POST `/api/handoff/preview` | `{project_id,work_ref,budget:int}` | shared complete preview envelope/readiness and omissions; writes no file |

The session's canonical project path is authoritative; a browser cannot supply another
project directory or native source paths. Check and inspection use exactly the CLI's
`selected_sources(session,work_ref)`: only existing launch-bound associations, no ambient
log discovery or relabeling based on what the browser happens to show. `persist:true`
and review require an adopted project-bound session; unadopted and legacy unbound
sessions can inspect and explicitly `persist:false` without any project adoption/writes.
Read-only inspection never evaluates or saves a new assessment. Existing `/api/state`
also includes null-or-explicit work/lane/worker refs without changing them.

Opening work loads its current snapshot and newest saved assessment, if one exists.
Subsequent refreshes retain the chosen receipt; the check action explicitly changes it
to the just-created result. No refresh records a review. A current-source option clears the displayed assessment
without deleting its saved receipt. `input_template` supplies shell-quoted resume and
check commands for this exact session/state directory, preserving source association. Review dialogs bind immutable
IDs/digest and preserve rationale on failure. Server checks remain authoritative even
when a browser's displayed source capture is stale. Source text is evidence only.
The browser offers explicit verdict choices without classifying finding severities
as acceptance blockers. The shared review service alone determines verdict eligibility;
its rejection is shown in the dialog with the user's reviewer and rationale preserved.

`cli.server_info` accepts the original health contract for shutdown compatibility and
returns its optional `app_version`. `ensure_server` reuses an exact current version,
authenticates and stops an older/versionless inspector, then starts and verifies a new
one. Newer or unparseable versions refuse automatic replacement. Failed shutdown stops
replacement. The original POST `/api/stop` body remains `{}`; no PID signalling, native
worker termination, launch mutation or session erasure is involved. Use the new URL/token
returned by `counterfoil inspect` after replacement; old browser tabs cannot reconnect themselves.


## Historical explicit owner declarations (application 0.3.1)

`counterfoil init [PROJECT] --owners FILE` accepts a UTF-8 JSON object, capped at
64,000 bytes. `FILE` may be outside the project; every declared content path is
relative to the selected project. Duplicate JSON keys, unknown fields, symlinks,
missing paths, parent/absolute paths and secret/excluded directories are rejected
before adoption creates any paths. The programmatic equivalent is
`initialize(project, owners=Path(...))`. The exact configuration is:

```json
{
  "schema": "counterfoil-owners-v1",
  "bindings": {
    "work": {"kind": "files", "path": "documents/nested"},
    "graph": {"kind": "files", "path": "relationships.txt"}
  },
  "observation": {
    "records": ["additional/work.json"],
    "ledgers": ["audit/events.jsonl"],
    "roster": "team.json"
  },
  "context": ["policy/local.txt"]
}
```

Only `schema` is required. Optional `bindings` accepts any subset of `work`,
`evidence`, `claim`, `inquiry`, `change`, `handoff`, `review`, `learning`, `reuse`,
`resource`, `graph`. Every binding contains exactly `kind` and `path`. A `files`
owner is an existing regular file/directory, left read-only. A `sqlite` binding
must name `.counterfoil/state/work.db`; omitted primitives use that fallback. External
owners may not occupy the fallback path. An existing `.counterfoil/work.db` blocks new
adoption unless explicitly bound as a `files` owner. No import or migration occurs.
Map all primitives that database already owns, including its graph, to preserve
its authority. Other unmanaged Counterfoil artifact collisions still fail closed.

Optional `observation` accepts exactly `records` (JSON files or directory roots),
`ledgers` (JSONL files), and `roster` (one JSON file). Each array and `context` has
at most 16 distinct paths. Context files must be UTF-8 `.md`/`.txt`, at most 16,000
bytes each. Their actual content is included in the supplied project context and
method digest, so edits stale reviews, handoffs and launch context. Declarations
are stored as manifest `bindings`, `observation` and `context` fields. Repeated
adoption is idempotent; a different supplied configuration fails, including during
interrupted adoption recovery. There is no configuration-update command in 0.3.1.

A manifest's nonempty `profile` label is compatibility metadata only. It does not
select adapters, additional rules, roots or digest identity. Missing observation
and context fields in older manifests mean no additional declarations. Folder
names such as registry, wiki, lanes and department carry no authority by themselves.

Work listing recursively enumerates JSON under declared work/evidence/claim/
inquiry/change/handoff roots plus `observation.records`, bounded to 1,000 visited
directories and 500 files/items. It supports object records with a nonempty
`title`, `outcome` or `work_id`; if present, evidence/claims/open_questions/
dependencies must be arrays. `schema` labels do not choose policy. It also supports
a legacy step container `{ "steps": [{ "sid": "step-1", "title": "Step" }] }`,
with unique bounded IDs addressed by `#step-1`. No specific filename is required.
Unsupported, malformed or unavailable JSON candidates within a declared listing
root are omitted individually with explicit coverage details; supported work
remains available from the same authoritative root. Explicit `inspect_work` on
any such candidate still fails closed. Unadopted projects return
no automatic work listing; explicit `file:` and `legacy:ID` review stays read-only.
`legacy:ID` supports the existing `.counterfoil/work.db` events/heads layout only.

The inspector observes declared record roots and review JSONL bindings. It reports
unsupported formats and undeclared roster coverage. Its record projection is
capped at 80 files; step containers remain available through work listing/detail.
For a selected internal project, inspector state and shell status read only that
project's primitive database and file owners. Main-project observation excludes
direct internal content scopes even under a broader declared root; direct roster
and ledger paths inside another project scope are refused.

The separate workspace status service is `workspace_status(state_root,
entry_repository) -> WorkspaceView`. `WorkspaceView.repositories` contains frozen
`WorkspaceRepositoryStatus` rows and each row contains frozen
`WorkspaceProjectStatus` rows keyed by the four-part tuple `(repository_id,
project_id, replica_id, checkout_id)`; the checkout ID distinguishes linked Git
worktrees without a replica.
`repository_paths` and `project(key)` are convenience accessors; a plain project
ID is refused when it matches multiple repositories. Project rows include typed
reasons, `database_state`, `last_revision`, `last_updated_at`,
`last_revision_replica_id`, lifecycle bucket counts, contributing replica counts,
declaration/default-loadout states, and explicit unknown provider/external health.
`preview_registry_change` and
`apply_registry_change` own explicit repository membership; status only reads it.
SQLite reads create no WAL/SHM sidecars; a live WAL is `wal-unobserved` and has no
record freshness claim. Internal declaration integration is checked against the
main project's committed policy and authorized integration tree, not an uncommitted
policy edit or feature HEAD. The committed integration-tree root manifest must pass
strict duplicate-key and project-contract validation using its own pinned
committed-tree owner paths, never feature-checkout path existence, before authorizing `valid`.
Default-loadout availability checks required and
optional context with the launch resolver's bounded reader; only absent optional
files may be omitted.

The inspector's authenticated `GET /api/workspace`, `/api/project`,
`/api/loadouts`, and `/api/loadout` routes require the exact current
`WorkspaceProjectKey` as query fields `repository_id`, `project_id`, and
`checkout_id`, plus `replica_id` only when one exists. `/api/loadout` also
requires one bounded `loadout_id`. They return `counterfoil-workspace-view-v1`,
`counterfoil-project-detail-v1`, `counterfoil-loadout-list-v1`, and
`counterfoil-loadout-resolution-v1` respectively. The workspace response contains
only the selected repository and project row; unrelated registered repositories
and sibling projects are not serialized. The project response contains selected
status and bounded declaration metadata. The loadout resolution excludes copied
`supplied_text`. Host, Origin, token, exact query keys, saved-session project
route, and current checkout identity are checked before a project-status or
loadout read. Main legacy sessions may lack a saved replica field; the current
main `ProjectRef` supplies it. An invalid route or moved checkout fails closed.
These GETs do not call observer bookkeeping, registry/project/loadout writes,
managed start, provider launch, or Git mutation.

`workspace_cli.py` adds `workspace status`, `workspace repository register|remove`,
`project list|create`, `loadout list|show|save`, and `session new|custom` to the installed
CLI. Each `--json` result has a versioned schema and a typed `result`; errors use
`counterfoil-cli-error-v1` with a sanitized code. The CLI only parses, redacts copied
source text, and serializes shared-service plans and receipts. Registry exact retries
read their already-validated receipt through `registry_retry_receipt`; loadout-save
previews include a complete digest-bound plan that `--plan-file` can replay after
apply. `session new` uses only the selected project's default loadout; `session custom`
chooses either one saved `--loadout` or an ad hoc `--package`/`--skill` set, never both.
New/custom sessions require explicit Work and provider in this CLI, return a
nonzero status with typed findings when unready, and never fall back to an unmanaged
session. `session start` remains provider-free and `resume SESSION_ID` remains exact.
An exact managed-launch retry can name `--work-session-id ID` on apply to read its
private immutable intent without refreshing edited source bytes; the CLI checks the
selected repository, project, Work, provider, selection, digest, and retry key
against that intent, then checks the source Git checkout/common-directory pins and any
started checkout/replica identity before delegating to `apply_managed_session`.
Edited source bytes do not invalidate a completed receipt, but a replacement checkout or
replica does. Malformed private intents return a sanitized versioned error without a write.
Roster support is the narrow `roles:[{lane,name,onboarded_skills:[{id}]}]` structure.
Ledger support is the existing event object structure with `event`, `contract`,
`lane` or declared roster `role`, optional `session_id`, `worker_session_id`, `ts`,
`verdict` and review details. These are owner assertions. It never infers a lane
from a directory or reads sibling reports/wiki links. Declared evidence links
remain observable. A mapped graph remains with its external owner. Native logs
retain project and launch identity scope; no special recall script is recognized.
The old observer `recall_count` field is inert, retained at zero for compatibility.

`checks` supports `applicable:["capabilities","comparisons","accounting","learning"]`
as an optional declaration. Each family is evaluated when its input exists or it
is named applicable. A declared family with missing input yields a material
question; an entirely undeclared family adds no obligation. Explicit
`not_applicable` with a reason remains supported. Unknown families are rejected.
An empty check object proves no domain coverage. Review remains an explicit
operator assertion, and exact-version freshness/mandatory closure are unchanged.

Run the neutral example from the repository root:

```sh
python3 examples/owner-declarations/prepare_example.py
```

It creates only a new temporary project, adopts explicit nested owners, prints
CLI commands and asserts that CLI listing, observer projection and declared
context agree. It does not launch a provider or modify an existing project.


### Partial owner listing and hidden paths

`work_listing(project)` returns `{works:[...],coverage:{status,scope,omitted:[...]}}`.
Each omitted candidate has `{path,status:"unsupported-or-unavailable",reason}`;
reasons are sanitized and capped at 300 characters. Status is `partial` when
candidates were omitted and `bounded` otherwise; bounded never means complete
world/project coverage. Traversal/file-count limits still fail closed.
`list_work(project)` remains a rows-only compatibility wrapper. `/api/works`
retains its `works` array and adds structured `coverage`; the inspector's work
count visibly identifies partial coverage and the number of omitted inputs.
Both plain `counterfoil work list` and `counterfoil work list --json` emit per-candidate
coverage notices to stderr. JSON stdout remains the existing array for consumers.

Safe hidden records and nested hidden directories are supported consistently in
owner declarations, assessment, declared-root discovery, observer record projection
and declared evidence links. Project-relative path admission is shared through
`owner_path`; `.git`, `.ssh`, `.aws`, `node_modules`, secret/credential/password/
token names, `.env*`, parent escapes and symlink components remain excluded.
Hidden paths are not discovered outside explicitly declared roots or links.
