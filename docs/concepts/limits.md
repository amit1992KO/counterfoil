# What Counterfoil proves, and what it does not

Counterfoil's receipts prove local facts: the exact bytes it supplied to a launch, the sources and versions it recorded, and the structural checks that passed. They never stand in for the provider's side of the story. This page is the one canonical statement of that boundary. Other pages link here instead of repeating it, and add only the limits specific to their own subject.

## What Counterfoil refuses to say

- **That a model read the context.** Prepared inputs and launch receipts prove the exact bytes supplied. They do not prove that a provider received, acknowledged or followed them.
- **That the context fits.** Counterfoil reports exact UTF-8 bytes and a labeled `ceil(bytes / 4)` heuristic. Provider system text, tool schemas and results, skill catalogs and bodies, history, later reads and output reserve stay unknown. Counterfoil makes no percentage or fit claim without an operator allocation.
- **That a green check means the work is right.** `counterfoil check` finds structural problems and source drift. Semantic acceptance needs an explicit `counterfoil review`.
- **That something was delivered.** A terminal capture shows local effects only. Counterfoil never infers source truth, unseen model compliance or external delivery from it.
- **That the host is hostile-proof.** Local path checks assume a trusted same-user machine. They give no isolation from a hostile writer running as the same user, and an installed provider does not establish account access.

## What Counterfoil does prove

- **The exact supplied bytes.** A launch receipt pins the project and method identity, the exact supplied instructions and the work assignment. The bundled `counterfoil-work-session` skill is pinned by exact bytes and SHA-256.
- **Source identity and drift.** Source pins and hashes show whether captured bytes still match the current source.
- **Structural soundness, on request.** `counterfoil check` assesses exact source versions. Counterfoil also checks declared dependency closure, review freshness and exact review binding, as [the method](method.md) describes. A clean result means no observed structural contradiction.
- **A checked finish.** A managed work session ends only when its integration candidate is proven on the local integration ref and, under a `remote-required` policy, on the remote ref. Provider exit is not finish evidence.

## Evergreen runtime boundary

The runtime-v2 surface keeps project and entity runtimes logically independent on one replica-local physical store. Dormant runtimes are lazy and imply no provider process. Page, cursor, projection-byte and message bounds apply per operation and transport. They do not limit total project knowledge. Parent and child messages retain owner authority, and an edit request is not an edit grant.

A terminal-first handoff proves only Counterfoil's local reservation, projection identity and terminal-launch acceptance. Provider-native sessions, history, events, approvals, authentication, tools, subagents, compaction, checkpoints and permissions stay outside Counterfoil. The full operator contract is [Evergreen runtime operations](../guide/runtime-operations.md).

## The reference kernel

The reference kernel (`counterfoil_harness/`) is a deliberately local substrate for evaluating the operational contract. The complete design has a broader boundary.

The kernel includes an opt-in [grounding contract](../reference/grounding.md) (`claims-v1`). In that mode the file adapter captures actual bytes, and the host owns source freshness traces. Domain rules enforce permitted uses, evidence bases, source modalities, age and named owners. Claim conflicts need explicit resolution, acceptance checks retain mismatches, and rendered reports bind to exact bytes and required coverage. Grounding mode still relies on authored semantic judgments and runs no provider or scheduler. The legacy behavior and limits below still apply to work in legacy mode.

| Concern | Implemented mechanical behavior | Still requires a host or domain judgment |
|---|---|---|
| WS00 | Five allowed roles, source references, immutable record versions, durable history, explicit material dependencies | Provenance authenticity, redaction policy, real entity resolution, arbitrary object-role composition |
| WS01 | Work identity record, conditional use checks, stale dependent rejection, optimistic writes, exact simulated action authority | Interpretation quality, domain adequacy, full artifact acceptance and true task completion |
| WS02 | Warrant required for non-exploratory use, permitted uses, explicit bounds, causal-trace fields, inconclusive reporting | Evidence independence, warrant validity, actual causal identification, useful inquiry |
| WS03 | Separate observation/world-time fields, required basis for known world time, explicit comparison and age checks | Authentic world-time grounding, real measurement comparability, progression classification |
| WS04 | Restart reconstruction, stale dependency agenda, frontier entries, freshness agenda, referenced historical/current versions | Live refresh, context budgets, retrieval, frontier prioritization, autonomous scheduling |
| WS05 (legacy v1) | Candidate/promotion distinction, validation fields, declared transfer conditions, withdrawn/stale learning blocks | Valid generalization, real transfer fit, second-order domain evolution, reuse outcome analysis |

The kernel stores records in SQLite and uses only Python's standard library. That is an implementation choice for the demonstration. The architecture does not depend on it.

## Important operational boundaries

The session application measures the exact UTF-8 bytes of a Counterfoil launch prompt with the labeled `ceil(bytes / 4)` heuristic. This adds no budgeting to the kernel's resume capsule and does not measure a native model's full context. Even a Counterfoil-only `within-estimate` result can coincide with provider truncation or loss of required evidence. The estimate supports no claim about model window, attention, compliance or task completeness.

Session setup adds bounded local proposals and an explicit, digest-bound, journaled write of managed project blocks. Its headless runner relies on tested native read-only and plan flags on a trusted host. Strict proposal validation does not make model prose semantically safe, and it does not prove that a provider obeyed instructions. Setup supplies no global installation, credentials, connector configuration, whole-repository retrieval, background agent or external-delivery authority. Skill availability, selection, loads and calls, and application and validation are distinct evidence states. Inspecting a catalog or setup card observes none of them.

The session application does not mediate all provider tools, grant permissions or isolate custom executables, and its review receipts do not authenticate people.

The reference kernel adds these limits:

- **Trusted local host.** The owner can write the process and database. The public model-proposal API rejects authorization records, but Python callers can reach private methods or the database. There is no authenticated operator boundary and no credential isolation.
- **Declared dependencies.** Recovery traverses only the material edges supplied. It cannot detect an omitted dependency or judge whether an edge is really material. Revisions invalidate dependent use conservatively. There is no proposition-level or branch-level solver.
- **No independent truth engine.** A plausible but false warrant can satisfy a schema. An `allowed` result means the declared mechanical conditions pass. It does not mean the work is factually correct, domain-adequate, complete or authorized for external execution.
- **No live action.** `simulate()` produces one local receipt per exact action revision and shape. Receipts stay readable through `receipts` and resumed capsules. They do not prove exactly-once network delivery, live idempotency or provider reconciliation.
- **No live model.** `Reasoner` is a Python protocol with a tested fixture implementation. No provider SDK, paid call, API credential or external tool executor is connected.
- **No background service.** The capsule derives pending obligations on demand. There is no daemon, lease queue, watchdog, recurring automation or autonomous continuation.
- **Simple domains.** The example domain JSON files are illustrative inputs, not validated expert knowledge. The kernel does not automatically load or enforce their prose.
- **Simple freshness and fit.** Optional per-observation age limits and exact context conditions demonstrate the checks. Production needs purpose-specific freshness, interval-aware measurement semantics, richer applicability and explicit unknown fit.
- **Simple authority.** The kernel binds a grant to an action revision, shape, context, actor label and expiry. It has no grant revocation API, delegated policy language, authentication or approval UI. Material evidence change still blocks simulation.
- **Local history.** Accepted record revisions and simulation receipts persist. Rejected proposals, source blobs, raw conversations, tool attempts and complete host audit events are not archived automatically. `history` returns record revisions, and `receipts` returns simulation outcomes. Neither is an independently tamper-resistant log.
- **Prefix commits.** A `step()` can accept some proposals and reject a later one. Retries use retained idempotency keys and reconciliation. There is no atomic multi-object batch.
- **No sandbox or tenant isolation.** A store serves one trusted operating scope. Sharing it between organizations needs new access-control and separation work.
- **No artifact content verifier.** Artifact text may be inline or contain a reference. In production, the host must verify real file contents and bind external versions and hashes.

These limits are not hidden work completed by prompts. They define the next integration and production acceptance gates in the [conformance guidance](../reference/conformance.md).
