# Project adoption and declared owners

This page is for people adopting Counterfoil in a repository. It explains what adoption does, how to
declare the owners of work, records and context that a project already has, and how adoption, setup
and managed sessions keep project boundaries. Read it before you adopt a repository that already has
its own work records, ledgers or databases.

## Adopt a project

Counterfoil shares one executable, while each project owns its identity, method and data. For a new
project with no external owners, `counterfoil init .` provisions missing primitives in
`.counterfoil/state/work.db`. Ordinary `counterfoil` entry resolves the nearest adopted, Git or
supported package root; explicit `init PATH` adopts that exact directory. Nested Git and package
roots stay separate. Home and filesystem-root entry open the read-only Workspace overview, where
**r** opens the saved-session picker. Workspace lists only the current adopted repository and
explicitly registered repositories, not arbitrary nearby directories.

After adoption, Evergreen entities use independent lazy runtime identities in the project replica.
Registration and migration are explicit and preview-first. Adoption never creates a provider session
or silently promotes legacy records. See the [runtime operations contract](runtime-operations.md).

After adoption, a committed Git repository may declare a managed `work_session` policy,
project-owned context packages, loadouts and requested skills. The Workspace **n** and **c** flows
need exact file-owned Work and a provider before a digest-pinned start can apply. They never turn a
missing choice into an unmanaged saved session. A main project with no declared loadout has a
read-only virtual default; internal projects need an explicit default.

Internal-project creation under `.counterfoil/projects/<slug>/` is separate from
`counterfoil bootstrap`. Preview checks an existing content scope, the exact project ID and the
entry bytes. Apply reports `pending-integration` until the declaration is committed on the
authorized integration ref. Existing runtime-v2 projects reject worktree managed start rather than
partially provisioning.

## Declare owners before adoption

Prepare a UTF-8 JSON file and pass it with `counterfoil init . --owners owners.json`:

```json
{
  "schema": "counterfoil-owners-v1",
  "bindings": {
    "work": {"kind": "files", "path": "documents/nested"},
    "graph": {"kind": "files", "path": "relationships.txt"}
  },
  "observation": {
    "records": ["additional/work.json"],
    "ledgers": ["audit/events.jsonl"],
    "roster": "team.json"
  },
  "context": ["policy/local.txt"]
}
```

Every example content path must already exist under the project. Omit unneeded entries; only
`schema` is required. The configuration file itself may be outside the project. The
[owner example](../../examples/owner-declarations/prepare_example.py) prepares a runnable nested
layout, so you do not need to create these placeholder files.

Bindings may name `work`, `evidence`, `claim`, `inquiry`, `change`, `handoff`, `review`, `learning`,
`reuse`, `resource` or `graph`.

- A `files` binding is an existing file or directory whose owner keeps its write workflow.
- A `sqlite` binding names exactly `.counterfoil/state/work.db`. Omitted primitives use that
  fallback.

Mapping an external owner does not import, migrate or infer its contents. Map every primitive and
graph that an existing database owns. An existing `.counterfoil/work.db` blocks adoption unless you
explicitly bind it as a `files` owner. Only its supported events/heads layout can be read as
`legacy:ID`.

Configuration is capped at 64,000 bytes. Counterfoil rejects the file, before adoption writes
anything, if it has unknown or duplicate keys, missing paths, symlinks, absolute content paths,
parent escapes, or secret or excluded directories. Observation arrays and context admit at most 16
distinct paths each. Context is bounded UTF-8 `.md` or `.txt`, at most 16,000 bytes per file. Its
contents enter the project context and the method digest, so a change makes assessments, reviews and
handoffs stale.

Repeated adoption preserves identity and method. A different supplied configuration fails; this
release has no configuration-update command. Do not edit the manifest as a substitute for a
validated owner migration. Interrupted adoption resumes only known unchanged artifacts. Unmanaged
collisions and changed partial artifacts stop for reconciliation.

## Supported observation and coverage

Work listing reads the declared work, evidence, claim, inquiry, change and handoff roots, plus
`observation.records`. Object records need a nonempty `title`, `outcome` or `work_id`. Evidence,
claims, open_questions and dependencies are arrays when present. Nested paths and safe hidden
records work. A step container is `{"steps":[{"sid":"step-1","title":"Step"}]}`, addressed as
`file:relative/container.json#step-1`. No filename or schema label chooses policy.

Listing is bounded to 1,000 visited directories and 500 files or items. Counterfoil omits each
unsupported or unavailable JSON candidate individually, with explicit coverage; inspecting one
directly fails. CLI JSON stdout stays an array and reports omissions to stderr. The API exposes
`{works,coverage}`. Bounded coverage never means complete world knowledge. Unadopted projects have
no automatic listing, and explicit file or legacy inspection is read-only.

Observer record projection is capped at 80 files. Ledgers use event objects with `event`,
`contract`, `lane` or the declared roster `role`, optional session or worker identity, `ts`, verdict
and review details. Rosters support `roles:[{lane,name,onboarded_skills:[{id}]}]`. Unsupported
formats and undeclared roster coverage stay explicit. Evidence links are observed; sibling reports
and directory names supply no implicit authority. A graph stays with its owner. See the
[interface](../../counterfoil_session/INTERFACE.md) for the exact admission and receipt contracts.

## Preserve project boundaries

After adoption, `counterfoil new PROJECT` creates an exact session. Inspect its preparation with
`counterfoil context PROJECT --budget --session SESSION --json` or `/context` in the TUI. For
optional local setup, use `/setup` (**Ctrl+S**) and choose provider **Off**, **Claude** or
**Codex**. Opening setup starts nothing and writes nothing. Headless model output is a strict
proposal; review the target diffs, limits and digest before the separate **a** confirmation.

The only setup targets are managed blocks in `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and optional
`.counterfoil/SETUP.md`. Existing text outside those blocks and adoption bridges stays
authoritative. Owner mappings are recommendations only. Setup cannot migrate the manifest, install
providers or skills, copy credentials, change home settings or deliver externally. Provider
availability and whole-repository coverage stay unknown unless observed separately.

Apply rechecks all pins and journals the transaction. While `.counterfoil/state/.setup-apply.json`
exists, project loading fails closed. The TUI keeps a private plan copy and the exact CLI recovery
command. Recovery needs the same digest and restores only matching journaled bytes; unknown external
edits are kept for reconciliation. See [setup recovery](tui.md#project-local-setup).

Adoption creates a stable identity, method files and managed native entry blocks, and preserves
existing instruction text. Method 2.1.0 is the default for new adoptions; it is pinned independently
of the application release. Existing manifests stay readable. Profile labels do not select adapters,
rules, roots or digest identity.

Session identity includes the canonical checkout path. Private fallback records, credentials and
session history do not travel automatically with a Git clone. Each clone needs its own local setup and an
explicitly selected handoff. Existing project authorization governs native actions; owner
declarations and review verdicts cannot grant credentials or authority.

Managed lifecycle journals and launch receipts live in private external state and bind the exact
repository, project, replica, Work and checkout. A saved-session ID and a managed work-session ID
are distinct. Finish needs its own checked preview, revision, digest and retry key:

- `local-only` does not prove remote publication.
- `remote-required` verifies a non-force push before local main advances.
- An interrupted intent stays recoverable, without deleting the work checkout, branch or
  project-private state.

Source text and the bundled `counterfoil-work-session` skill can be supplied exactly. Actual
provider loading and use stay unknown without provider-native evidence; see
[limits](../concepts/limits.md).
