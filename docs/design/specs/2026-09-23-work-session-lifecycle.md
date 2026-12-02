# Counterfoil managed work-session lifecycle

Status: implemented · 2026-09-23 · Shipped in 0.8.0

## Outcome

A Counterfoil managed work session is one bounded attempt to complete one declared piece of work. It is
based on the latest authorized integration branch, runs in an isolated checkout by default, and is
finished only after its exact result is reconciled, checked, and proven present on the authorized
integration target. A provider process ending, a shell exiting, or an invocation completing is not
finish evidence.

This is additive to the existing saved Counterfoil session. The existing `Store` record remains the
durable shell, launch, source, and mutable selection container. A managed work session binds one
saved session to one immutable work attempt; old saved sessions remain readable and are reported as
`legacy-unmanaged`, never retroactively described as safely integrated.

## Terms and identities

- **Saved session**: the existing external `session.json` launch/selection container.
- **Managed work session**: the bounded lifecycle defined here. It has a distinct ID, one immutable
  `work_ref`, and one saved-session ID.
- **Integration target**: an exact local branch ref, normally `refs/heads/main`, plus an explicit
  publication policy of `local-only` or `remote-required`.
- **Base commit**: the exact integration-target commit from which the work checkout was created.
- **Work checkout**: the session-owned Git worktree and branch. Its path, device/inode identity,
  Git common directory, branch ref, HEAD, project ID, and replica ID are pinned.
- **Integration candidate**: the exact commit/tree produced by reconciling the frozen work head
  with the current integration target in a temporary integration worktree.
- **Finished**: the candidate is proven on the local integration ref and, when policy is
  `remote-required`, on the configured remote ref. Cleanup is a later, separate operation.

`CONTEXT.md` must define these terms and retain **Provider conversation** and **Invocation** as
provider/runtime concepts. A provider conversation may span activity within a work session; it is
never the work-session identity.

## Start contract

Start is a preview/apply operation. Preview is read-only and returns an
`counterfoil-work-session-start-plan-v1` with a canonical digest. It resolves and pins:

- adopted project and project ID;
- Git common-directory identity and repository format;
- integration ref, local OID, configured upstream ref/OID, and publication policy;
- exact work reference and optional lane/role associations;
- proposed unique branch and worktree path;
- dirty, detached, divergent, missing-ref, symlink, and existing-worktree findings.

Apply requires the displayed plan digest, a stable retry key, and an explicit publication policy.
It rechecks every pin before writing. Version 1 requires a committed `work_session` policy; CLI
arguments may confirm but cannot downgrade its publication mode or retarget its integration ref.
The default path creates branch `counterfoil/<work-session-id>` and worktree
`<state-root>/worktrees/<project-id>/<work-session-id>` at the verified integration OID,
establishes a fresh checkout-local Counterfoil replica, creates a fresh saved session rooted at that
worktree, and publishes immutable start/checkout receipts. It never copies `.counterfoil/state` from
another checkout.

Version 1 also requires the exact `work_ref` to be owned by a Git-tracked file record that resolves
to the same bytes in the worktree. A checkout-local SQLite Work owner or linked private source
returns `private-owner-not-portable`. Any project carrying `runtime_contract` returns
`runtime-v2-worktree-unsupported`, even when Work itself is file-owned, because its copied manifest
would point at an absent checkout-local runtime database. The operator must first use an explicit
owner/handoff workflow. Counterfoil does not duplicate an ignored database or invent a runtime cutover and
call the copy authoritative.
The start receipt pins the committed work-session policy digest. Edits made on the work branch
cannot weaken that session's integration target, publication mode, assessment, or check gates.

“Starts on main” means the base OID is the current authorized integration target. The provider runs
in the isolated work checkout, not in the main checkout. A future in-place mode may exist only with
an exclusive main-checkout lease and no concurrent main writer; it is out of scope for version 1.

For `remote-required`, preview uses `git ls-remote` or an equivalent read without changing local Git
state. Apply journals intent, fetches without holding lifecycle locks, then locks and rechecks both
the previewed remote OID and fetched local refs. It accepts a clean fast-forward relationship and
refuses missing upstream, divergence, force-update requirements, dirty main, or unavailable remote.
Network availability and push permission are not inferred. `local-only` is explicit and is always
labeled local-only in receipts and UI.

## Lifecycle and receipts

The private external state owns an append-only, fsynced event journal. Its derived states are:

```text
planned -> provisioning -> active -> quiescing -> ready -> integrating -> candidate-ready
local-only:      candidate-ready -> integrated-local -> finished
remote-required: candidate-ready -> publishing -> integrated-local -> finished
```

`blocked-active`, `blocked-checks`, `blocked-conflict`, `stale`, and `recovery-required` are
resumable conditions, not terminal successes. `abandoned` is explicit and never equivalent to
finished. Every transition uses an expected lifecycle revision, a retry key, and a request digest;
exact replay returns the original receipt and changed reuse is a retry conflict.

Receipts are immutable and typed: start plan, provision intent, checkout, launch association,
quiescence, frozen work head, check result, integration candidate, local integration, remote
publication, finish, and cleanup. Each receipt contains only the identities and evidence it owns.
No receipt claims model attention, semantic acceptance, external delivery, or provider history.

## Finish contract

Finish is also preview/apply and never runs merely because the shell or provider exited. Finish
preview may create a session-owned temporary integration worktree, candidate objects, and lifecycle
receipts, but it does not advance local/remote main. Apply is the only publication step.

The preview requires:

- the exact managed work-session ID and expected lifecycle revision;
- a clean session worktree with a named branch and committed work head;
- all Counterfoil-launched workers exited and all registered external workers explicitly quiesced;
- no unknown liveness reported as stopped;
- a candidate-time read-only structural assessment of the selected work and every configured check
  tied to the candidate OID/tree and source revisions;
- the current integration ref and publication authority.

The committed policy contains at least one required check command; an empty check set cannot finish.
The read-only structural assessment is serialized into the external lifecycle receipt and never
persisted into the temporary checkout's private database. Integration happens in a dedicated
temporary worktree created from the latest integration target.
The configured strategy creates a candidate without rewriting the session branch. Version 1 uses a
merge candidate; conflicts preserve the work branch and temporary conflict evidence and return
`blocked-conflict`. Checks run against the exact candidate. The service does not hold repository
locks while fetching, waiting for a provider, or running checks; it reacquires the lock and rechecks
all OIDs before publication.

After every check, candidate HEAD/tree and worktree cleanliness are revalidated. Local integration
advances `main` only through its clean owner checkout after an exact old-OID check. It must not use
raw ref movement behind a checkout that has `main` checked out. A dirty, missing, detached, or active
main checkout blocks publication. Other session worktrees and branches are never switched, reset,
rebased, cleaned, or removed.

For `remote-required`, remote publication occurs before local-main advancement. A normal non-force
push must succeed and the remote ref must resolve to the recorded candidate. Only then may the local
main owner fast-forward to the same OID. A crash between those operations is recoverable by proving
the remote candidate and safely fast-forwarding local main. If local main also advanced, recovery
builds and checks another candidate descending from both heads and publishes that newer candidate;
it never resets local or remote main. A rejected push leaves local main unchanged; apply fetches,
builds a fresh candidate descending from the latest local main, remote main, and frozen work head,
then reruns the structural assessment and every check. For `local-only`, the finish receipt
states that no remote publication was attempted or proven.

If sessions A and B both start at M0, A may publish M1. B retains its original base and branch. B's
finish candidate is built from M1 plus B, checked there, and only then may publish M2. The system
never “finishes” B by asserting that its old branch was based on main.

## Locks, crash recovery, and cleanup

The global lock order is:

```text
Git common-directory lifecycle lock
  -> checkout project lock
    -> checkout state-directory lock
      -> lifecycle-journal lock
        -> saved-session record lock
          -> saved-session root lock
```

No operation may acquire this order in reverse. Network calls, provider waits, and tests occur
outside locks and are followed by compare-and-swap revalidation. Git old/new OIDs and normal
non-force push rejection provide repository CAS in addition to lifecycle revisions.

Each side effect is preceded by a durable intent. Recovery compares the journal with `git worktree
list --porcelain`, exact path identity, branch refs, HEADs, saved-session identity, replica identity,
and worker liveness. It either completes an idempotent step, returns a precise blocker, or marks
`recovery-required`; it never guesses that integration occurred.

Cleanup is explicit after finish. Version 1 removes only proven session-owned temporary integration
worktrees and prunes their metadata. The finished work checkout is retained because its ignored
`.counterfoil/state` contains replica/fallback/runtime data; retaining it is the preservation mechanism,
not a cleanup failure. The result reports `checkout-retained-private-state`. Removing or exporting
that private state needs a later explicit archive contract. Cleanup never force-deletes a branch or
discards tracked/untracked bytes.

## Built-in skill boundary

Counterfoil ships one concise `counterfoil-work-session` skill. The skill orients an agent, invokes the shared
start/finish preview commands, explains blockers, and obtains operator authorization before an apply
or publication action when the current request has not already granted it. It does not manufacture
a redundant approval ceremony after an explicit authorized request. It contains no Git
implementation and cannot mark a session finished itself.

The deterministic service is authoritative because providers can be entered through the TUI,
plain shell, direct attach, resume, or external-worker registration, and a crash may bypass skill
instructions. Provider-native skills, history, approvals, authentication, tools, subagents,
compaction, and checkpoints remain provider-owned. Counterfoil may package and supply the skill text and
record that it was supplied; it does not claim the provider loaded or followed it.

## Compatibility and limits

- Existing 0.7.0 `session.json` files and launch receipts remain byte-readable.
- Legacy sessions have no invented work-session, Git, finish, or publication history.
- Lifecycle state lives in Counterfoil's external private state, not the fallback work database or
  runtime-v2 database.
- Browser routes may inspect lifecycle receipts but cannot start, finish, push, terminate a
  provider, switch branches, or clean worktrees.
- Non-Git and unadopted projects may keep legacy saved sessions but cannot begin a managed Git work
  session.
- Detached HEAD, submodule, bare-repository, alternate-object, and pre-existing linked source/main
  checkout cases are refused unless separately specified. Counterfoil-created managed linked worktrees
  are the supported work-checkout mechanism and are verified through their Git common directory.

## Acceptance

- A new managed session is based on the exact current authorized main OID and has a fresh worktree
  replica and saved session.
- Two sessions created concurrently have distinct branches, worktrees, replicas, and journals.
- SQLite-owned work and every runtime-v2 project are refused rather than silently copied or
  partially provisioned; supported tracked file-owned work resolves identically after worktree
  creation and launch.
- Advancing main while a session is active makes its old finish plan stale; rebuilding and retesting
  against latest main is required.
- Conflict, failed check, dirty checkout, active/unknown worker, remote rejection, or crash never
  produces a finish receipt.
- Finished proves exact local ancestry and, when required, verified remote publication.
- Provider exit and invocation completion remain distinct from work-session finish.
- Recovery and exact retries are idempotent; changed retry payloads fail.
- A launch reservation prevents finish from crossing a validated-but-not-yet-spawned provider;
  crash recovery reconciles a reserved launch without guessing.
- Cleanup never touches another session or removes the retained work checkout/private state.
