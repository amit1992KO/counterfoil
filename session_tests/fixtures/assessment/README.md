# Synthetic check contract

This contract was introduced in 0.3.1. `structural.json` supplies fictional capability, comparison, accounting and learning
inputs. [schema.json](schema.json) describes the typed check payload; runtime validation
also enforces cross-field chronology, lineage and evidence rules. A family applies only
when present or named in `checks.applicable`. A named family with missing input creates a
material question. An absent undeclared family adds no obligation and proves no domain
coverage. Unknown family names are rejected.

Place `checks` in the top-level file work object or fallback work `body`. For
example, `{"applicable":["comparisons"]}` declares a comparison requiring evidence. Each
family can instead be `{"not_applicable":true,"reason":"specific scope reason"}`;
this is an attributed owner assertion, not automatic acceptance.

- `capabilities`: `required`, `declared` string arrays; `capture` is
  `complete|partial|unknown`; `observed` entries require `capability`,
  `stage:loaded|called`, and `evidence_ref`. These are structured owner
  observations. Optional `definitions:[{capability,path}]` pins the actual
  project-relative definition bytes. A work-associated native Skill/Read call
  and exact-byte successful result can independently contribute load evidence.
  Native tool names, paths, success labels and unrelated project logs cannot.
- `comparisons`: array of `id`, canonical JSON-object `treatment` and `control`,
  `baseline_at` and `event_at` ISO timestamps with explicit timezone. Identical
  canonical objects are contradictory; same/later baseline is invalid; missing
  timestamps/timezones are questions. Prose descriptions are not settings.
- `accounting`: `coverage:complete|partial|unknown`, `calls` with connector,
  account, period, lane, basis (`free|billed|unknown|missing`), nonnegative units
  and evidence_ref. Summaries partition by connector/account/period, preserve
  lane counts and separate free from billed units. Missing basis remains missing,
  rather than zero cost. Partial capture cannot exclude outside calls.
- `learning`: `lessons`, `reviews`, `reuse` arrays. Lessons have unique `id`,
  `claim`, `status:candidate|promoted|retired`, optional `supersedes` and
  `review_ref`. A correction preserves and supersedes the earlier claim; cycles
  are refused. Promoted learning requires an actual review object with matching
  `id`, `target` lesson ID, accepting verdict, reviewer and evidence. Reuse needs
  an existing unsuperseded `learning_id`, fit, result and evidence; citation alone
  is not application. Reviews remain assertions of their existing owner.

Work objects may include `states:{execution:{status},capture:{status},
artifact_acceptance:{status,review_ref}}`. They remain owner assertions. Missing
acceptance is a review gap. Dated remote-verification assertions only come from
matching legacy run/trace metadata and admitted receipts, not arbitrary prose.
`open_questions` become WS02 questions. `evidence:[{path,sha256?,mandatory?}]`
retains original-byte pins; optional projections cannot displace a mandatory
transitive dependency. `dependencies` accepts safe file references and graph IDs.

Read-only reproduction:

```sh
python3 -m unittest session_tests.test_assessment -v
```

The tests create temporary adopted and unadopted projects, native logs, registry
steps and a legacy ledger. They never mutate real business repositories.


For strict owner schemas, use the separate `counterfoil-assessment-input-v1` descriptor
in `.counterfoil/review-inputs/NAME.json`; see the [interface](../../../counterfoil_session/INTERFACE.md). Its fields are
`schema`, exact `project_id`, `work_ref`, `base_source_versions` from a prior
inspection with the same native sources, `checks`, and optional `method_digest`.
This descriptor supplies assessment assertions only. It never becomes a second
work ledger or review authority. Both base sources and descriptor bytes are pinned.


`assessment_input_template(project, work_ref, sources=selected_sources,
checks=check_input)` returns the exact descriptor metadata without creating state.
A caller must explicitly write the returned JSON into `.counterfoil/review-inputs/`;
applying it rechecks all base pins. Omitted checks produce an empty object rather
than inferred pass conditions.

Accounting distinguishes an omitted `calls` collection (a review gap) from explicit
`calls:[]` under complete declared coverage (an attributed zero-call assertion).
Connector/account/period/lane/evidence references require nonblank strings of at
most 500 characters. Invalid identity entries are retained as unpartitioned gaps,
never coerced into account partition keys. Direct and transitive evidence hash
contradictions name the declaring owner and block unqualified acceptance.
