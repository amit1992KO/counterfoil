# Optional claims and grounding contract

This page describes the opt-in `claims-v1` contract in the reference kernel (`counterfoil_harness/grounding.py`). It keeps source bytes, claims and deliveries connected by exact hashes, and it shows what each record shape guarantees mechanically. The contract is generic and local. It encodes no client, source checkout, lane vocabulary or business judgment.

## What it provides

The contract connects source bytes, claims, assessments, criteria, adjudications, artifacts and deliveries through immutable revisions and explicit hashes. It distinguishes these shapes:

| Shape | Mechanical boundary |
|---|---|
| `source` | Bounded UTF-8 capture, hash, observation time and availability |
| `claim` | Subject, predicate, value, evidence and lifecycle |
| `assessment` | Claim/domain versions, reviewer rationale, intended uses and limits |
| `criterion` / `check` | A declared expectation and a host-extracted comparison |
| `adjudication` | A retained mismatch, alternative interpretation and permitted uses |
| `artifact` / `delivery` | Exact content, reviewed hash and required coverage |

The host keeps an inconclusive result inconclusive. A model proposal cannot create a successful check, a reviewer authorization or a live delivery. A changed source creates a new revision, and affected use must be reassessed.

## Generic local example

Use the normal reference-kernel commands with a temporary database and explicitly supplied source paths. These commands print the exact arguments and record fields:

```sh
python3 -B -m counterfoil_harness --help
python3 -B -m counterfoil_harness capture --help
```

The adapter reads only the roots and paths the caller supplies. It does not initialize, modify, execute or import a target project. A capture observes selected bytes. It does not prove the state of an external service or model compliance.

## Limits

The contract relies on an authored domain file and semantic review. It does not authenticate provenance, establish causal truth, run a provider, schedule refreshes or authorize external actions. See [limits](../concepts/limits.md) for the full boundary and [conformance](conformance.md) for acceptance cases.
