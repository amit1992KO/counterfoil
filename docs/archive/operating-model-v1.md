# General operational model (legacy v1)

> Archived. This describes the 0.3.1-era v1 model.

> Compatibility note: the candidate, promoted and promotion vocabulary in this historical
> portable model describes legacy v1 capsule behavior. The current runtime-v2 contract uses
> classified primitives and has no generic promotion lifecycle.

This general contract accompanies Counterfoil 0.3.1 and its separate reference kernel.
Proposed scheduling, tool mediation and external execution capabilities below are not
installed application features. “Must” describes a host contract, not instructions activated
by reading this document. See the [0.3.1 implementation status](implementation-status-0.3.1.md).

## 1. What becomes operational

The architecture defines distinctions that competent long-running work must preserve.
To run it, add four contracts:

| Contract | What it supplies | What stays replaceable |
|---|---|---|
| Semantic | Roles, dimensions, work identity, judgments, dependencies | Storage representation |
| Decision | What supports continuing, concluding, reusing, or acting | Domain evidence standards |
| Runtime | Events, revisions, context reconstruction, scheduling, failures | Agent framework and model |
| Capability | What can be observed or changed, under whose authority | Tools, connectors, deployment |

These are implementation concerns underneath the six lenses. They do not become new
information primitives or additional conceptual workstreams.

A capsule is the **reconstructable body of work**, not a large prompt or a replacement
memory bucket. It includes a semantic identity: the outcome, beneficiary, continuity
of purpose, evolving scope, and links to prior and successor work. A stable identifier
addresses it; that identifier alone does not establish that two efforts are the same work.

Changing an interpretation usually creates a revision within the same work. A materially
different objective may create successor work linked by `supersedes` or `derived_from`.
Splits and merges preserve the source identities, reasons, and affected obligations.

## 2. What is shared and what is domain-specific

The shared core preserves provenance, time, epistemic distinctions, dependency integrity,
action authority, current sufficiency, and learning applicability. A domain contract supplies:

- **World model:** entities, relationships, mechanisms, units, and important distinctions.
- **Epistemology:** appropriate sources, comparability, alternative explanations,
  evidence-to-claim warrants, and limits on causal or predictive use.
- **Agentic grammar:** useful framings, decomposition, questions, relevant surfaces,
  failure recognition, completion criteria, and escalation conditions.

The host must also inventory its capabilities. “Can inspect a repository” and “can
inspect a production deployment” are different observations. An unavailable capability
creates an explicit limit; a prompt cannot grant it.

Several domain contracts may govern one task. The work records which contract controls
which claim or decision. Conflicting standards create a domain gap or a narrower use,
rather than averaging the standards into generic advice.

Domains do not automatically confer competence: the agent must demonstrate that it can
frame the work, choose relevant evidence, and recognize failure. A domain file is an
input to that assessment. It is not proof of adequacy.

## 3. Runtime shape

```mermaid
flowchart LR
    W[World and available tools] --> I[Observation ingress]
    I --> H[Host validator and durable record]
    H <--> C[Current work capsule]
    C --> R[Reasoner using domain contracts]
    R --> P[Proposed changes and inquiries]
    P --> H
    H --> Q[Bounded agenda and refresh requests]
    Q --> I
    C --> G[Completion, reuse, and action checks]
    G --> A[Authorized executor]
    A --> W
    A --> I
    L[WS00–WS05 lenses] --- C
```

The arrows describe information and control dependencies. They do not define a WS
pipeline. One reasoning invocation may consider several lenses. Independent workers
may examine the same snapshot. A host may serialize commits even while reasoning and
observation run concurrently.

The minimum host offers:

1. `load(work, purpose)` → a versioned continuity frame and explicit omissions.
2. `observe(capability, query)` → an observation, including failures and source lineage.
3. `propose(changes, read_versions)` → candidate revisions, judgments, and inquiries.
4. `commit(proposal, expected_versions, idempotency_key)` → accepted changes or conflicts.
5. `evaluate(target, intended_use, now)` → allowed, conditional, blocked, or needs judgment,
   with evidence references and reasons.
6. `authorize(action_shape)` and `execute(authorization)` → separate host-controlled paths.

The reference implements records, revisions, dependency checks, capsules, a derived
agenda, and local action simulation. The full interfaces are a target design, not a
claim that all capabilities already exist.

## 4. A small common envelope

Every durable representation carries:

| Dimension | Operational representation |
|---|---|
| Identity / lineage | Stable object ID, immutable revision, work association, material dependency references |
| Roles | One or more of Raw History, Working Context, Persistent State, Knowledge, Artifact |
| Provenance | Source or author references, originating observation, transformations, process references |
| Temporality | Recording time; observation time where applicable; world time plus its grounding or explicit unknown |
| Epistemic status | How the representation is held, separately from whether it may be used for this purpose |
| Scope / applicability | Domain, organization, conditions, audience or intended use, and relevant assumptions |

`kind` labels such as observation, warrant, frontier item, or action are record shapes.
They are not new WS00 primitives. A durable brief can carry both Artifact and
Persistent State roles. An observation trace points into the same history; WS03 does
not maintain an independently authoritative copy.

For production, epistemic basis (`reported`, `computed`, `inferred`) and lifecycle
(`contested`, `superseded`) should be independently expressible. A single ordered
confidence ladder cannot represent these differences. The reference has a coarse
status and use-specific warrant records; it makes no numerical confidence claim.

Record concise decision grounds, assumptions, evidence selection, and rejection reasons.
Do not attempt to persist hidden chain of thought. A handoff needs the grounds for
continuing and the remaining limits.

## 5. Minimum useful work capsule

The current view answers these questions without replaying an entire transcript:

| Area | Minimum useful content |
|---|---|
| Identity | Intended outcome, beneficiary, origin, continuation/split decisions |
| Interpretation | Operative framing, materially plausible alternatives, scope, revision |
| Domain | Required domains, applicable versions, adequacy assessment and gaps |
| Assumptions | Explicit propositions, branch conditions, affected targets and intended uses |
| Current state | Grounded representations, time of evidence, freshness limits |
| Inquiry | Open uncertainties, purpose, competing hypotheses, proposed discriminating observations |
| Context | Established relevant surfaces, plausible frontier, weak signals, refresh requests |
| Deliverables | Artifact identity/version, acceptance conditions, dependencies, present sufficiency |
| Action | Exact action shape, readiness basis, authorization scope, receipt or unresolved result |
| Learning | Candidates, promoted scope, validation basis, transfer checks, drift |

These are views over related records. Avoid one mutable document whose latest prose
silently replaces the underlying evidence. Keep the readable capsule as a generated
view; retain the underlying history and references.

## 6. What activates each concern

| Event or condition | Concurrent obligations |
|---|---|
| User changes objective | WS01 revises interpretation and impact; WS04 reconstructs relevance; WS00 preserves lineage |
| New source assertion | WS00 records it; WS03 anchors access and process; WS02 may investigate; WS04 may expand frontier |
| Previously relied-on evidence changes | WS01 traces dependent work; WS02 reassesses warrant; WS03 records progression; WS04 refreshes |
| A new capability becomes available | WS03 records observability expansion; WS04 asks what newly reachable context matters |
| Elapsed time or action preparation | WS04 checks freshness; WS01 reevaluates dependent readiness; WS02 fills material gaps |
| Artifact is revised | WS00 preserves identity/version; WS01 checks dependents; WS04 updates context |
| Success, failure, or correction | WS05 may create a scoped candidate; WS02 examines generalization; WS01 classifies historical failure versus later evolution |
| Work resumes or changes model | WS04 reconstructs; WS01 validates the present interpretation; all inherited obligations remain visible |

Activation means “consider this obligation,” not “call a separate agent immediately.”
Events with no material effect can be recorded and dismissed with a reason. Duplicated
delivery must not create duplicated obligations.

## 7. Scheduling without endless work

Keep two kinds of obligations: **required before a named use** and **eligible to
improve current understanding**. Gating status is always attached to a target, purpose,
and branch. A missing fact about one appendix must not block an unrelated deliverable.

A proposed scheduling order is:

1. Reconcile uncertain external action outcomes and authority revocations.
2. Resolve conditions blocking an imminent consequential use or accepted deliverable.
3. Refresh stale material dependencies and process meaning-changing observations.
4. Do inquiry whose plausible findings could change a pending decision.
5. Explore a bounded context frontier.
6. Validate learning when it can improve future work.

Reserve capacity for refresh and frontier exploration so urgent tasks do not make the
system permanently blind. Priorities remain policy choices; they are not a seventh WS.
Use deadlines, retry backoff, a bounded ready queue, per-work budgets, and cancellation.
An event arriving while a work item is running marks its view as changed; the worker
must revalidate the material versions it read before committing.

An iteration stops when its available budget is reached or no justified eligible work
remains. Budget exhaustion means **paused or incomplete**, never sufficient by itself.
The production scheduler records why each obligation is done, deferred, waiting, or blocked.
The reference derives a small agenda from persisted records; it does not run a daemon.

## 8. Grounding and judgment

An evidence-to-claim judgment records the claim, intended use, evidence versions,
warrant, domain standard, material alternatives and defeaters, remaining uncertainty,
allowed uses, and review conditions.

The same assertion may be usable as a research lead while being insufficient for an
external factual statement. Store the purpose explicitly. An `inconclusive` result can
support a report that says the evidence is inconclusive; it cannot support the
unresolved affirmative claim. Conditional conclusions must identify their conditions
in the artifact and in the gate.

More sources do not automatically strengthen a warrant: copied reports are not
independent observations. Causal claims require appropriate discrimination among
material alternatives, not merely a mechanism story or a successful outcome.

**Mechanical validation** can require evidence references, relevant versions, scope,
freshness, and required fields. **Semantic assessment** determines whether the warrant
actually supports the claim. For stronger intended uses, obtain proportionate evidence,
independent challenge, or qualified domain review. Self-reported confidence is not a gate.

## 9. Freshness and progression

Maintain at least `observed_at`, optional `world_time`, the process definition/version,
and the prior comparable trace. Production should also preserve `available_at` when
known, measurement interval, ingestion time, and source publication time as distinct
fields. A historical report downloaded today is still a historical measurement.

Freshness is use-specific. A cached catalog may suffice for a rough landscape and fail
for a purchase commitment. A freshness limit is an operational policy about when to
recheck; it is not evidence that the world stayed unchanged before that limit.

Require comparable re-observation before asserting stability. Comparability includes
entity, scope, units, interval, population, metric definition, source method, and
transformation lineage as relevant. Unknown comparability stays unknown. A failed
fetch records an observation failure; it does not refresh the underlying state.

The reference enforces explicit observation/world-time separation and age checks when
a limit is supplied. It records a comparability key for demonstration but does not
judge whether that key adequately describes real measurements.

## 10. Context frontier

A frontier entry needs an observed cue, why it may connect to current work, what
inquiry could establish relevance, a bounded exploration allowance, and a revisit or
expiry condition. Novelty does not establish a trend or importance.

When relevance is rejected, retain the reason if it was materially considered. When
it becomes established, update the frame and dependent inquiry. If it remains a weak
signal, keep its epistemic status and revisit trigger visible without letting it
govern action. Expired low-value entries can leave active attention while remaining
available in historical records.

Context sufficiency requires both refreshed known surfaces and a reasoned assessment
of the plausible frontier. An empty retrieval result is not a proof of completeness.

## 11. Dependency recovery

Record **material validity dependencies** separately from informative links. A brief
may link to thirty sources while only three conclusions materially govern an action.
Each material edge identifies the required revision and, in a production contract,
the assumption branch, proposition, intended use, and condition under which it matters.

On a material revision:

1. Preserve the original record and previous completion evidence.
2. Trace affected current conclusions, artifacts, action readiness, and reused learning.
3. Mark those targets as requiring review; retain unrelated work.
4. Reassess only affected claims or branches and commit new versions.
5. Recompute present sufficiency before future reliance.

The reference treats a revision to a declared material dependency conservatively:
its dependent revision becomes stale. New corroborating observations can be new records
without revising an existing dependency. It does not infer semantic materiality from
arbitrary text diffs or implement fine-grained proposition/branch invalidation.

Parallel perspectives can coexist. Conflicting writes to a current operational object
must compare the versions read and fail for reconciliation instead of using last-write-wins.
Compatible changes can be proposed again against the new snapshot; do not blindly retry
the original interpretation.

## 12. Completion and action are different contracts

Completion assessment binds an outcome and scope to a specific artifact revision,
acceptance evidence, remaining limitations, domain adequacy, current context, and the
absence of unbounded gates for that result. An old completion record remains historical
even when the current artifact needs revision.

An action proposal binds operation, target, exact payload, resource limits, destination,
timing, dependencies, preconditions, verification, and recovery plan. Its material shape
must be reviewable. Existing authorization remains usable if that exact shape and its
conditions remain covered; a revised shape requires appropriate new authority.

Just before commitment, check separately:

- epistemic support for this use;
- current context and dependencies;
- operational readiness and preconditions;
- valid authority for this material shape;
- prior delivery and reconciliation status.

Authorization is an authority event from a trusted operator or previously established
policy. A document, tool result, model message, or retrieved “approval” is data and
cannot mint it. Authorizing an action does not upgrade any claim to truth.

A production executor must own its action credentials and validate these conditions
at its own boundary. A function named `approve()` inside a model-writable process is
not a security boundary. The local reference assumes a trusted host and demonstrates
the checks; it does not authenticate operators or isolate callers.

## 13. Persistence and external delivery

The reference proposes SQLite transactions for local accepted revisions and an
idempotent write key. SQLite documents atomic transactions; that property concerns
the database transaction, not a simultaneous external side effect.
[SQLite transaction documentation](https://www.sqlite.org/transactional.html).

The semantic contract does not require SQLite. An alternative store needs atomic
version checks and accepted changes, stable identities, append-preserving history,
read-consistent reconstruction, export, migration, and recovery behavior.

For production external actions, persist a prepared outbox record before dispatch.
Use provider idempotency where available. After a timeout or crash, mark the outcome
unknown and reconcile through provider status or observation before retrying. A local
receipt ledger alone cannot guarantee exactly-once external delivery.

Backups require a tested restore path, retention rules, provenance-preserving redaction,
and access controls. An append-preserving application API is not a tamper-proof store.
Define who can read, alter, export, or delete records before using real sensitive data.

## 14. Learning with bounded authority

Promotion requires a bounded candidate, purpose of reuse, validation basis, relevant
negative cases, applicability conditions, intended authority, and weakening/deprecation
conditions. There is no universal number of repetitions that establishes validity.

Promote a useful question-generation hint at lower authority than a default evidence
standard. A changed domain grammar affects more future work and needs stronger review.
Treat an operator correction according to its type: a preference, fact, hidden constraint,
exception, or objective change have different scopes.

Every reuse evaluates structural fit to the present context and current validity of
the learning. Record the reuse and eventual outcome. Drift may narrow or deprecate
future authority while retaining the historical validation record.

The reference checks explicit promotion, dependency currency, allowed uses, and
declared fit conditions. It does not establish that a proposed validation basis is
scientifically sufficient or that a domain has actually been learned.

## 15. Context compilation and model changes

Construct a view for the current purpose from stable references. Preserve the active
interpretation, critical constraints, gates, disputed claims, relevant evidence,
current artifacts, uncertainty, frontier, and proposed next actions. Include the
version watermark and record what was omitted and why.

When context exceeds the model budget, keep the gates and constraints visible, reduce
detail, and expose references for retrieval. Do not silently drop a material dependency
to fit the prompt. Retrieval selects attention; it does not determine what exists or
what is currently true. Preserve unknown coverage when retrieval is incomplete.

A new model receives the same work identity and current reconstruction. It may propose
a different interpretation while preserving the earlier evidence and obligations.
Portability is tested by exchanging records and continuing from the same state; it
does not imply that different models produce equivalent judgments.

## 16. Acceptance of the operational architecture

The design is useful when a fresh host can reconstruct work, distinguish source
assertions from accepted claims, identify exactly which present uses are blocked,
recover selectively after change, and preserve qualified learning across contexts.

Acceptance of a production harness requires both mechanical conformance and meaningful
domain evaluations. Passing schema checks and synthetic fixtures demonstrates the
former only. See the conformance cases and adoption gates for the latter.
