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
