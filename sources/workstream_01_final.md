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
