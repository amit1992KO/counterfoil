# Final Conceptual Architecture — Workstreams 00–05

# Final Architecture — Workstreams 00–05

## Architecture

```text
WS00 — FOUNDATIONAL INFORMATION MODEL
What kinds of information can the model represent, and what dimensions must remain attached to it?

WS01 — TASK UNDERSTANDING, GROUNDING, DOMAIN, APPROVAL, RECOVERY
What does the work mean, under what assumptions is it valid,
and when is it sound to complete or act?

WS02 — EPISTEMIC WORKSPACE
What remains insufficiently grounded,
what alternatives remain live,
and what inquiry can justify the required understanding?

WS03 — TEMPORAL OBSERVABILITY
What became observable over time,
when did it apply in the world if known,
when did the model observe it,
and through what process?

WS04 — CONTINUITY AND CONTEXT EVOLUTION
Given the work now,
what should be refreshed, re-observed, or newly gathered
so the work remains connected to the current world?

WS05 — LEARNING AND GENERALIZATION
What experience has earned reusable authority,
under what transfer conditions,
and when has that authority drifted?
```

## Global Principle

The Workstreams are not sequential stages.

They are concurrent semantic lenses over the same evolving model and model-reachable reality.

## WS00 Primitives

```text
Raw History
Working Context
Persistent State
Knowledge
Artifacts
```

## WS00 Cross-Cutting Dimensions

```text
Provenance
Temporality
Epistemic Status
Scope / Applicability
Identity / Lineage
```

## Cross-Workstream Invariants

- Representation is not reality.
- Observation is not explanation.
- Observation of an assertion is not grounding of the assertion.
- Current state is not the same as current attention.
- Grounding does not require false certainty.
- Interpretation may remain conditional and plural.
- Temporal sequence does not establish causality.
- First observation is not first existence.
- No re-observation is not confirmed stability.
- Context refresh includes plausible relevance before significance is known.
- Reusable learning remains scoped, transferable only under fit, and open to drift.
- Historical validity and current sufficiency are distinct.
- Consequential authorization does not manufacture truth.


---

# Workstream 00 — Foundational Information Model

## Status

**Final conceptual architecture**

## Purpose

Workstream 00 defines the minimal information model that all later Workstreams operate over.

It answers:

> **What kinds of information can exist in the model, and what distinctions must remain intact so that later reasoning, temporal tracking, continuity, and learning do not collapse different kinds of information into one undifferentiated notion of memory?**

Workstream 00 is descriptive and implementation-agnostic.

It does not define databases, schemas, vector stores, graphs, indexing, retrieval algorithms, storage engines, context-window mechanics, or agent frameworks.

---

# 1. Foundational Principle: Representation Is Not Reality

The model does not have direct, complete access to reality.

It has access to observations, reports, measurements, sources, actions, processes, and representations of reality.

Therefore:

> **Workstream 00 defines the kinds of information the model can represent about work and reality. It does not equate represented reality with reality itself.**

This distinction is foundational to all later Workstreams.

The model must be able to preserve:

```text
WHAT WAS OBSERVED
WHAT WAS REPORTED
WHAT WAS COMPUTED
WHAT WAS INFERRED
WHAT IS CURRENTLY REPRESENTED AS IN EFFECT
WHAT UNDERSTANDING HAS BEEN GENERALIZED
WHAT DURABLE WORK OBJECTS EXIST
```

without silently converting one into another.

---

# 2. The Five Information Primitives

The foundational vocabulary is:

1. **Raw History**
2. **Working Context**
3. **Persistent State**
4. **Knowledge**
5. **Artifacts**

These primitives describe different semantic roles.

They are not physical storage buckets.

The same underlying object may participate in more than one primitive when it plays more than one semantic role.

> **Primitive membership is role-based, not necessarily mutually exclusive.**

---

# 3. Raw History

## Definition

> **Raw History is the preserved historical trace of what was observed, encountered, reported, retrieved, measured, computed, transformed, or executed, together with enough provenance to distinguish the observation from claims about what is true in the world.**

Raw History is the closest layer to the factual and process trace.

It may include:

- messages,
- source assertions,
- tool activity,
- retrieved content,
- measurements,
- metric pulls,
- deterministic calculations,
- process steps,
- system events,
- executed actions,
- observations of change,
- observations of stability,
- observations of absence,
- source data.

### Observing an Assertion Is Not Grounding the Assertion

If a source says:

> Competitor X launched in March.

Raw History may preserve:

```text
Source S asserted:
"Competitor X launched in March."

Observation Time:
September 5.
```

That does not by itself establish that Competitor X actually launched in March.

> **Observation of a claim and grounding of the claim must remain distinct.**

### Deterministic Computation

A deterministic result may remain in Raw History when it follows transparently from defined inputs.

Example:

```text
MER = Revenue / Media Spend
```

Likewise:

```text
Revenue increased 12% week over week.
```

may remain Raw History if it is a deterministic representation of measured inputs.

### What Raw History Does Not Do

Raw History does not silently convert:

- association into causality,
- source assertion into truth,
- interpretation into observation,
- prediction into fact,
- current representation into eternal state.

---

# 4. Working Context

## Definition

> **Working Context is the work-relative and perspective-relative reasoning frame through which a particular body of work is understood, bounded, investigated, and evolved.**

Working Context captures:

- task formation,
- Operative Interpretation,
- materially relevant alternatives,
- lens,
- Domain application,
- decomposition,
- evidence selection,
- why information was treated as relevant,
- Assumption Context,
- meaningful reasoning evolution,
- reasoned rejection of previously considered information.

Working Context answers:

> **Why is this work looking at reality in this particular way?**

### Work-Relative, Not Session-Bound

Working Context may be instantiated within a session, but its semantic lifetime is not defined by the session.

It may:

- survive interruption,
- be reconstructed,
- be handed off,
- branch into parallel perspectives,
- evolve across models or agents.

> **A session can carry a Working Context; it does not define the identity or lifetime of that Working Context.**

### Evidence Selection

A fact may exist in Raw History while its relevance belongs to Working Context.

```text
RAW HISTORY
Conversion rate = 3.2%.

WORKING CONTEXT
Conversion rate was examined to test whether
pre-checkout friction was limiting conversion.
```

### Reasoned Rejection

If information was materially considered and then excluded, the reason for exclusion belongs to Working Context.

This differs from information that was never considered.

---

# 5. Persistent State

## Definition

> **Persistent State is the current session-independent representation of operational reality that the model has sufficient grounding to treat as presently in effect or presently capable of operational influence.**

Persistent State may include:

- live campaigns,
- active contracts,
- current workflows,
- current constraints,
- ongoing experiments,
- current offers,
- active agents or sessions,
- current commitments,
- current catalog structure,
- active approvals,
- real-world actions still exerting consequence.

Persistent State is not:

- everything that exists,
- everything the system once observed,
- whatever the current session happens to retrieve,
- an omniscient copy of reality.

### Current Representation Is Defeasible

Persistent State is current because the model has sufficient reason to treat it as current.

Later re-observation may show that it changed.

Therefore:

> **Persistent State is a grounded current representation, not a claim of perfect access to the present world.**

Freshness and observability limits matter.

Workstream 03 preserves when and how state became observable.

Workstream 04 determines when current work should refresh or re-observe it.

### Operational Influence

An object may remain in Persistent State after literal execution ends if it still materially influences current operations.

The question is:

> **Does this represented condition still exert current operational influence?**

---

# 6. Knowledge

## Definition

> **Knowledge is reusable understanding that remains meaningful beyond the immediate context that produced it and retains the provenance, scope, applicability conditions, and revision history required to use it soundly.**

Knowledge is not:

- a raw observation,
- a source assertion,
- a temporary assumption,
- a current operational condition,
- a session-specific interpretation,
- an Artifact merely because the Artifact contains conclusions.

Knowledge may originate from one or many bodies of work.

Its reusable authority is governed by Workstream 05.

### Knowledge Is Scoped

Knowledge may be valid:

- for one organization,
- within one Domain,
- under specific conditions,
- for a particular class of work,
- during a particular environment.

> **Reusable does not mean universal.**

### Knowledge Is Defeasible

Knowledge may later:

- strengthen,
- weaken,
- narrow,
- broaden,
- become conditional,
- split,
- merge,
- be superseded,
- be deprecated.

Historical validity remains traceable even when current authority changes.

---

# 7. Artifacts

## Definition

> **Artifacts are durable external work objects that are produced, transformed, used, or carried forward through work and may represent, constrain, coordinate, or operationalize that work.**

Examples include:

- documents,
- research reports,
- spreadsheets,
- code,
- designs,
- briefs,
- plans,
- datasets,
- presentations,
- prompts,
- creative assets,
- schemas,
- models,
- generated files.

Artifacts are first-class because they may:

- become inputs to later work,
- govern live operations,
- carry conclusions,
- coordinate multiple actors,
- be revised over time,
- be superseded,
- persist beyond the session that produced them.

### Artifact Identity and Version

A durable work object may persist conceptually while its concrete versions change.

```text
Landing Page Brief
├── v1
├── v2
└── v3
```

The system must preserve both:

- continuing Artifact identity,
- version-specific history and lineage.

### Artifact vs Knowledge

An Artifact may contain Knowledge.

The Artifact is still the durable work object.

The Knowledge is the reusable understanding extracted or represented through it.

### Artifact vs Raw History

```text
A document was created at 14:03.
```

belongs to Raw History.

The document itself is an Artifact.

### Artifact vs Persistent State

A live execution brief may simultaneously be:

- an Artifact,
- part of Persistent State because it currently governs operations.

The semantic roles overlap without collapsing the primitives.

---

# 8. Cross-Cutting Information Dimensions

The five primitives answer:

> **What semantic role is this information playing?**

Several other properties apply across the primitives and therefore must not be promoted into new foundational primitives.

The cross-cutting dimensions are:

1. **Provenance**
2. **Temporality**
3. **Epistemic Status**
4. **Scope / Applicability**
5. **Identity / Lineage**

---

# 9. Provenance

> **Provenance is the trace of how a representation came to exist, including its originating sources, observations, transformations, derivations, processes, and relevant actors.**

Provenance may apply to:

- Raw History,
- Working Context,
- Persistent State,
- Knowledge,
- Artifacts.

The model should be able to distinguish:

```text
DIRECTLY OBSERVED
REPORTED BY SOURCE
DETERMINISTICALLY COMPUTED
DERIVED FROM PRIOR INFORMATION
INFERRED
GENERALIZED
REVISED
```

without confusing these with one another.

> **Transformation must not destroy origin.**

---

# 10. Temporality

Information may have more than one relevant temporal relationship.

At minimum, the architecture must permit:

### World Time

When a represented condition or event applies in the world, if that can be grounded.

### Observation Time

When that condition, event, assertion, or relationship became observable to the model.

These may differ substantially.

> **Observation Time must never be silently substituted for World Time.**

Workstream 03 owns the temporal-observability semantics.

Workstream 00 ensures the information model can carry them.

---

# 11. Epistemic Status

> **Epistemic Status describes how a representation is currently held relative to evidence and grounding.**

Useful distinctions may include:

- observed,
- reported,
- computed,
- derived,
- inferred,
- assumed,
- grounded,
- contested,
- superseded,
- unknown.

These are not separate storage primitives.

They qualify the information already represented.

Epistemic Status may change while the historical trace remains intact.

---

# 12. Scope / Applicability

> **Scope / Applicability describes the conditions under which a representation is intended to remain meaningful, valid, or reusable.**

Scope may relate to:

- Domain,
- organization,
- task class,
- market,
- channel,
- time,
- operating condition,
- evidence condition,
- Assumption Context.

This dimension is especially important for Knowledge.

---

# 13. Identity / Lineage

> **Identity / Lineage preserves continuity and derivation across evolving representations and work objects.**

It allows the model to answer:

- What did this evolve from?
- Is this a revision or a distinct object?
- Which prior Artifact does this supersede?
- Which observations support this Knowledge?
- Which work produced this Artifact?
- Which later work depended on it?

Lineage must preserve both continuity and difference.

---

# 14. Cross-Primitive Relationships

The architecture must preserve the fact that different primitives can describe different aspects of the same underlying thing.

Example:

```text
CAMPAIGN BRIEF V4

ARTIFACT
A durable work object.

RAW HISTORY
Its creation and revisions occurred.

PERSISTENT STATE
It currently governs a live campaign.

WORKING CONTEXT
A session uses part of it under a particular lens.

KNOWLEDGE
Some validated understanding inside it may later become reusable.
```

This is not duplication.

It is semantic multi-role representation.

---

# 15. Core Separation

The foundational distinction remains:

```text
RAW HISTORY
What was observed, reported, measured, retrieved,
computed, transformed, or executed?

WORKING CONTEXT
How is this particular work being understood and investigated?

PERSISTENT STATE
What current operational reality is sufficiently grounded
to be treated as presently in effect?

KNOWLEDGE
What understanding has earned reusable meaning beyond
its origin context?

ARTIFACTS
What durable work objects exist and how do they evolve?
```

Across all five:

```text
PROVENANCE
TEMPORALITY
EPISTEMIC STATUS
SCOPE / APPLICABILITY
IDENTITY / LINEAGE
```

---

# 16. Adversarial Boundaries

## False Source Assertion

A source reports an incorrect fact.

Correct behavior:

- Raw History preserves that the assertion was observed.
- Epistemic Status distinguishes reported from grounded.
- Persistent State is not updated unless sufficient grounding supports it.
- Later correction does not erase the original observation.

## Stale Current State

A campaign was last observed live yesterday.

Correct behavior:

- Persistent State may remain the current grounded representation if no contrary evidence exists and its freshness is sufficient for the present use.
- Workstream 04 may require re-observation before consequential use.
- No re-observation is not proof of continued existence.

## Artifact Governs Operations

A document is currently the execution brief for a live campaign.

Correct behavior:

- it remains an Artifact,
- its current governing role participates in Persistent State,
- its creation and revisions remain Raw History.

## Knowledge Drifts

A reusable relationship was valid for months and later stops holding.

Correct behavior:

- historical Knowledge remains traceable,
- its current authority may narrow or be deprecated,
- the old evidence is not rewritten.

## Cross-Session Reasoning

Work begins in one session and continues in another.

Correct behavior:

- Working Context can survive or be reconstructed,
- session identity is not the identity of the work,
- parallel perspectives can remain distinct.

---

# 17. Invariants

> **Representation is not reality.**

> **Observation of an assertion is not grounding of the assertion.**

> **Raw History preserves historical trace without silently manufacturing truth.**

> **Working Context is work-relative and perspective-relative, not inherently session-bound.**

> **Persistent State is a grounded current representation, not omniscient current reality.**

> **Knowledge is reusable but scoped and defeasible.**

> **Artifacts are durable work objects, not merely files or outputs.**

> **The five primitives describe semantic roles, not exclusive physical buckets.**

> **Provenance, temporality, epistemic status, scope, and lineage are cross-cutting dimensions, not new information primitives.**

> **Transformation must preserve lineage.**

> **Interpretation must not rewrite historical observation.**

> **Current reality must not be confused with current attention.**

> **Historical validity and current authority may diverge.**


---

# Workstream 01 — Task Understanding, Intent, Domain Grounding, Ambiguity, Approval, and Recovery

## Status

**Final conceptual architecture**

## Purpose

Workstream 01 defines how the harness understands a body of work, grounds what it means, applies Domain structure, preserves meaningful ambiguity, determines completion, governs consequential action, and restores integrity when understanding changes.

Its objective is:

> **Accurate task completion under a Domain-aware, grounded, evolving understanding of the work.**

Workstream 01 operates over the information model defined by Workstream 00.

---

# 1. Grounded Progress

The system should pursue grounded progress rather than maximal certainty.

Ambiguity may remain.

Conditional work may remain valid.

Future measurement may remain necessary.

The governing distinction is:

```text
NON-GATING AMBIGUITY
may remain.

GATING CONDITIONS
may not be silently crossed.
```

The system should continue autonomously wherever it can remain sound.

Operator clarification is required only when the missing grounding genuinely resides with the operator or cannot be obtained autonomously.

---

# 2. Interpretation

> **An Interpretation is a grounded working model of what the task or problem is, expressed through the outcome being pursued, the problem framing, its boundaries, the Domain and lens through which it should be examined, the evidence required, and the conditions under which the work would be considered valid or complete.**

Interpretation is not:

- intent,
- lens,
- hypothesis,
- fact.

```text
INTENT
What outcome is being sought?

LENS
From what perspective is the problem examined?

HYPOTHESIS
What may explain or be true about the world?

INTERPRETATION
What kind of work are we actually doing under current grounding?
```

---

# 3. Interpretation Space

> **The Interpretation Space is the set of materially distinct, sufficiently grounded task models that remain plausible enough to affect how the work could proceed.**

An alternative belongs in Interpretation Space when it would materially change:

- outcome,
- scope,
- Domain requirements,
- lens,
- evidence requirements,
- method,
- completion criteria,
- consequential action.

The system should preserve meaningful alternatives without retaining speculative possibilities that do not materially affect the work.

---

# 4. Operative Interpretation

> **The Operative Interpretation is the task model currently governing the work.**

It provides enough coherence for progress.

It is not automatically absolute truth.

Materially plausible alternatives may remain alive alongside it.

---

# 5. Interpretation and Evidence Are Reciprocal

Interpretation influences:

- what appears relevant,
- what evidence is sought,
- what questions are asked,
- how the work is decomposed.

New observations may in turn:

- reinforce,
- elaborate,
- narrow,
- challenge,
- branch,
- reframe

the Interpretation.

> **Interpretation shapes relevance, and newly grounded observations may reshape Interpretation.**

This reciprocity belongs in Working Context and remains traceable.

---

# 6. Assumption Context

> **An Assumption Context is the explicit set of unresolved, conditionally accepted, or branch-defining propositions under which a particular Interpretation, conclusion, Artifact, recommendation, or action remains valid.**

Assumption Context preserves conditional validity.

Example:

```text
CONCLUSION A
valid if X and Y hold.

CONCLUSION B
valid if X holds and Y does not.
```

A single body of work may contain multiple live Assumption Contexts.

Assumption Context is not a new Workstream 00 primitive.

It is part of the semantic structure of Working Context.

---

# 7. Gating Assumption

> **A Gating Assumption is an unresolved proposition whose resolution is necessary for the current stage of work to proceed or conclude soundly. If it were wrong, the resulting work would be materially invalid, misdirected, or incapable of satisfying its intended outcome.**

A Gating Assumption is:

- task-relative,
- stage-relative,
- not defined merely by importance,
- not automatically a human question,
- potentially resolvable autonomously.

Conditional work may continue under an explicit Assumption Context while a Gating Assumption remains open.

Dependent work may not be treated as unconditionally grounded until the gating condition is resolved or explicitly bounded.

### Operator Grounding Rule

> **When a Gating Assumption cannot be grounded autonomously and must be resolved for the work to remain sound, operator clarification is required.**

---

# 8. Ambiguity

## Remaining Ambiguity

> **Remaining Ambiguity exists when more than one materially distinct Interpretation, explanation, or outcome-relevant possibility remains viable after the work performed so far.**

## Permissible Ambiguity

> **Permissible Ambiguity is Remaining Ambiguity that may stay unresolved because resolving it would not materially change the validity, usefulness, or completion integrity of the current task outcome.**

## Gating Ambiguity

> **Gating Ambiguity is Remaining Ambiguity whose unresolved alternatives would materially change what the task means, how it must be performed, what output is valid, or what Consequential Action should be taken.**

> **Inconclusive can be a valid result. False resolution cannot.**

---

# 9. Defeasible Grounding

Some conclusions are sufficiently justified now while remaining legitimately revisable if materially better information appears.

> **Grounded does not mean immune to future revision. It means sufficiently justified for the current purpose under the current grounded context.**

This supports a necessary distinction:

```text
HISTORICALLY JUSTIFIED
Sound under the evidence and context available then.

CURRENTLY SUFFICIENT
Still adequate for present use now.
```

---

# 10. Interpretation Evolution

> **Interpretation Evolution is a traceable material change in the task model caused by new evidence, context, Domain understanding, Persistent State change, operator direction, or changed assumptions.**

A change is material when it alters how the work should be:

- framed,
- bounded,
- investigated,
- completed,
- acted upon.

Interpretation Evolution may involve:

### Expansion
New understanding is added without withdrawing material prior understanding.

### Contraction
Part of the prior Interpretation can no longer be maintained or relied upon.

### Revision
New understanding conflicts with or materially restructures prior understanding.

These describe the shape of semantic change without requiring rigid classification.

> **Convergence is optional. Traceability is mandatory.**

---

# 11. Domain

> **A Domain is a structured model of a field of work that contains both specialized knowledge and the agentic grammar required to use that knowledge.**

A Domain contains:

```text
WORLD MODEL
- entities
- concepts
- relationships
- mechanisms

EPISTEMOLOGY
- evidence standards
- valid comparisons
- measurement logic
- causal requirements
- uncertainty boundaries

AGENTIC GRAMMAR
- lenses
- framing patterns
- decomposition patterns
- relevance rules
- question generation
- interpretation patterns
- evidence selection
- failure recognition
- completion logic
- action implications
```

> **Domain provides the grammar. Working Context instantiates that grammar for the specific work.**

Domain expertise should improve Interpretation Space rather than force one Interpretation.

---

# 12. Domain Requirement and Gaps

## Domain Requirement

> **A Domain Requirement exists when a Domain's World Model, Epistemology, or Agentic Grammar materially affects how the current task should be framed, investigated, interpreted, completed, or acted upon.**

## Domain Identification Gap

> **A Domain Identification Gap exists when the harness has not yet recognized a Domain whose structure materially governs the work.**

## Domain-Knowledge Gap

> **A Domain-Knowledge Gap is a material deficiency in the World Model, Epistemology, or Agentic Grammar of a required Domain such that the system cannot generate or constrain the work with sufficient Domain integrity.**

```text
MISSING FACT
A specific item of information is absent.

EVIDENCE GAP
Available information is insufficient to support or challenge a proposition.

DOMAIN-KNOWLEDGE GAP
The system lacks enough structure to know what matters or how competent work should proceed.
```

---

# 13. Domain Adequacy

> **Domain Adequacy exists when the harness possesses enough of a required Domain's World Model, Epistemology, and Agentic Grammar to generate and constrain the current work soundly while recognizing the material limits of that understanding.**

Domain Adequacy manifests in the ability to:

- see relevant structure,
- frame the problem,
- generate meaningful questions,
- select appropriate evidence,
- interpret evidence under the correct standards,
- recognize failure modes,
- judge completion appropriately.

## Domain Sufficiency Boundary

> **The Domain Sufficiency Boundary is reached when further Domain acquisition is unlikely to materially change how the current task should be framed, investigated, interpreted, or judged for completion.**

---

# 14. Task Completion

> **A task is complete when the intended outcome for its current grounded scope has been produced to the depth required for that task, all Gating Assumptions required for that outcome have been resolved or explicitly bounded, and any remaining ambiguity does not materially invalidate the result.**

> **Completion means sufficient integrity for the current task boundary, not exhaustion of all possible work.**

Completion may coexist with:

- non-gating unknowns,
- open questions,
- future measurement,
- conditional branches,
- opportunities for refinement.

---

# 15. Consequential Action

> **A Consequential Action is an action that materially changes operational reality by committing real resources, altering a live surface, affecting another actor, creating an external representation or commitment, or producing an effect whose consequences matter beyond the reasoning process itself.**

Read-only observation is not automatically consequential.

---

# 16. Material Action Shape

> **Material Action Shape is the set of characteristics that determines what operational commitment is actually being made and therefore what the operator is authorizing.**

Authorization applies to the materially understood action, not an unlimited category.

---

# 17. Execution Readiness

> **Execution Readiness is reached when a Consequential Action is materially specified, sufficiently grounded, contextually coherent, and operationally prepared such that no additional substantive knowledge work is required before authorization and execution.**

Execution Readiness is not authorization.

---

# 18. Approval Boundary and Operator Authorization

> **The Approval Boundary lies between an Execution-Ready proposed action and commitment into operational reality.**

> **Operator Authorization is the explicit granting of authority to execute a Consequential Action with materially understood action shape.**

Authorization permits commitment.

It does not create truth, grounding, or Domain Adequacy.

---

# 19. Material Understanding Change

> **Material Understanding Change is a sufficiently grounded change in evidence, Persistent State, Interpretation, Domain understanding, operator direction, assumptions, or Assumption Context that could materially alter validity, sufficiency, or Execution Readiness.**

Not every new observation is material.

Materiality depends on the work it touches.

---

# 20. Impact Surface

> **The Impact Surface is the subset of active or completed work whose validity, sufficiency, Interpretation, Assumption Context, or Execution Readiness materially depends on changed understanding.**

Recovery should target the Impact Surface rather than restart the entire body of work.

---

# 21. Dependency Propagation

> **Dependency Propagation is the tracing of Material Understanding Change through Interpretations, Tasks, Artifacts, assumptions, recommendations, and actions that materially depended on it.**

Assumption Context makes conditional dependencies visible.

---

# 22. Current Sufficiency

> **Current Sufficiency is whether prior work remains adequate for the present state, regardless of whether it was legitimately complete when originally performed.**

Historical Completion and Current Sufficiency are distinct.

---

# 23. Recovery

> **Recovery is the selective restoration of current work integrity after Material Understanding Change by preserving unaffected work, revising affected work, reopening insufficient work, revoking stale Execution Readiness, and resolving or rebounding new gating conditions.**

Recovery may involve:

- expansion,
- contraction,
- revision,
- changed Assumption Context,
- reopening epistemic work,
- narrowing an Artifact's valid scope.

Raw History remains intact.

---

# 24. Work Failure

> **Work Failure occurs when work is unsound relative to evidence, Persistent State, Domain structure, grounding, constraints, or authorization that should reasonably have governed it when it was performed.**

```text
FAILURE
The work violated grounding that should have governed it then.

EVOLUTION
Later grounding changed what is justified now.
```

Later evolution does not retroactively convert sound historical work into failure.

---

# 25. Invariants

> **Interpretation is a grounded working model, not truth.**

> **Interpretation shapes relevance while new observations may reshape Interpretation.**

> **Interpretation Space preserves materially distinct alternatives.**

> **Conditional validity must remain attached to its Assumption Context.**

> **Grounding may be defeasible without becoming arbitrary.**

> **Interpretation Evolution may add, withdraw, or revise understanding.**

> **Domain expertise improves interpretation rather than forcing convergence.**

> **Ambiguity may remain when it does not compromise task integrity.**

> **Gating conditions may not be silently crossed.**

> **Operator clarification is for operator-held grounding, not researchable uncertainty.**

> **Completion is sufficient integrity for the current boundary, not exhaustive work.**

> **Grounding and authorization are separate.**

> **Historical Completion and Current Sufficiency are distinct.**

> **Recovery is selective and preserves unaffected work.**

> **Later evolution does not retroactively turn sound historical work into failure.**


---

# Workstream 02 — Epistemic Workspace

## Status

**Final conceptual architecture**

## Purpose

Workstream 02 is the epistemic workspace in which bounded uncertainty is transformed into the strongest justified understanding required for its intended use.

Its objective is:

> **Sufficiently grounded understanding for a defined purpose, with uncertainty, alternative explanations, evidentiary warrants, counterevidence, and causal limits preserved honestly.**

The canonical material of Workstream 02 is uncertainty.

---

# 1. Epistemic Work Item

> **An Epistemic Work Item is a bounded uncertainty whose current grounding is insufficient for the purpose for which the model may need to understand, rely on, classify, explain, compare, or act around it.**

Its defining relationship is:

```text
CURRENT GROUNDING
<
GROUNDING REQUIRED FOR INTENDED USE
```

An Epistemic Work Item may concern:

- a fact,
- relationship,
- explanation,
- classification,
- comparison,
- future expectation,
- unfamiliar entity,
- implication,
- Domain mechanism,
- causal claim.

A known object may become epistemically active again when a new relationship, implication, or intended use becomes ungrounded.

---

# 2. Observed, Reported, and Explained

Workstream 00 may preserve that a claim, source statement, measurement, or observation was encountered.

Workstream 02 determines what understanding is justified from it.

```text
OBSERVED / REPORTED
Revenue increased 18%.

UNGROUNDED EXPLANATION
Campaign A caused the increase.
```

> **Observed or reported information may enter the model immediately. Explanation and claim-strength must earn their way into grounded understanding.**

Unfamiliarity is not evidence of irrelevance.

Absence of a known relationship is not evidence that no relationship exists.

---

# 3. Purpose of Certainty

> **Purpose of Certainty is the intended use for which an Epistemic Work Item must become sufficiently grounded, including who or what will rely on the resulting understanding and what the consequences of being wrong would be.**

Purpose of Certainty determines epistemic burden.

The same uncertainty may require different depth for:

- exploratory understanding,
- internal reporting,
- choosing an experiment,
- scaling an intervention,
- external claims,
- safety guidance,
- regulatory reasoning.

> **Inquiry is designed only after the intended use and consequence of the resulting understanding are known.**

Certainty means justified grounding, not numerical confidence.

---

# 4. Consequence and Blast Radius

The burden of epistemic work should reflect the consequences of error.

Relevant surfaces may include:

- operational impact,
- financial impact,
- safety,
- compliance,
- reputation,
- downstream model contamination,
- invalidated Artifacts,
- affected work,
- Persistent State.

Consequence determines how strongly an understanding must be grounded.

It does not authorize action.

---

# 5. Current Epistemic State

Before choosing an inquiry method, the system reconstructs the current epistemic state.

Useful distinctions include:

- observed,
- reported,
- computed,
- derived,
- inferred,
- assumed,
- grounded,
- contested,
- contradicted,
- unknown.

The current epistemic state may draw from:

- Raw History,
- Persistent State,
- Working Context,
- Knowledge,
- Artifacts,
- Domain structure,
- Assumption Context,
- prior epistemic work.

---

# 6. Uncertainty Decomposition

> **Uncertainty Decomposition is the division of an Epistemic Work Item into bounded sub-uncertainties that must be understood, distinguished, traced, or resolved to satisfy the Purpose of Certainty.**

Decomposition should be shaped by:

- Domain World Model,
- Domain Epistemology,
- Domain Agentic Grammar,
- Operative Interpretation,
- Assumption Context,
- intended use,
- consequence profile.

It should not be a generic checklist.

---

# 7. Hypothesis Set

When uncertainty concerns an explanation, mechanism, cause, or interpretation of observed reality:

> **A Hypothesis Set is the set of materially distinct explanations that remain sufficiently plausible that distinguishing among them could change the justified understanding required for the Purpose of Certainty.**

A Hypothesis Set is distinct from Interpretation Space.

```text
INTERPRETATION SPACE
What kind of work are we doing?

HYPOTHESIS SET
What may explain the observed world?
```

The system should not attach prematurely to one convenient explanation while materially distinct alternatives remain live.

---

# 8. Epistemic Warrant

> **An Epistemic Warrant is the grounded relationship that makes a body of evidence legitimately support a particular claim for the intended use.**

A warrant may depend on:

- a valid measurement relationship,
- a Domain rule,
- a comparison standard,
- a causal mechanism,
- an inferential rule,
- an established mapping,
- an explicit assumption.

Example:

```text
DATA
Revenue increased.

CLAIM
Campaign A caused the increase.

WARRANT QUESTION
What justifies attributing the observed increase to Campaign A?
```

A source can be strong while the warrant from source to claim remains weak.

The warrant itself may require epistemic work.

---

# 9. Inquiry Design

> **Inquiry Design is the selection and sequencing of epistemic methods required to move relevant uncertainty toward the strongest justified understanding needed for the Purpose of Certainty.**

Methods may include:

- internal retrieval,
- Raw History inspection,
- Artifact inspection,
- comparison,
- calculation,
- structured reasoning,
- contradiction analysis,
- external research,
- Domain acquisition,
- triangulation,
- measurement,
- experiment,
- simulation,
- operator grounding,
- specialist input.

Method follows uncertainty.

---

# 10. Discriminating Inquiry

> **Discriminating Inquiry is inquiry selected because its possible findings can materially distinguish among competing hypotheses, warrants, or conclusions.**

The question is not merely:

> What more information can be gathered?

It is:

> **What information could separate the materially different possibilities that remain live?**

This prevents endless accumulation of evidence that only confirms the currently preferred explanation.

---

# 11. Internal, External, and Operator Grounding

## Internal Exploration
Uses information already represented in the model.

## External Exploration
Acquires new evidence from outside the current represented model.

## Operator Grounding
Used when the missing truth genuinely resides with the operator or organization, such as:

- internal policy,
- strategic preference,
- undocumented business constraint,
- risk tolerance,
- internal objective.

The operator should not be asked to answer researchable questions merely because uncertainty exists.

---

# 12. New Information Does Not Always Expand Understanding

A new observation may:

- duplicate existing understanding,
- corroborate it,
- strengthen provenance,
- qualify it,
- refine it,
- expand it,
- challenge it,
- contradict it,
- expose a new implication,
- leave the semantic model materially unchanged.

Newness of source is not equivalent to newness of meaning.

---

# 13. Impact Interpretation

> **Impact Interpretation is the determination of how newly grounded or newly observed information changes — or fails to change — the current understanding of the part of the model it touches.**

Possible forms include:

- corroborates,
- strengthens trace,
- qualifies,
- expands,
- challenges,
- contradicts,
- resolves,
- no material change,
- remains ungrounded.

These forms describe semantic effect, not implementation states.

---

# 14. Defeaters and Counterevidence

A grounded conclusion should preserve the material conditions under which it would no longer be justified.

Inquiry should actively consider:

- counterevidence,
- alternative explanations,
- rebuttals,
- exceptions,
- measurement failure,
- confounding conditions,
- conditions that defeat the Epistemic Warrant.

> **Strong grounding requires not only support but exposure to material ways the conclusion could fail.**

The burden remains proportional to Purpose of Certainty.

---

# 15. Causal Discipline

Temporal sequence is not causality.

Co-occurrence is not causality.

Association is not causality.

An expected-direction result after intervention is not automatically causality.

> **A finding should be treated as potentially coincidental with respect to causality until the model can produce a sufficiently grounded Causal Trace for the intended use of the causal claim.**

---

# 16. Causal Trace

> **A Causal Trace is a sufficiently grounded chain connecting a candidate cause to an observed effect through a plausible mechanism while accounting for material alternative explanations to the level required by the applicable Domain and Purpose of Certainty.**

Conceptually:

```text
CANDIDATE CAUSE
↓
PLAUSIBLE MECHANISM
↓
EXPECTED INTERMEDIATE EFFECTS
↓
OBSERVED EFFECT
↓
MATERIAL ALTERNATIVES
↓
EVIDENCE THAT DISCRIMINATES
↓
CAUSAL CLAIM JUSTIFIED TO REQUIRED USE
```

No claim may imply stronger causality than its trace supports.

---

# 17. Inquiry Calibration

> **Inquiry Calibration is the determination of how much and what kind of additional epistemic work is warranted given Purpose of Certainty, current grounding, Domain requirements, unresolved alternatives, consequence profile, and remaining gaps.**

Inquiry Calibration asks:

- What remains uncertain?
- Which uncertainty still matters?
- Which hypotheses remain live?
- Which warrants remain weak?
- What could defeat the current conclusion?
- What additional inquiry could materially change what is justified?
- What inquiry is unlikely to change the justified outcome?

---

# 18. Inquiry Value

> **The epistemic value of additional inquiry lies in whether plausible findings from that inquiry could materially change the justified conclusion, its scope, its warrant, or its permitted use.**

No numerical value score is required.

The presence of uncertainty alone does not justify unlimited additional research.

---

# 19. Epistemic Depth

> **Epistemic Depth is the extent to which material sub-uncertainties required by the Purpose of Certainty have been investigated, challenged, traced, discriminated, and integrated.**

Depth is not source count, token count, document volume, or elapsed time.

It may depend on:

- breadth of relevant evidence,
- independence,
- contradiction handling,
- Domain coverage,
- alternative explanations,
- warrant quality,
- causal mechanisms,
- source quality,
- consequence.

---

# 20. Epistemic Sufficiency Boundary

> **The Epistemic Sufficiency Boundary is reached when remaining uncertainty has either been reduced enough that it no longer materially compromises the Purpose of Certainty, or has been explicitly bounded such that the model knows what conclusions and uses remain justified and which do not.**

A second condition applies:

> **Further inquiry is not required when no plausible result from the remaining available inquiry is likely to materially change what is justified for the current Purpose of Certainty.**

Valid outcomes include:

- sufficiently grounded,
- bounded conditional understanding,
- inconclusive,
- no material model change,
- model expansion,
- not sufficiently grounded for the intended use.

---

# 21. Graduation

> **Graduation is the transition of an Epistemic Work Item or its outputs out of active epistemic processing once grounding is sufficient or explicitly bounded for the current Purpose of Certainty, with the result represented through the appropriate Workstream 00 and Workstream 01 structures.**

Graduation does not mean permanent truth.

A graduated understanding may re-enter Workstream 02 if:

- context changes,
- intended use changes,
- new evidence appears,
- a new relationship becomes ungrounded,
- Workstream 04 exposes new relevant context,
- Workstream 05 attempts broader generalization.

---

# 22. Invariants

> **The canonical material of Workstream 02 is uncertainty.**

> **The canonical working unit is the Epistemic Work Item.**

> **Purpose of Certainty determines epistemic burden.**

> **Certainty means justified grounding, not numerical confidence.**

> **Observed or reported information and explanation are separate.**

> **Explanation should preserve materially live alternatives rather than prematurely select one.**

> **Evidence requires a warrant to justify a claim.**

> **Inquiry should discriminate among material alternatives, not merely accumulate confirming information.**

> **Material defeaters and counterevidence are first-class epistemic concerns.**

> **Temporal sequence, co-occurrence, and association do not establish causality.**

> **Additional inquiry is warranted when its plausible findings could materially change what is justified.**

> **Inconclusive is a valid result. False certainty is not.**

> **Graduation does not require elimination of uncertainty.**


---

# Workstream 03 — Temporal Observability

## Status

**Final conceptual architecture**

## Purpose

Workstream 03 preserves the evolution of what becomes observable to the model over time and how it became observable.

Its objective is:

> **To maintain a time-anchored, traceable view of changes in the observed world, the model's observable reach, and the model's represented understanding without interpreting significance or manufacturing causality.**

Workstream 03 is observational.

It does not decide what an observation means.

---

# 1. Ownership Boundary

Workstream 00 preserves what information exists and its historical trace.

Workstream 03 preserves temporal relationships among observations.

> **Workstream 00 preserves what was observed and what happened. Workstream 03 preserves how observed reality and observability progress through time.**

Workstream 03 does not create a second history store or state primitive.

---

# 2. Fundamental Question

> **What became observable to the model over time, when did the observed condition apply in the world if that can be grounded, how did it become observable, and how does it relate to prior comparable observations?**

---

# 3. Observation Trace

> **An Observation Trace is a time-anchored record of what became observable, the process or lineage through which it became observable, any grounded World Time associated with the observed condition, and — where comparison is supported — its traceable relation to prior observations.**

Time anchoring is intrinsic to an Observation Trace.

The canonical unit is therefore **Observation Trace**, not a separate “Temporal Observation Trace.”

---

# 4. World Time

> **World Time is the time or interval in which an observed condition, event, or relationship applies in the world, when that temporal claim can itself be grounded.**

World Time may be:

- precisely known,
- approximately bounded,
- partially known,
- unknown.

The system must not manufacture World Time merely because Observation Time is known.

---

# 5. Observation Time

> **Observation Time is the time at which a condition, event, entity, relationship, assertion, or derived finding became observable to the model through a particular trace.**

Observation Time is about the model's access to information.

It is not automatically the time at which the underlying thing began to exist or became true.

> **Observation Time and World Time are distinct temporal facts.**

---

# 6. First Observation Is Not First Existence

Example:

```text
T1
Competitor X is not represented.

T2
Competitor X becomes observable through ingredient research.
```

The justified statement is:

> **Competitor X became observable to the model at T2 through this process.**

The model must not infer:

> Competitor X entered the market at T2.

unless that World Time is separately grounded.

> **First observation is not first existence.**

---

# 7. Three Classes of Progression

Workstream 03 distinguishes three materially different kinds of temporal progression.

## World Progression

> **World Progression is a traceably observed change in a condition, state, event structure, or relationship of the world itself.**

## Observability Progression

> **Observability Progression is a change in what the model can observe, how it can observe it, or what relationships its observation process can expose.**

## Represented-Understanding Progression

> **Represented-Understanding Progression is a change in the model's represented epistemic state, such as a relationship moving from ungrounded to grounded, contested, narrowed, or superseded.**

The epistemic judgment belongs elsewhere.

Workstream 03 preserves that the represented status changed over time.

A single Observation Trace may involve more than one progression class.

If the class cannot yet be distinguished, that uncertainty remains explicit.

---

# 8. Change in a Known Surface

Example:

```text
T1
AI sessions = 1,000

T2
AI sessions = 1,300
```

Workstream 03 may preserve:

> **AI sessions changed from 1,000 to 1,300 between comparable observations.**

It does not add:

- why,
- whether the change matters,
- whether an intervention caused it,
- whether a hypothesis is validated.

---

# 9. Confirmed Stability

“No change” is observable only when the relevant surface is re-observed under sufficiently comparable conditions.

```text
T1
Conversion = 3.1%

T2
Conversion = 3.1%
```

If T2 is a comparable re-observation, Workstream 03 may preserve:

> **No traceably observed change was detected between the comparable observations.**

This differs from:

```text
T1
Conversion = 3.1%

T2
No new observation exists.
```

In the second case, stability is not established.

> **Absence of a new observation is not evidence of unchanged state.**

> **Stability may only be asserted where the relevant surface was re-observed with sufficient comparability.**

---

# 10. Appearance and Disappearance

A thing that becomes newly observable has appeared in the model's reachable world.

That does not establish when it came into existence.

Likewise:

> **No longer observable is not equivalent to ceased to exist.**

Disappearance from observation may reflect:

- World Progression,
- Observability Progression,
- source loss,
- process change,
- unresolved combination.

The trace must stop where the observation stops.

---

# 11. Observation Process Lineage

> **Observation Process Lineage is the trace of sources, observations, transformations, derivations, and processes through which an observation became available to the model.**

It may preserve:

- source material,
- retrieval route,
- direct observation,
- deterministic computation,
- derivation,
- comparison process,
- research path,
- operator contribution,
- Artifact lineage.

How an observation became observable is part of the Observation Trace.

---

# 12. Direct, Computed, and Derived Observation

An Observation Trace should preserve whether the finding is:

### Direct
Observed directly from a source or surface.

### Computed
Produced deterministically from defined inputs.

### Derived
Produced through a chain of transformations, synthesis, or prior observations.

These distinctions do not determine truth by themselves.

They preserve lineage and distance from the originating surface.

---

# 13. Reproducible Observation vs Reproducible Outcome

A process may be repeatable without producing the same outcome.

Example:

A competitor is discovered while analyzing product ingredients.

The observation path may be reproducible.

That does not justify:

> Ingredient analysis reliably finds competitors.

What is justified is:

> **This process produced this observation under these conditions.**

> **Reproducibility of the observation process does not imply reproducibility of the observed outcome.**

Broader generalization belongs to Workstream 05.

---

# 14. Process Evolution Is Observable Progression

The observation process can itself evolve.

Example:

```text
T1
Ingredient analysis accidentally exposes a competitor.

T2
The process is deliberately extended.

T3
Ingredient matching exposes competitor relationships more systematically.
```

Workstream 03 preserves:

- how the process changed,
- what new observational reach appeared,
- what relationships became newly observable.

It does not decide whether a reusable method has been established.

---

# 15. Observation Before Significance

A progression does not need to be known as significant before it may be represented.

Otherwise the architecture would require prior understanding in order to notice something that may itself expand understanding.

> **Workstream 03 captures observable progression before significance is known. Materiality determines downstream work, not whether the progression may be represented.**

---

# 16. Deepest Supported Trace

> **Workstream 03 preserves progression to the deepest level directly supported by the Observation Trace, but stops where further decomposition would require explanatory inference.**

Example:

If a source element changed, an extraction output changed, and a derived metric changed, all three may be preserved when directly traceable.

The Workstream must not infer an explanation merely because deeper trace detail is available.

---

# 17. Conflicting Observation Traces

Two Observation Traces may conflict.

Workstream 03 preserves both.

It does not resolve which interpretation is correct.

Resolution belongs to epistemic work.

---

# 18. Invariants

> **The canonical unit is the Observation Trace.**

> **World Time and Observation Time are distinct.**

> **The system must not infer World Time from Observation Time.**

> **First observation is not first existence.**

> **No longer observable is not ceased to exist.**

> **World Progression, Observability Progression, and Represented-Understanding Progression must remain distinguishable.**

> **Absence of re-observation is not stability.**

> **Confirmed stability requires comparable re-observation.**

> **Observation Process Lineage is part of the trace.**

> **Direct, computed, and derived observations should remain distinguishable.**

> **Reproducible process does not imply reproducible outcome.**

> **Process evolution is itself observable progression.**

> **Workstream 03 captures progression before significance is known.**

> **Workstream 03 does not decide meaning, materiality, causality, or action.**


---

# Workstream 04 — Continuity and Context Evolution

## Status

**Final conceptual architecture**

## Purpose

Workstream 04 ensures that ongoing work remains connected to the current model-reachable world rather than to a stale or artificially closed representation that existed when the work began.

Its objective is:

> **To preserve Work Identity while actively reconstituting the current context around that work as reality, available information, relevance, and the model's observable reach evolve.**

Continuity is not passive memory.

It is active contextual renewal.

---

# 1. Fundamental Question

> **Now that this work is active, continuing, or becoming relevant again, is the context governing it still current and sufficiently complete — and where should the model look again or look next before that can be assumed?**

The problem is not only:

> What changed since last time?

It is also:

> **What may now be observable, reachable, or plausibly relevant that was absent from the previous context?**

---

# 2. Work Identity

> **Work Identity is the persistent semantic identity that allows a body of work to remain recognizably the same work across time, interruptions, sessions, Artifact revisions, Interpretation Evolution, Persistent State changes, and expansion of observable context.**

Work Identity is not merely:

- a title,
- identifier,
- thread,
- project folder,
- session,
- agent,
- model instance.

It is the semantic continuity of the underlying work.

---

# 3. Continuity Frame

> **A Continuity Frame is the current reconstructable semantic frame required to preserve Work Identity and continue work against the best available present context.**

It may draw from:

- current purpose,
- Operative Interpretation,
- Domain structure,
- current Persistent State,
- important Artifacts,
- active Epistemic Work Items,
- relevant Knowledge,
- Assumption Context,
- approvals,
- Observation Traces,
- newly gathered context.

The Continuity Frame is not a new Workstream 00 primitive.

It is a current reconstruction across the existing model.

---

# 4. Continuity Refresh

> **Continuity Refresh is the active re-examination of the model-reachable world around a body of current work in order to determine whether its governing context remains current, sufficiently complete, and appropriately open to newly observable information.**

Continuity Refresh may occur when:

- work begins,
- work continues after meaningful elapsed time,
- work resumes,
- observability expands,
- another Workstream exposes relevant progression,
- a material Artifact changes,
- consequential action depends on freshness,
- Domain structure suggests surrounding reality may have evolved.

Continuity Refresh applies during ongoing work.

No interruption is required.

---

# 5. Active Context Acquisition

Continuity Refresh is not only a reaction to information already present.

> **Active Context Acquisition is the deliberate direction of observation and gathering toward surfaces that may materially improve the current Continuity Frame.**

It asks:

- What should be re-observed?
- Where has the environment plausibly changed?
- What relationships suggest adjacent context?
- What new surface is now reachable?
- What anomaly or signal deserves another look?
- What information could make the current frame materially different?

This is a semantic responsibility, not a retrieval algorithm.

---

# 6. Established Relevant Context

Established Relevant Context is context already known to materially govern the work.

Examples:

- target metrics,
- known competitors,
- current constraints,
- governing Artifacts,
- live Persistent State,
- known dependencies,
- regulatory context,
- approved action shape.

These surfaces are natural candidates for refresh because their relevance is already established.

---

# 7. Plausibly Relevant Context

Plausibly Relevant Context is newly observable, newly reachable, or newly surfaced context whose significance is not yet confirmed but whose relation to current work is plausible enough that excluding it could leave the model stale or blind.

Examples:

- a new platform metric,
- a newly observable competitor,
- an unexpected market signal,
- a new source,
- a new Artifact,
- a newly surfaced relationship,
- a new channel surface.

> **Confirmed relevance must not be a prerequisite for contextual gathering.**

Otherwise the model can only notice changes it already knew to expect.

---

# 8. Weak Signals

A Weak Signal is a useful class of Plausibly Relevant Context:

> **newly observable or newly reachable information that may indicate an emerging change while its significance, trajectory, and materiality remain insufficiently established.**

A Weak Signal may ultimately prove irrelevant.

It must not be promoted to a trend, risk, or opportunity merely because it is novel.

The architectural requirement is only that it can remain visible long enough to be evaluated.

---

# 9. Context Frontier

> **The Context Frontier is the boundary between the context currently governing a body of work and newly observable or newly reachable context whose relevance has not yet been established.**

The Context Frontier may contain:

- Plausibly Relevant Context,
- Weak Signals,
- adjacent relationships,
- newly reachable surfaces,
- context suggested by Domain structure,
- context suggested by anomalies or Observation Traces.

Workstream 04 keeps the frontier open without treating everything on it as relevant.

---

# 10. Directed Exploration

Context refresh should neither:

- look only at what is already known,
- nor attempt an indiscriminate scan of everything.

It should expand from current work through grounded relevance cues such as:

- Domain relationships,
- observed anomalies,
- changed metrics,
- new entities,
- Artifact relationships,
- weak signals,
- shifts in observability,
- changes in Interpretation.

> **The Context Frontier should be explored outward from grounded relevance cues while remaining open to unexpected context.**

---

# 11. Gathering Is Not Interpretation

Workstream 04 may gather:

- a new metric,
- a new competitor,
- a changed market condition,
- a new Artifact,
- a Weak Signal,
- a newly reachable source.

It must not automatically conclude:

- the metric is important,
- the competitor changes strategy,
- the Weak Signal predicts a trend,
- the Artifact invalidates prior work,
- the new relationship is causal.

> **Continuity Refresh expands and updates available context; other Workstreams determine what that context means.**

---

# 12. Re-observation

Previously relevant context may become stale simply because it has not been observed recently enough for the present use.

Workstream 03 distinguishes:

```text
RE-OBSERVED STABILITY
from
NO NEW OBSERVATION
```

Workstream 04 uses that distinction to decide what should be refreshed.

> **If current work materially depends on a previously observed surface, lack of a sufficiently current observation may itself justify re-observation.**

---

# 13. New Context Without Prior Analogue

Some current context may have no previous comparable state.

Example:

```text
Previous modeled context:
5 known competitors.

Current refresh:
Competitor X becomes observable for the first time.
```

The correct continuity statement is:

> **The current context now contains a newly observable competitor that was absent from the previous modeled context.**

Its significance remains open.

---

# 14. Evolution of Relevance

Relevance can change even when the underlying object does not.

Example:

```text
Metric X already existed.

A new Operative Interpretation makes Metric X relevant now.
```

This is contextual evolution, not necessarily World Progression.

The Continuity Frame must be able to change as the semantic needs of the work change.

---

# 15. Contextual Difference

> **Contextual Difference is the difference between the context that previously governed the work and the context currently available after Continuity Refresh, without yet assuming the semantic significance of each difference.**

A refresh may reveal:

- still current,
- changed,
- stale,
- disappeared,
- newly observable,
- newly reachable,
- weak signal,
- plausibly relevant but unclassified.

---

# 16. Context Sufficiency Boundary

Continuity cannot require exhaustive observation of reality.

> **The Context Sufficiency Boundary is reached when established relevant surfaces are current enough for the present work and the plausibly relevant Context Frontier has been explored deeply enough that further contextual gathering is unlikely to materially change the current Continuity Frame for its present use.**

This boundary is:

- work-relative,
- consequence-relative,
- Domain-relative,
- time-relative.

It is not a claim that all relevant reality has been discovered.

---

# 17. Resume Delta

> **Resume Delta is the continuity-relevant subset of temporal and contextual difference identified when previously inactive work becomes active again.**

Resume Delta is a special case of Contextual Difference.

Continuity Refresh applies even without interruption.

---

# 18. Continuity Drift

> **Continuity Drift exists when the context that would otherwise govern current work no longer sufficiently matches the refreshed context available now.**

Continuity Drift may arise because:

- relevant state changed,
- an important surface is stale,
- observability expanded,
- an Artifact was superseded,
- Weak Signals accumulated,
- the Operative Interpretation changed.

Continuity Drift means the old Continuity Frame should not be reused unchanged.

---

# 19. Resumption

> **Resumption is the reconstitution of the current valid form of previously identified work through Work Identity, prior governing context, Continuity Refresh, and the resulting Contextual Difference.**

Resumption is reconstruction, not replay.

---

# 20. Session Perspective

> **A Session Perspective is a session-specific instantiation of Working Context through which an active process engages with shared Work Identity and the current Continuity Frame.**

Different Session Perspectives may legitimately differ in:

- lens,
- decomposition,
- evidence selection,
- questions,
- Interpretation candidates.

They do not need to become identical.

---

# 21. Perspective Divergence and Parallel Conflict

## Perspective Divergence

> **Perspective Divergence exists when multiple Session Perspectives form materially different but potentially compatible understandings of the same shared work.**

Divergence may be useful.

## Parallel Conflict

> **Parallel Conflict exists when separate active perspectives or work processes attempt to impose mutually incompatible assumptions, Artifact states, approvals, or consequential changes across shared reality.**

```text
DIFFERENT VIEW
≠
PARALLEL CONFLICT
```

---

# 22. Handoff

> **A Handoff is the transfer of responsibility for progressing work while preserving Work Identity and enough of the refreshed Continuity Frame for the receiver to reconstruct what presently governs the work.**

A Handoff should preserve:

- Work Identity,
- current purpose,
- Operative Interpretation,
- refreshed established context,
- relevant frontier context,
- active uncertainty,
- important Artifacts,
- known stale areas,
- material Contextual Difference.

It does not need to reproduce hidden reasoning.

---

# 23. Dormancy and Reactivation

## Dormancy

> **Dormancy is a condition in which Work Identity remains preserved even though the work is not currently active.**

## Reactivation

> **Reactivation is the return of dormant work to active relevance through Continuity Refresh rather than restoration of the old context unchanged.**

No fixed time threshold is conceptually required.

---

# 24. Historical Completion vs Current Sufficiency

A Task may have been legitimately complete when performed.

Later context may make its output insufficient for present use.

> **Historical Completion and Current Sufficiency are distinct.**

Workstream 04 prevents historically valid context from being silently treated as current context.

---

# 25. Invariants

> **Continuity is active reconstitution of current context, not preservation of prior context alone.**

> **Continuity applies during ongoing work, not only after interruption.**

> **Continuity Refresh is actively directed toward what should be looked at again or next.**

> **Previous context must not be assumed complete merely because it was previously valid.**

> **Confirmed relevance is not a prerequisite for contextual gathering.**

> **Weak Signals may be represented before their significance is known.**

> **A Weak Signal is not automatically a trend, risk, or opportunity.**

> **The Context Frontier should be explored through grounded relevance cues without becoming a closed search space.**

> **Gathering does not equal interpretation.**

> **No re-observation is not confirmed stability.**

> **Relevance can evolve even when the underlying object does not.**

> **The Context Sufficiency Boundary is work-relative, not an exhaustive-world claim.**

> **Historical Completion and Current Sufficiency are distinct.**

> **Work Identity persists across changing context.**


---

# Workstream 05 — Learning and Generalization

## Status

**Final conceptual architecture**

## Purpose

Workstream 05 determines when experience has earned the right to influence future understanding beyond the context that produced it.

Its objective is:

> **To convert sufficiently supported patterns of experience into scoped reusable understanding while preserving applicability conditions, avoiding negative transfer, detecting drift, and preventing past success from becoming rigid doctrine.**

Learning is not accumulation.

Learning is justified generalization under bounded transfer conditions.

---

# 1. Fundamental Question

> **What, if anything, should this experience teach the model beyond the specific context in which it occurred, and under what conditions is that learning safe to transfer?**

This is different from:

- what happened,
- what changed,
- what was observed,
- what currently matters,
- what worked once.

Those are inputs.

Learning exists only when experience earns reusable authority.

---

# 2. Learning Signal

> **A Learning Signal is an observation, repeated pattern, failure, correction, causal finding, process evolution, contextual difference, reuse outcome, or detected drift suggesting that some aspect of current understanding may generalize or may need revision.**

Learning Signals may arise from:

- repeated Observation Traces,
- recurring Epistemic Work Items,
- repeated Work Failure,
- repeated Recovery,
- recurring Continuity Drift,
- repeated operator correction,
- stable causal findings,
- process evolution,
- contextual patterns,
- failed reuse,
- Weak Signals that later become established patterns,
- changes in previously learned relationships.

A Learning Signal is not reusable understanding.

---

# 3. Learning Candidate

> **A Learning Candidate is a bounded proposed piece of reusable understanding derived from one or more Learning Signals and explicitly separated from the observations that produced it.**

Examples:

```text
Ingredient relationships may be a useful lens
for discovering direct product competitors.
```

```text
Metric X should not be treated as causally explanatory
without Source Y validation.
```

A Learning Candidate remains provisional until its scope, warrant, and transfer conditions are sufficiently validated.

---

# 4. Observation Is Not Generalization

The architecture must preserve:

```text
OBSERVATION
This process produced this result.

LEARNING CANDIDATE
This aspect may be reusable.

REUSABLE UNDERSTANDING
This is sufficiently supported to influence future work within a defined scope.

TRANSFER
The current context sufficiently matches the conditions under which the reusable understanding applies.
```

> **Reproducible observation does not imply reproducible outcome.**

> **Repeated outcome does not automatically establish a reusable causal rule.**

---

# 5. Purpose of Reuse

> **Purpose of Reuse is the way a Learning Candidate is intended to influence future work and therefore the level of validation required before promotion.**

Possible influence includes:

- weak prior,
- question-generation hint,
- relevance cue,
- preferred lens,
- warning,
- evidence standard,
- Domain assumption,
- default interpretation constraint.

The stronger the future authority, the stronger the required Validation Basis.

---

# 6. Generalization Scope

> **Generalization Scope is the set of conditions within which a Learning Candidate is expected to remain valid enough to influence future understanding.**

Scope may include:

- organization,
- brand,
- Domain,
- market,
- channel,
- product category,
- platform,
- data condition,
- task class,
- temporal condition,
- regulatory environment,
- process condition.

> **Prefer accurately narrow learning over incorrectly broad learning.**

---

# 7. Validation Basis

> **Validation Basis is the body of grounded evidence, Observation Traces, Epistemic Warrants, causal support, counterexamples, contextual diversity, continuity history, and reuse evidence that supports a Learning Candidate within its proposed scope.**

Validation Basis may include:

- repeated comparable observations,
- Observation Process Lineage,
- negative cases,
- Causal Traces,
- Domain-consistent mechanisms,
- operator or specialist correction,
- confirmed stability,
- reuse across different contexts,
- known boundary failures.

---

# 8. Generalization Boundary

> **The Generalization Boundary is reached when the Validation Basis is sufficient for a Learning Candidate to influence future understanding within its defined scope and intended authority without materially overstating what the evidence supports.**

There is no fixed repetition count.

The boundary depends on:

- evidence quality,
- independence,
- causal support,
- contextual diversity,
- consequence of misuse,
- intended authority,
- Domain epistemology.

---

# 9. Learning Promotion

> **Learning Promotion is the transition of a sufficiently validated Learning Candidate into reusable understanding that may intentionally influence future work within its scope.**

Promotion may update:

- Knowledge,
- Domain World Model,
- Domain Epistemology,
- Domain Agentic Grammar,
- organization-specific Knowledge.

Promotion must preserve:

- provenance,
- scope,
- uncertainty,
- counterexamples,
- applicability conditions,
- conditions that would weaken or defeat the learning.

---

# 10. Transfer Fit

> **Transfer Fit is the degree to which the current context satisfies the structural, relational, causal, Domain, and applicability conditions under which reusable understanding was validated.**

No numerical score is implied.

Transfer Fit asks:

- Is the relevant Domain structure comparable?
- Are the key relationships the same?
- Are the mechanisms plausibly the same?
- Are the constraints compatible?
- Are the environmental conditions within scope?
- Has the context materially drifted?
- Is the resemblance structural or merely superficial?

A learning may be valid generally yet inappropriate for the present context.

---

# 11. Structural Similarity Over Surface Similarity

Reuse should not be driven merely by superficial resemblance.

Stronger transfer evidence comes from similarity in:

- mechanism,
- relationships,
- constraints,
- evidence conditions,
- causal structure,
- Domain structure.

> **Reusable understanding should transfer on the basis of relevant structure, not appearance alone.**

---

# 12. Negative Transfer

> **Negative Transfer occurs when reusable understanding is applied to a context that does not sufficiently satisfy its applicability conditions and the transferred understanding reduces the quality, validity, or usefulness of the resulting work.**

Negative Transfer may occur because:

- the target Domain differs materially,
- a relationship only appeared similar,
- environmental conditions changed,
- the learned mechanism does not hold,
- Generalization Scope was too broad,
- Transfer Fit was assumed rather than examined.

---

# 13. First-Order and Second-Order Learning

## First-Order Learning

> **First-Order Learning improves reusable understanding within the existing governing Domain structure, assumptions, evidence standards, or Agentic Grammar.**

## Second-Order Learning

> **Second-Order Learning changes the governing assumptions, Domain structure, evidence standards, framing patterns, relevance rules, or Agentic Grammar through which future work is understood.**

Second-Order Learning has a larger semantic blast radius and therefore requires a Validation Basis proportionate to that effect.

---

# 14. Learning Types

The following learning forms may occur at first or second order.

## Semantic Learning
Reusable understanding about the world.

## Domain Learning
Reusable understanding that changes a Domain's World Model, Epistemology, or Agentic Grammar.

## Organizational Learning
Reusable understanding scoped to a particular organization.

## Contextual Pattern Learning
Reusable understanding about recurring contextual relationships that may guide future inquiry without becoming universal truth.

---

# 15. Learning From Success

Success is a Learning Signal.

It does not prove:

- causality,
- method validity,
- generality,
- repeatability,
- transferability.

The system should ask:

- What actually happened?
- Was the process comparable?
- Was the context comparable?
- What warrant connects the process to the result?
- Did observability change?
- What counterexamples exist?
- What part, if any, is safe to generalize?

> **Outcome success is evidence, not proof of reusable method validity.**

---

# 16. Learning From Failure

Failure may reveal:

- Domain gaps,
- weak evidence standards,
- false generalization,
- stale context,
- hidden dependencies,
- continuity failure,
- observability weakness,
- causal error,
- Negative Transfer.

Failure should alter learning only to the degree the failure itself is understood.

---

# 17. Operator Correction

Operator correction may represent:

- factual correction,
- organizational preference,
- hidden context,
- Domain expertise,
- one-off exception,
- changed objective,
- changed risk tolerance.

> **Operator correction is evidence whose semantic type and Generalization Scope must be understood before promotion.**

---

# 18. Reflection

> **Reflection is the deliberate examination of experience for the purpose of generating, refining, challenging, or re-scoping Learning Candidates and promoted reusable understanding.**

Reflection may be triggered by:

- repeated traces,
- major failure,
- surprising success,
- repeated operator intervention,
- process evolution,
- Continuity Refresh findings,
- repeated reuse,
- Negative Transfer,
- Learning Drift.

Reflection is not generic summarization.

---

# 19. Reuse Validation

> **Reuse Validation is the evaluation of promoted reusable understanding when it influences a new relevant context, using the resulting temporal, epistemic, and contextual evidence to confirm, narrow, revise, challenge, or deprecate it.**

Reuse requires two separate questions:

```text
1. WAS THE LEARNING VALID WHEN PROMOTED?
2. DOES THE CURRENT CONTEXT STILL FIT ITS APPLICABILITY CONDITIONS?
```

---

# 20. Learning Drift

> **Learning Drift is evidence that the relationship, pattern, mechanism, or applicability conditions supporting promoted reusable understanding have changed enough that its current scope or authority may no longer be justified.**

Learning Drift may be:

- abrupt,
- gradual,
- recurring,
- context-specific.

It may trigger:

- renewed epistemic work,
- narrowed scope,
- conditionalization,
- revision,
- deprecation.

Learning Drift is not proof that historical learning was wrong.

It indicates that current authority may have changed.

---

# 21. Knowledge Evolution

> **Knowledge Evolution is a traceable change to reusable understanding when new validated evidence changes its content, scope, applicability, or authority.**

Knowledge may:

- strengthen,
- weaken,
- narrow,
- broaden,
- split,
- merge,
- become conditional,
- be superseded,
- be deprecated.

---

# 22. Domain Evolution

> **Domain Evolution is a traceable change to a Domain's World Model, Epistemology, or Agentic Grammar when validated learning changes how competent work in that Domain should be understood.**

Domain Evolution is generally second-order because it changes the grammar through which future work is interpreted.

---

# 23. Deprecation

> **Deprecation is the reduction of reusable understanding's future authority when its current Validation Basis, Transfer Fit history, or changed environment no longer supports its existing scope or intended influence.**

Deprecation does not erase historical provenance.

---

# 24. Learning Must Not Create Rigidity

> **Reusable understanding should influence future priors, questions, and Interpretations without prematurely closing Interpretation Space, bypassing current grounding, or ignoring current Transfer Fit.**

The correct posture is:

> **This may be useful here because the validated applicability conditions appear to hold.**

not:

> We have seen this before, therefore the answer is already known.

---

# 25. Generalization Is an Epistemic Claim

A claim such as:

> This relationship is reusable across contexts.

is itself an epistemic claim.

Workstream 05 may therefore create new Epistemic Work Items in Workstream 02.

> **Learning does not bypass epistemic work.**

---

# 26. Invariants

> **Learning is justified generalization, not accumulation.**

> **A Learning Signal is not yet reusable understanding.**

> **A Learning Candidate is distinct from the observations that produced it.**

> **Purpose of Reuse determines the required Validation Basis.**

> **Every promoted lesson requires bounded Generalization Scope.**

> **Promotion does not guarantee applicability to the current context.**

> **Transfer Fit must be established from relevant structure, not superficial similarity alone.**

> **Negative Transfer is a real failure mode of reuse.**

> **First-Order Learning improves understanding within the governing frame.**

> **Second-Order Learning changes the governing frame itself and requires stronger validation.**

> **Reusable understanding remains temporally defeasible.**

> **Learning Drift may reduce current authority without invalidating historical learning.**

> **Success does not prove reusable method validity.**

> **Generalization itself is an epistemic claim.**

> **Promotion does not erase conditions, uncertainty, or provenance.**

> **Reuse continues to validate learning after promotion.**

> **Learning must not prematurely close Interpretation Space.**
