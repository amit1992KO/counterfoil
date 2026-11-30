---
status: accepted
---

# The launch environment binds; mismatches refuse, never fall back

`COUNTERFOIL_SESSION_ID`, which every Counterfoil launch exports into its worker's environment, is a
binding to one Saved session, not a hint. One Session binding module answers, for every
entry path, which Saved session the entry acts on: the attached shell, then an explicit ID,
then `COUNTERFOIL_SESSION_ID`, then the entry's own fallback (reuse the Standing session, create a
fresh one, use the only existing one, or require an explicit one). When the winning ID names
a session that is unknown, unreadable, belongs to another Project, or was saved for a
Project identity that has since changed, the entry refuses with a typed reason and a
message that names the source of the ID and its recovery step. It does not try the next
source and never substitutes the Standing session. The mismatch is reported, not corrected.

A session belongs to a Project only when its repository path, Project ID, method source and
declaration route match the current Project, plus the private state root and Replica ID for
an internal Project. A legacy Saved session bound to no Project belongs to none, so it is
refused by Project-addressed entries and stays usable by session-addressed commands. The
escape is outside Counterfoil's argument surface: unset the variable with
`env -u COUNTERFOIL_SESSION_ID counterfoil ...`, launch from the Project that owns the session, or name
a session with `--session` where the command accepts one. The binding takes the environment
as an explicit mapping; only the CLI edge reads the process environment.

This is compatible with ADR 0002. The binding treats a managed Saved session as an ordinary
Saved session that its own Work checkout may reuse as its Standing session. It never creates
a Managed work session, writes lifecycle receipts, or conflates the Saved-session ID with the
Managed work session ID. It is compatible with ADR 0001 as well: runtime identity is
untouched, and binding no longer records a runtime Invocation for what is logically a read.

## Considered options

- Falling back to the Standing session when the environment names a mismatched session was
  rejected. A headless run launched with `COUNTERFOIL_SESSION_ID` is meant to inherit its worker's
  selected Work and be attributed to its own Invocation. A silent fallback would attribute
  that run to an unrelated session and hide the stale or misplaced environment that caused
  it. A mismatch is evidence that the caller is in the wrong place.
- Ignoring the environment on interactive paths (the TUI, `counterfoil open`) was rejected. It left
  `counterfoil --plain` and `counterfoil` on a TTY disagreeing about the bound session for the same
  terminal and Project, so an operator or automation could not predict whether the variable
  would be honoured, ignored or refused. Explicit operator actions inside the TUI (picking,
  creating, bootstrapping, multi-project coordination) stay explicit and are not overridden.
- An override flag (for example `--ignore-session-env`) was rejected. `env -u` already
  spells the same intent without a new argument on every entry path, and a flag would let a
  worker detach itself from its own Work attribution with one extra word. `--session` stays
  where commands already accept it, and it outranks the environment without conflict.

## Consequences

Operators who relied on `counterfoil open` or the TUI ignoring a stale `COUNTERFOIL_SESSION_ID` now see a
refusal. Every environment-sourced refusal spells out the `env -u COUNTERFOIL_SESSION_ID counterfoil ...`
form, and the operator guide lists the behaviour changes. A Provider worker bound to an
internal Project's session that runs a shortcut from the repository root is refused as a
foreign Project instead of launching the main entry into the internal session.

Refusal kinds are a closed, stable set (unknown session, unreadable session, foreign Project,
Project identity changed, ambiguous, attached conflict, explicit session required, no
sessions, internal Project needs an explicit session), so callers and a future doctor
diagnosis can branch on the reason without matching English text. After a Project is
re-adopted with a new Project ID, a named stale session is refused as identity changed,
implicit selection skips it, and reuse of the Standing session creates a new one while the
stale one stays listed unmarked; no schema changes.

Binding writes nothing except a Saved session it creates on purpose, and it never resolves
launch policy. Entries that need a launch-resolved record ask the store for it after binding;
reshaping that step belongs to launch preparation, not to this decision.
