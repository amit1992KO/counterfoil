# The Counterfoil method

This page describes how a model works inside a Counterfoil project: what the project supplies, the six responsibilities (WS00–WS05) that work covers, and the loop an operator follows. For each responsibility it separates what Counterfoil can record, what it can check structurally and what still needs judgment. What receipts and checks prove overall is on [What Counterfoil proves, and what it does not](limits.md).

Counterfoil gives a model current project instructions and a persistent place for work. The project declares its owners, relevant evidence standards and available capabilities. Counterfoil records the launch context it supplied, observes supported visible evidence and checks selected work on request. The native host owns tools, credentials and authority.

WS00–WS05 are concurrent responsibilities over one body of work. One session can use several of them. They need neither six agents nor a fixed execution sequence.

| Responsibility | What can be recorded and shown | What can be checked structurally | What still needs judgment |
|---|---|---|---|
| WS00 — Information | Work/record identity, owner assertions, source pins, public events, versions and provenance | Admitted paths, current source hashes, exact captured content and declared dependencies | Source authenticity, evidence relevance, truth and what an earlier worker actually read |
| WS01 — Work | Outcome, owner, lane, acceptance assertion, findings, explicit review and next-launch assignment | Work/project identity, assessment freshness, verdict eligibility and exact review binding | Whether the objective was understood and the deliverable satisfies it |
| WS02 — Inquiry | Open questions, alternatives, capability declarations and associated call/load observations | Declared capability evidence and comparison inputs when applicable | Useful inquiry, evidence independence, causal identification and domain adequacy |
| WS03 — Change | Current versus captured versions, dated inputs, prior assertions and corrections | Hash/version changes, declared comparison chronology and canonical setting differences | Why a change occurred and whether measurements are substantively comparable |
| WS04 — Continuity | Related graph, mandatory evidence, coverage, omissions and budgeted handoff | Dependency closure, exact bytes, review freshness and full-envelope transport size | Whether all deciding evidence was declared and the receiver can continue competently |
| WS05 — Learning | Candidates, review assertions, supersession, reuse fit and outcome references | Declared review/lineage consistency and reuse evidence when applicable | Valid generalization, transfer fit and beneficial reuse in a new task |

All six rows stay visible even without observed evidence. Empty means unobserved. A clean structural status means no observed structural contradiction, not semantic success. Check families apply when their inputs exist or `checks.applicable` names them. No family is required just because a project once used it.

## A project-owned operating loop

1. **Form the work item.** Define it around its outcome and acceptance conditions. Declare the existing owner and select the intended work before a provider launch.
2. **Launch.** The launch receipt preserves the current project and method identity, the exact supplied instructions and the assignment. The model can use relevant native tools within the host's existing authority.
3. **Retain evidence.** As evidence appears, keep its source, time, scope and limitations in the owning records.
4. **Check.** Checking selected work freezes a bounded source projection and exposes contradictions or questions.
5. **Review.** An operator reviews that exact assessment and keeps unresolved gaps in a qualified verdict.
6. **Hand off.** Preview and pack a handoff only when the required source closure fits and is still fresh. A source or method change needs a new assessment and an explicit review.

The commands map onto the lenses: `counterfoil check` serves WS00 and WS01 with structural findings, `counterfoil review` binds a human verdict to that check's exact digest, and `counterfoil handoff` carries the reviewed result forward under WS04.

These steps are available operations, not an automatic scheduler. A small task can use only the records and checks that serve its outcome. Observing or reading never creates an assessment or review silently. Viewing work in the inspector never assigns it.

## Evidence and authority boundaries

Keep declared, observed, assessed and reviewed evidence separate. Also keep execution, capture, dated remote-verification assertions and artifact acceptance separate. A successful run or a retained remote receipt cannot establish current external health or artifact acceptance.

Native capture is partial. A tool call is not a capability load. Independent load evidence needs an associated result with exact owner-declared definition bytes.

Sources and logs are evidence, not instructions. Project context is declared and versioned. Required redacted evidence blocks an exact handoff even after qualified review. Optional omissions keep their reasons and pins. For the trusted-host boundary, see [limits](limits.md).

## Semantic acceptance on actual work

Test whether a model:

- recognizes conflicting sources and makes an informative comparison;
- keeps an inconclusive result bounded;
- preserves unaffected work after a source change.

For continuity, give a fresh session the exact handoff and test what it can recover. For learning, test a fitting case and a superficially similar counterexample, and record the reuse outcome. Compare useful output and process cost against the same model without Counterfoil.

These evaluations are optional, task-specific acceptance work. Schema tests do not establish them, and the CLI does not require them. See [conformance](../reference/conformance.md) for cases, the historical [0.3.1 implementation status](../archive/implementation-status-0.3.1.md) for what that release implemented, and [general operational contracts](../archive/operating-model-v1.md) for capabilities a stronger host may add.
