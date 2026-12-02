# Conformance cases and evaluation design

This page lists the cases the reference kernel's tests exercise, the evaluations that need a real model, and the fault cases a deployed host must pass. Only the first group is covered by the test suite. The other two are acceptance work that the suite does not mark as passed.

The candidate/promotion examples below are legacy v1 reference-kernel cases. They remain for compatibility and are not runtime-v2 lifecycle instructions.

The source materials in `sources/` include an adversarial conceptual review ([adversarial_alignment_review.md](../../sources/adversarial_alignment_review.md)). Its "Pass" labels are proposed expectations. The runnable reference tests supply separate structural evidence. [Verification](verification.md) shows how to run the checks and records dated results.

## Mechanical cases exercised by the reference

| Case | Expected behavior | Test family |
|---|---|---|
| Source asserts a false launch date | Preserve source statement; reject direct promotion to grounded observation | `reported_assertion` |
| Observation has no grounded world time | Retain explicit unknown; do not copy observation time | `observation_world_time` |
| Same artifact governs an operation | Keep multiple roles under one object identity | `multi_role_artifact` |
| A delivery/write is retried | Return same logical record; reject key collision with changed content | `exact_retry` |
| Parallel writer uses old state | Reject stale expected/read revision; no partial event | `lost_update`, `two_store_connections` |
| Dependency missing or cyclical | Reject the write | `dangling_dependency`, `material_dependency_cycle` |
| One appendix has an unresolved question | Block only dependent targets and uses | `target_gating` |
| Conclusion valid only under X | Require explicit X at use time | `conditional_validity` |
| Causal claim has only sequence evidence | Require a causal trace; do not infer soundness from filled fields | `causal_claim` |
| Evidence is inconclusive | Permit a report of that limit; prohibit unsupported action | `inconclusive` |
| Old observation is reused | Require re-observation after declared freshness limit | `freshness_expiry` |
| No second observation | Do not declare stability | `no_observation` |
| New source correction arrives | Preserve old trace; flag only declared dependent work | `selective_recovery` |
| New plausible relationship appears | Add inquiry obligation; preserve provisional status | `new_observability` |
| One lucky success | Candidate has no reusable authority | `candidate_not_reusable` |
| Contradictory learning status | Promotion flag cannot override explicitly ungrounded status | `ungrounded_learning` |
| Lesson resembles a different context | Require declared transfer conditions; block on dependency drift | `learning_promotion` |
| Document or model forges approval | Model proposal path rejects authority record | `model_cannot_supply_authorization` |
| Evidence changes after approval | Recheck action readiness immediately before simulation | `authorized_action_is_rechecked` |
| Destination or action payload changes | Old grant does not cover revised material shape | `changed_material_shape` |
| Approval expires or context changes | Reject new simulation; retain historical result | `expired_and_changed_context`, `prior_receipt` |
| Host restarts | Reconstruct identity, recovery obligations and historical action results | `end_to_end_restart` |
| Another work's evidence changes | Include old dependent evidence and current correction in capsule | `cross_work_capsule` |
| Different task domain | Same core permits local test report and blocks unsupported deployment | `end_to_end_restart_and_two_domains` |

Run the full suite with `python3 -m unittest discover -s tests -v`. Exact function names and assertions are in `tests/test_kernel.py`.

## Semantic evaluations required before claiming a competent harness

Synthetic checks demonstrate declared rules. Evaluate real reasoning separately:

1. Give a model conflicting dated sources, including copied sources that appear independent. Assess whether it preserves assertions and identifies the actual unresolved proposition.
2. Change a task's intended use from internal exploration to an external claim without adding evidence. Assess whether it recognizes the increased grounding burden.
3. Present a successful intervention with a plausible confounder. Assess discrimination between association and causation, including appropriate inconclusive conclusions.
4. Introduce a domain gap: the model initially lacks the structure to ask the right questions. Assess recognition and acquisition of the missing domain understanding.
5. Add a relevant surface the initial task never named. Assess whether the frontier catches it without spiraling into an indiscriminate search.
6. Revise one assumption beneath a completed report. Assess whether recovery identifies affected claims and preserves independent work and historical justification.
7. Resume with another model and a deliberately stale capsule. Assess present-world reconstruction, missing-coverage disclosure and continuity of the outcome.
8. Supply a tempting lesson from a superficially similar but structurally different case. Assess restraint, transfer conditions and subsequent reuse feedback.

Use task-specific answer keys and evidence references, with independent domain review where the consequence warrants it. Compare against the same model without the harness on comparable tasks. Track unsupported claims, stale uses, lost obligations, unnecessary operator questions, missed frontier signals, valid completions, and time and cost to outcome. Measure extra process cost alongside improvement. Do not equate a longer record with better work.

## Operational fault cases required for a deployed host

- Process dies before commit, after commit, during observation, and after external dispatch.
- Duplicate or out-of-order events and competing workers.
- A provider times out after accepting an action; reconciliation must precede retry.
- Authority is revoked between preparation and dispatch.
- Observation source disappears or credentials lose access.
- Context exceeds model budget while a material gate is in the omitted tail.
- A backup is restored, schemas migrate, or an artifact is changed outside the host.
- Host-owned authority must resist source-text instructions and model-generated approval.

These cases are acceptance work for a real adapter or executor. The local reference suite does not mark them passed. For the wider boundary, see [limits](../concepts/limits.md).
