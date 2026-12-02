# Record exchange contract

This is the separate reference-kernel **legacy v1** contract shipped alongside the portable
kernel, not the installed v2 runtime primitive schema. The default legacy mode and opt-in
[claims-v1 contract](../docs/reference/grounding.md), have distinct record shapes. The latter includes source, claim, assessment, criterion,
check, adjudication and delivery. Work contracts are immutable;
material dependencies cannot cross between legacy and claims-v1 work.

The Python validator is the implementation;
a future adapter in another language should pass the same behavioral cases.

## Proposed record

Each proposed body contains exactly these top-level fields:

| Field | Type | Meaning |
|---|---|---|
| `id` | Nonempty string | Continuing object identity |
| `work_id` | Nonempty string | Work root; creation requires that root to exist |
| `kind` | Recognized string | Record shape, not a new information primitive |
| `roles` | Nonempty distinct string list | Semantic WS00 roles |
| `status` | Recognized string | How this representation is held |
| `provenance` | Nonempty distinct string list | Source/author/process references; authenticity assessed outside schema |
| `scope` | Nonempty distinct string list | Human-readable applicability boundaries |
| `dependencies` | List of `{id, revision}` | Material validity dependencies on exact versions |
| `payload` | JSON object | Kind-specific content |

Allowed roles are `raw_history`, `working_context`, `persistent_state`, `knowledge`,
and `artifact`. Multiple roles are supported. **Legacy v1 only:** the reference restricts
the Knowledge role to learning records whose promotion metadata is present; runtime-v2 uses
classified primitives and has no generic promotion lifecycle.

The host adds `revision` and `recorded_at`. A proposal does not control those fields.
The host supplies `expected` (zero for creation), a persistent logical `key`, and
optional `read_versions`. Reusing a key with different input fails. Referencing a
non-current dependency or read version fails. Historical references remain retrievable.

Use a new observation ID for another trace. Use a new revision when the represented
object materially changes. Store informative historical links in the payload when they
do not govern validity; material edges drive recovery and cannot form an identity cycle.

## Record shapes

| Kind | Required or operational payload | Meaning of the validation |
|---|---|---|
| `work` | `title`, `outcome`, `operative_interpretation`; optional `alternatives`, `domain_adequacy`, `domain_basis` | Has an explicit purpose; quality/identity continuity need judgment |
| `observation` | `observed_at`, `world_time` including null, `process`; `world_time_basis` when world time is present | Preserves observation versus world-time claims, without authenticating their basis |
| `warrant` | `purpose`, `rationale`, dependencies; `permitted_uses`, `conditions`; causal claims require `causal_trace` | Records why evidence supports an intended use; fields alone do not establish soundness |
| `uncertainty` | `purpose`, optional `blocks_uses`, hypotheses and next inquiry | Blocking applies when a target materially depends on this record |
| `artifact` | Text or content reference, acceptance information, historical completion as needed | The reference does not verify external file contents automatically |
| `action` | `shape.operation`, `shape.target`, `shape.parameters`, material dependencies | Fully named simulated operation; real resource/precondition policies remain a host concern |
| `frontier` | Cue, next inquiry, exploration limit and reconsideration conditions as needed | Provisional context remains visible in the derived agenda |
| `learning` | **Legacy v1 only:** explicit `promoted`; when promoted, evidence, conditions, `validation_basis`, `authority`, `defeaters` | Historical candidate and reusable authority remain separate; v2 uses classified primitives |
| `domain` | Domain contract content or versioned reference | Domain semantics are not automatically validated by the reference |
| `authorization` | Generated only through trusted host `authorize()` | Exact action revision/shape/context, actor label, expiry; local caller authentication assumed |

`grounded`, `bounded`, and `inconclusive` warrants may permit only the uses they name.
`ungrounded` and `contested` warrants do not pass a use gate. A bounded warrant must
have explicit conditions. A report of inconclusiveness must describe the limit rather
than assert the unresolved claim; the kernel cannot inspect prose for that distinction.

In legacy v1, promoted learning can be `grounded` or `bounded`; `contested`, `deprecated`,
and `superseded` preserve a history of promotion while blocking present use. A legacy
candidate has no Knowledge role and cannot gain authority from a `promoted` flag combined
with an explicitly ungrounded status. These fields are not runtime-v2 state.

## Use evaluation

The executable use categories are `explore`, `report`, `publish`, `execute`, and `reuse`.
The detailed actual purpose remains in the record. A production contract should use
typed purpose profiles where these coarse categories cannot capture the consequence.

`gate(target, use, now, context)` traverses material dependencies, requires relevant
versions, rejects withdrawn/contested status, checks declared observation-age limits,
blocks unresolved dependent gates, requires a warrant for non-exploratory use, and
compares all declared applicability conditions. Context keys use exact JSON equality.

There is no automatic semantic inference, fuzzy fit score, or authority granted by
`allowed: true`. `execute` means mechanical readiness at this check; the simulation
also requires a current exact grant and rechecks immediately before its local receipt.

## Resume and inspection

`resume` reconstructs local records, the exact historical dependencies they used,
current corrections to referenced records, a bounded-form agenda, concern memberships,
historical simulation receipts, and explicit capability/coverage limits. The reference
includes all these records; capsule token budgeting remains a host responsibility.
The separate session application's `counterfoil-context-budget-v1` report measures its exact rendered
launch prompt bytes, with a labeled `ceil(bytes / 4)` heuristic. It excludes provider-owned
instructions, tools, skills, history, later reads and output reserve. It neither bounds this
kernel capsule nor proves model fit or attention. Capability availability, selected/required/
declared assertions, observed loads/calls and applied/validated outcomes remain separate.

Local `counterfoil-project-setup-plan-v1` previews and their provider receipts are operational data,
not kernel authorization or project owner migrations. A separate operator action must confirm
the plan digest before deterministic managed-block application. Proposal validity, supplied
instructions and a completed local write do not establish semantic acceptance or external delivery.

`history` exposes accepted record revisions. `receipts` exposes historical local
simulation outcomes even if an authorization has expired. `impact` identifies the
potential transitive material impact surface. These views must not be used to infer
unobserved external change or actual external execution.

## Adapter turn

Implement `Reasoner.propose(capsule)` and return immutable `Proposal` objects with a
canonical JSON body, expected revision, idempotency key, and read references.
`step(store, work_id, reasoner)` accepts a bounded number of proposals through the same
validator. Only the named work may be mutated. A partial prefix may commit before a
later proposal conflicts; persist/reuse logical keys and inspect accepted state on retry.

The model is responsible for declaring its material reads and dependencies. A production
host should supplement this with tracked reads and explicit decision targets so omitted
dependencies cannot silently bypass a policy that must be mechanically enforced.
