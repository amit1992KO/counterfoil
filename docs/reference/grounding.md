# Optional claims and grounding contract

The reference kernel includes an opt-in `claims-v1` contract in
`counterfoil_harness/grounding.py`. It is a generic, local evidence contract. It does not
encode a client, source checkout, lane vocabulary or business judgment.

## What it provides

The contract keeps source bytes, claims, assessments, criteria, adjudications, artifacts
and deliveries connected by immutable revisions and explicit hashes. It distinguishes:

| Shape | Mechanical boundary |
|---|---|
| `source` | Bounded UTF-8 capture, hash, observation time and availability |
| `claim` | Subject, predicate, value, evidence and lifecycle |
| `assessment` | Claim/domain versions, reviewer rationale, intended uses and limits |
| `criterion` / `check` | A declared expectation and a host-extracted comparison |
| `adjudication` | A retained mismatch, alternative interpretation and permitted uses |
| `artifact` / `delivery` | Exact content, reviewed hash and required coverage |

The host preserves an inconclusive result as inconclusive. A model proposal cannot create
a successful check, reviewer authorization or live delivery. A changed source creates a
new revision and requires affected use to be reassessed.

## Generic local example

Use the normal reference-kernel commands with a temporary database and explicitly supplied
source paths. The exact arguments and record fields are printed by:

```sh
python3 -B -m counterfoil_harness --help
python3 -B -m counterfoil_harness capture --help
```

The adapter reads only the roots and paths supplied by the caller. It does not initialize,
modify, execute or import a target project. A capture is an observation of selected bytes,
not proof of the state of an external service or of model compliance.

## Limits

The contract still relies on an authored domain file and semantic review. It does not
authenticate provenance, establish causal truth, run a provider, schedule refreshes or
authorize external actions. Use `docs/concepts/limits.md` for the full boundary and
`docs/reference/conformance.md` for acceptance cases.
