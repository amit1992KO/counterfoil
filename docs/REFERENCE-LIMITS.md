# What the executable reference proves

The reference is deliberately a local substrate for evaluating the operational
contract. The complete design has a broader boundary.

The reference shipped alongside application 0.3.1 includes an opt-in [grounding contract](GROUNDING-INCREMENT.md). In that mode,
the file adapter captures actual bytes; source freshness traces are host-owned; domain
rules enforce permitted uses, evidence bases, source modalities, age and named owners;
claim conflicts require explicit resolution; acceptance checks retain mismatches; and
rendered reports are bound to exact bytes and required coverage. The legacy behavior
and limitations below remain applicable to existing legacy-mode work. The new mode
still relies on authored semantic judgments and does not run a provider or scheduler.

| Concern | Implemented mechanical behavior | Still requires a host or domain judgment |
|---|---|---|
| WS00 | Five allowed roles, source references, immutable record versions, durable history, explicit material dependencies | Provenance authenticity, redaction policy, real entity resolution, arbitrary object-role composition |
| WS01 | Work identity record, conditional use checks, stale dependent rejection, optimistic writes, exact simulated action authority | Interpretation quality, domain adequacy, full artifact acceptance and true task completion |
| WS02 | Warrant required for non-exploratory use, permitted uses, explicit bounds, causal-trace fields, inconclusive reporting | Evidence independence, warrant validity, actual causal identification, useful inquiry |
| WS03 | Separate observation/world-time fields, required basis for known world time, explicit comparison and age checks | Authentic world-time grounding, real measurement comparability, progression classification |
| WS04 | Restart reconstruction, stale dependency agenda, frontier entries, freshness agenda, referenced historical/current versions | Live refresh, context budgets, retrieval, frontier prioritization, autonomous scheduling |
| WS05 | Candidate/promotion distinction, validation fields, declared transfer conditions, withdrawn/stale learning blocks | Valid generalization, real transfer fit, second-order domain evolution, reuse outcome analysis |

The store is SQLite; the core uses Python's standard library. This is an implementation
choice for the demonstration. The original architecture remains independent of it.

## Important operational boundaries

- **Trusted local host.** The process and database are writable by their owner. The public
  model-proposal API rejects authorization records, but Python callers can access private
  methods or the database. There is no authenticated operator boundary or credential isolation.
- **Declared dependencies.** Recovery traverses the material edges supplied. It cannot
  detect an omitted dependency or judge whether an edge was really material. Revisions
  invalidate dependent use conservatively; there is no proposition/branch-level solver.
- **No independent truth engine.** A plausible but false warrant can satisfy a schema.
  The `allowed` result means declared mechanical conditions pass, not that the work is
  factually correct, domain-adequate, complete, or authorized for external execution.
- **No live action.** `simulate()` produces one local receipt per exact action revision
  and shape. Receipts remain readable through `receipts` and resumed capsules. This
  does not prove exactly-once network delivery, live idempotency, or provider reconciliation.
- **No live model.** `Reasoner` is a Python protocol, with a tested fixture implementation.
  No provider SDK, paid call, API credential, or external tool executor is connected.
- **No background service.** The capsule derives pending obligations on demand. There is
  no daemon, lease queue, watchdog, recurring automation, or autonomous continuation.
- **Simple domains.** Example domain JSON files are illustrative inputs, not validated
  expert knowledge. The reference does not automatically load or enforce their prose.
- **Simple freshness and fit.** Optional per-observation age limits and exact context
  conditions demonstrate the checks. Production needs purpose-specific freshness,
  interval-aware measurement semantics, richer applicability, and explicit unknown fit.
- **Simple authority.** The reference binds a grant to an action revision, shape, context,
  actor label, and expiry. It has no grant revocation API, delegated policy language,
  authentication, or approval UI. Material evidence change still blocks simulation.
- **Local history.** Accepted record revisions and simulation receipts persist. Rejected
  proposals, source blobs, raw conversations, tool attempts, and complete host audit events
  are not automatically archived. `history` returns record revisions; `receipts` returns
  simulation outcomes. Neither is an independently tamper-resistant log.
- **Prefix commits.** A `step()` can accept some proposals and reject a later one. Retries
  use retained idempotency keys and reconciliation; there is no atomic multi-object batch.
- **No sandbox or tenant isolation.** A store is for one trusted operating scope. Sharing
  it between organizations requires new access-control and separation work.
- **No artifact content verifier.** Artifact text may be inline or contain a reference;
  the host must verify real file contents and bind external versions/hashes in production.

These limits are not hidden work completed by prompts. They define the next integration
and production acceptance gates in the [conformance guidance](CONFORMANCE.md).
