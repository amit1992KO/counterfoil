# Project-owned entry design

Counterfoil 0.3.1 installs one executable and resolves the selected project at entry. Project
identity, method revisions, explicit owner declarations and local fallback records belong
to that checkout. Private session state is separate and keyed to canonical checkout identity.

## Data and control boundaries

- `.counterfoil/project.json` holds identity, pinned method version, bindings, observation,
  context and optional provider adapters. Only declarations choose owner behavior;
  compatibility profile labels and folder names do not.
- `.counterfoil/METHOD.md` and `.counterfoil/method.json` supply the method and WS revision history.
  New projects use method 2.1.0. Existing methods stay pinned across application updates.
- `.counterfoil/state/work.db` holds missing local primitives and separate append-only assessment
  and review tables. External files/databases keep their own authoritative write workflows.
- Managed root entry blocks expose the method to native providers while preserving existing
  instruction text. Actual instruction discovery and trust remain provider behavior.
- Private session metadata captures exact launch instructions, work association and supported
  native session mapping. No current selection can relabel an old unassigned log.

## Entry and recovery

Bare entry finds the nearest adopted, Git or supported package root. Explicit `init PATH`
uses that exact path. Nested roots remain separate and home/root entry uses a picker.
Initialization validates owner configuration before writing, serializes adoption, preserves
unknown artifacts and recovers only known unchanged planned writes. A differing owner
configuration cannot silently reconfigure an adopted project.

Every launch rereads current policy and preserves its exact supplied snapshot. Method drafts
require explicit application with current revision/context pins. Upgrade previews compare
known base clauses while preserving supported custom additions; ambiguous edits fail closed.
Journaled replacement protects cooperating Counterfoil readers, not arbitrary external writers.

## Operator experience and limits

Terminal, IDE terminal and tmux use the same project-owned entry. Claude, Codex and Gemini
adapters pass the method through native argv; custom adapters use an explicit argument vector.
Counterfoil installs no provider credentials, connector registrations or remote services. The
inspector authenticates loopback requests and keeps viewed work separate from launch assignment.

Ownership is not a semantic parser, a security sandbox or a permission grant. The supported
structures and boundaries are in [adoption](../guide/adoption.md) and the
[interface](../../counterfoil_session/INTERFACE.md). Exact commands are in the [session guide](../guide/cli.md).
