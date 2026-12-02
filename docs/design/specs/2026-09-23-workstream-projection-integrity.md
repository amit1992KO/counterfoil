# Work-scoped inspector projection integrity

Status: implemented · 2026-09-23 · Shipped in 0.8.0

## Outcome

The inspector's default six-workstream view describes the selected work, not a capped sample of the
entire project. Every count states what was returned and what is unknown or omitted. Shared project
context and unattributed evidence remain visible but cannot be mistaken for work-owned evidence.

The existing project-wide observer remains available as a clearly labeled compatibility view. Its
legacy caps are not reinterpreted as complete project totals.

## Current failure

`Inspector.state()` passes only project and saved sources to `observer.snapshot()` and appends the
selected `work_ref` afterward. The observer independently enumerates fallback primitives, declared
file roots, roster, ledgers, and logs for the project. It prioritizes the work root, reads at most 80
records, and keeps the first 180 items per workstream. Generic accepted work objects receive a
WS04 `Versioned handoff` item whether or not a typed handoff exists. File-owned Change and Learning
have no owner-specific projection path; Learning is excluded from generic record enumeration.

Consequently, the observed counts are a biased project-level sample. An empty WS03 or WS05 is not
evidence that the selected work has no change or learning, and a populated WS04 is not proof of a
real handoff. Filtering only native log sources would not fix this because project records are read
independently.

## Scope contract

Add a `counterfoil-workstream-page-v1` read model with an explicit scope:

```text
scope = work | project
project_id
work_session_id? | saved_session_id?
work_ref? | lane_ref? | worker_ref?
method_revision | method_digest
source_pins
workstreams[WS00..WS05]
shared_context
unattributed
coverage
next_cursor | complete
limits
```

The default UI requests `scope=work` for an explicit `work_ref`. It may default that parameter from
the saved session's current selection, but opening another work in the browser changes view state
only; it never calls `Store.select_work()` or rewrites any launch association.

`scope=project` preserves the legacy overview under an explicit label. `/api/state` stays compatible
while the new authenticated `GET /api/workstreams` endpoint owns scoped paging. No endpoint treats a
timestamp, current branch, current selection, path proximity, or prose similarity as provenance.

## Evidence categories

Each item has two orthogonal fields. `ownership` is `selected-work`, `other-work`, `project`, or
`unknown`; `relation` is `root`, `declared-dependency`, `transitive-dependency`, `shared`, or
`unattributed`. The exact requested file/record ref establishes the selected root identity; an
optional identity inside its body must agree, but old valid work records need not duplicate a
`work_ref` field. This avoids forcing a shared policy source to choose between project ownership and
a declared relationship to selected work.

Reported observations, computed results, assessments, and reviews remain distinct. Structural
assessment findings from `inspect_work()` may be linked but are not counted as observed workstream
evidence. Old launches keep the immutable work association saved at launch; changing selection does
not relabel them.

## Owner-specific projection

Introduce read-only adapters selected by primitive, manifest binding kind, and an explicit supported
schema registry. Provide adapters for fallback SQLite records and supported file-owned Work,
Evidence, Claim, Inquiry, Change, Handoff, Learning, Review, Reuse, and Resource records.

The registry names every supported JSON object/JSONL-row schema. A shared root is dispatched by the
row's schema and primitive, never its directory name. The only schema-less compatibility reader is
the exact requested work root with the already-supported structural work fields; unrelated
schema-less files are unsupported. Adapters validate bounded fields and emit typed items with stable
IDs, source pins, exact owner reference, association category, and workstream. They never infer
owner semantics from a folder name, profile label, or arbitrary prose. Unsupported
Markdown/JSON/JSONL owner formats return a
coverage omission such as `unsupported-owner-format`, not a semantic zero.

A work sidecar may expose an outcome and interpretation in WS01, evidence/claims in WS00, and open
questions/limits in WS02. `next_action`, `registry_ref`, or a version field is a continuity pointer,
not a validated handoff. WS04 requires an explicit Handoff owner object or typed continuity
assertion. WS03 and WS05 require typed Change and Learning owner records respectively.

## Bounded capture and pagination

Enumeration first establishes the eligible scoped candidate set and pins its owner/source
versions. It uses new bounded iterator/page APIs rather than `declared_files()` or
`PrimitiveStore.list_records()`, whose existing whole-owner bounds remain unchanged. File enumeration
captures sorted relative path plus identity/digest; SQLite enumeration captures stable record ID and
revision in one read transaction. Selected work and directly declared references are included first.
Remaining candidates are ordered deterministically and sampled fairly across workstream, owner, and
item type. One busy owner cannot consume every slot.

Every workstream reports:

```text
enumerated | eligible | returned | omitted_by_reason | has_more
```

If enumeration itself hits a bound, `enumerated` and the total remain explicitly partial. The UI
must say `N captured`, `N of M`, or `N captured; total unknown`; it must never display `items.length`
as a complete total without proof.

Cursors are opaque, bounded, integrity-protected authenticated-request inputs tied to schema,
project, scope, exact work identity, filters, page size, owner/source revisions, and last stable
position. A mismatch is `invalid-cursor`; changed source bytes are `stale-cursor`, including
same-size/same-mtime changes. Page unions contain no duplicates and have stable order for unchanged
pins.

Each page recomputes a membership digest over the bounded file listing and SQLite record heads. The
capture ID is a digest of scope plus that membership fence and admitted source pins. Insertion,
deletion, or head revision between pages makes the old cursor stale. If an owner exceeds the
enumeration ceiling, coverage reports a partial membership fence and totals unknown; it does not
promise paging beyond the fenced set.

## Capture consistency and UI

Each response includes one capture ID, owner-membership fence, and exact source pins. If inputs
change during enumeration or rendering, the response is refused or explicitly stale; it is not a
mixed-time snapshot.

The UI leads with the exact scope and work reference. Project context is a separate sidebar/layer.
Coverage and omission reasons are separate from findings and review status. Empty workstreams say
`No scoped evidence captured` and surface whether the owner was supported, unavailable, omitted, or
truly enumerated empty. Backend cursors power `Load more`; slicing an already capped browser array
does not count as pagination.

The graph links only proven work/lane/worker relationships. Shared and unattributed nodes use
distinct styling and labels. Browser refreshes discard responses for a scope/cursor that is no
longer active.

The work-review module dispatches an explicit selection event/ref generation to the overview module;
the two JavaScript modules do not maintain uncoordinated private scope. Full `inspect_work()` is an
optional detail/assessment read, not a prerequisite for a page: missing or over-budget linked
evidence yields coverage rows while the selected root page remains available.

## Security and compatibility

- Retain exact loopback Host, Origin, token, CSP, no-store, nosniff, and no-referrer protections.
- Bound query length, reject blank/repeated/unknown fields, and validate `limit` and cursor size.
- Treat labels, refs, excerpts, paths, and errors as untrusted; redact before bounding/rendering.
- The new route is read-only and cannot select work, revise methods, launch/stop providers, or
  mutate Git/lifecycle state.
- Keep `/api/state` and legacy observer tests as project-overview compatibility behavior, with an
  explicit `scope: project`, `legacy-capped`, totals unknown, and partial-coverage labeling. The new
  route does not call `/api/state` or persist its `source_changes` refresh bookkeeping.
- Version the new schema independently of application and method revisions.

## Acceptance

- Two work refs in one project produce disjoint work-owned items; shared context is labeled shared.
- An unrelated record remains absent even when it is newer or appears under the prioritized root.
- More than 80 records and more than 180 items do not hide selected/direct evidence.
- More than 500 files/record heads page without invoking the old whole-owner refusal; insertion or
  deletion between pages stales the membership fence.
- Explicit file-owned Change and Learning records project into WS03/WS05; unsupported owner files
  create coverage gaps rather than false absence.
- WS04 appears only for a typed handoff/continuity assertion.
- Page union is stable and duplicate-free; changed bytes stale the cursor.
- Old logs without exact association stay unattributed; launch selection is never rewritten.
- UI scope switches and refresh races cannot display the prior work's response under the new label.
- All six workstreams remain present, with honest empty/partial coverage semantics.
