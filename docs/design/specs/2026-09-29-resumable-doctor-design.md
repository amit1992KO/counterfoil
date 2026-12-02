# Resumable doctor — design

Status: approved 2026-09-29. This is build 3 of 3 adopted from a review of an existing session CLI
(internal analysis, not published). Build 1 (session finder, PR #10)
is merged. Build 2 (skill installer, `feat/skill-installer`) provides the skill placement this
build checks and repairs.

## Problem

`counterfoil doctor` (`cli.py:650-655`) prints the version, the Python path, the state root, and the
output of `shutil.which` for six executables. It always exits 0. It does not check the install,
the skill copies, state-dir permissions, the fingerprint key, or the current project. When one
of these is wrong, nothing tells the operator what broke or which command fixes it. For the
parts Counterfoil owns, Counterfoil should repair the problem itself: safely, only after the operator
confirms, and so that an interrupted repair can resume.

## Goals

1. One read-only command reports every Counterfoil-owned precondition and names the owner command for
   each failure.
2. The safe repairs (skill copies, state-dir modes, the fingerprint key) run only after a
   confirmation step bound to a digest, the same pattern as `counterfoil setup` and `counterfoil method
   upgrade`.
3. A repair that is interrupted resumes on the next run. A step counts as done only when its
   check passes now.

## Non-goals

- Auth, login, or account checks. Counterfoil never queries provider auth state
  (`docs/reference/provider-capabilities.md`).
- Writing provider config or native session stores.
- Rewriting install or init. Both already recover on their own.
- Replaying another owner's journal (adoption, setup, migration).
- Uninstall, automatic method upgrade, daemons.
- Any claim that a provider loaded a skill. Placement is not activation.

## Commands

| Command | Writes | Output |
|---|---|---|
| `counterfoil doctor` | nothing | check lines, then the repair plan and `plan_digest: <hex>` when a repair is available |
| `counterfoil doctor --json` | nothing | one `counterfoil-doctor-v1` JSON object |
| `counterfoil doctor --probe` | nothing | also runs each found provider's `--version` (5 s limit each) |
| `counterfoil doctor --repair --expected-digest D` | only the planned repairs | the results of each repair step, then a fresh check |

`--repair` without `--expected-digest`, or with a digest that differs from the freshly computed
plan, writes nothing, prints the current plan and digest, and exits 2. `--probe` combines with
any of the above. `--json` combines with `--repair`.

Exit codes: 0 when no check fails; 1 when any check shows `fail`; 2 for a refused repair or a
usage error. A `warn` never fails the run.

## Checks

Each check returns `CheckResult(id, status, summary, detail, fix)`:

- `status` is `ok`, `warn`, `fail`, or `skip`.
- `fix` is either `None`, an owner command string (report only), or a `RepairStep`.

Checks run in this order. A check whose dependency failed is `skip` with the reason.

| id | Depends on | Check | On failure |
|---|---|---|---|
| `runtime` | — | Python ≥ 3.11; prints `__version__`, the project state root (`store.state_root()`) and the user state dir (`repo_fingerprint.user_state_dir()`) | fail, report only |
| `executables` | — | `shutil.which` for git, claude, codex, gemini, tmux, cmux; with `--probe`, the bounded `--version` output | git missing is fail; a provider missing is warn; always prints "Executable presence does not establish account or connector access." |
| `install` | — | `install-receipt.json` next to the running package exists and parses, has format 2, and its version equals `__version__`; the shim carries its marker; `counterfoil` on PATH resolves to that shim | fail with fix `python3 -m counterfoil_session.install`. When running from a source checkout (no receipt next to the package), the status is warn: "running from source" |
| `source-drift` | `install` | the receipt's `source_revision` and dirty flag compared with the source checkout HEAD, when that checkout still exists | warn with fix `python3 -m counterfoil_session.install` |
| `skills` | `install` (ok or warn) | a read-only plan per provider target from build 2 | `installed`/`updated` pending → fail with a repair step; `conflict`/`locally-modified` → warn, report only; `provider-absent` → ok ("not installed"); `error` → fail, report only |
| `state-dirs` | — | for both state roots that exist: owned by the current user, not a symlink, no group or other permission bits | wrong mode on a user-owned real directory → fail with a repair step (chmod 0700); wrong owner or a symlink → fail, report only |
| `fingerprint-key` | `state-dirs` | `repo_fingerprint`'s key reader accepts the key | missing → fail with a repair step (create it); wrong mode on a user-owned regular file → fail with a repair step (chmod 0600); wrong owner, wrong length, or not a regular file → fail, report only. The key is never regenerated or overwritten |
| `project` | — | only inside a Counterfoil project: the manifest loads, bridges are valid, the method revision is current | fail with fix `counterfoil init .` or `counterfoil method upgrade` |
| `interrupted` | — | the adoption journal (`.counterfoil/.adoption.json`) and setup apply journal (`.counterfoil/state/.setup-apply.json`) of the current project | warn with the owner command (`counterfoil init .` or `counterfoil setup`); never replayed |

## Repair plan and digest

The plan is the ordered tuple of `RepairStep(id, check_id, action, target, precondition)` for
every check whose `fix` is a repair step. `action` is one of `place-skill`, `chmod-dir`,
`create-key`, `chmod-key`. `precondition` captures what the check saw (for example the marker
sha256 and the bundled sha256, or the `lstat` mode and inode).

`plan_digest` is the sha256 of the canonical JSON of the plan (sorted keys, no whitespace). Any
change on disk that alters a precondition changes the digest, so a confirmed digest always
matches the state the operator reviewed.

## Repair execution

`--repair --expected-digest D`:

1. Open `<user_state_dir>` once with `O_NOFOLLOW | O_DIRECTORY`, `fstat` it (a user-owned real
   directory), and create and `flock` `<user_state_dir>/doctor-repair.lock` relative to that
   descriptor. If the lock is held, exit 2 with "another doctor repair is running". A lock path
   that is a symlink or a directory, or any other `OSError` here, exits 2 with a one-line
   refusal (and a JSON object with `--json`).
2. Recompute all checks and the plan. Read `<user_state_dir>/doctor-repair.json` if present.
   The repair proceeds when the fresh digest equals `D`, or when the journal's `plan_digest`
   is `D` and its stored plan hashes to `D` (a partial repair changes the fresh plan, so a
   resume runs the stored plan). Otherwise write nothing and exit 2. A journal whose digest
   is not `D` is stale: report it and replace it. The digest is also checked before the lock
   is taken, so a wrong digest never creates the lock file. A stored plan is run only when every
   step is one the current inputs could plan (a state root, the key, or a provider's skill
   dir); otherwise the resume is refused with exit 2.
3. `--repair` when the plan is empty is refused with exit 2 ("nothing to repair").
4. Write the journal (`counterfoil-doctor-repair-v1`: `plan_digest`, the full plan, `started_at`,
   `completed: []`) by temp file and `os.replace` relative to the state dir descriptor, mode 0600.
   An `OSError` here refuses the repair (exit 2).
5. Run each step in order. Just before a step, re-run its check. If the check already passes,
   record the step as `already-done`. If the precondition no longer holds, record
   `changed-since-plan` and skip the step and its dependents. Otherwise apply it, re-run the
   check, and record `repaired` or `failed: <reason>`. Append the step id to `completed`
   atomically after each step. If that write fails, record it as `journal_error`, stop writing
   the journal and carry on with the remaining steps.
6. When every step is `repaired` or `already-done` and no journal write failed, delete the
   journal (a failed unlink is recorded as `journal_error`). Otherwise keep it and print which
   steps remain.
7. Print a fresh check report. The exit code follows that report.

Repair actions:

- `place-skill`: build 2's `install_skill` for that one target. It already refuses to overwrite
  user-owned or locally edited copies.
- `chmod-dir`: open the path with `O_NOFOLLOW | O_NONBLOCK | O_DIRECTORY`, `fstat` it to
  recheck the owner and inode against the plan, then `fchmod` the current mode with the group
  and other bits cleared (`mode & 0o700`, never widened). (Linux has no
  `lchmod`, so `os.chmod(..., follow_symlinks=False)` is not portable.)
- `create-key`: `repo_fingerprint`'s existing key creator (exclusive create, mode 0600).
- `chmod-key`: the same no-follow open and `fstat` recheck (a regular file), then
  `fchmod` to `mode & 0o600`. A dir without all of `0o700` or a key without `0o400` (for
  example 0500, 0600, 0670 or 0200, 0044) is `locked`/report-only, with the `chmod 700` or
  `chmod 600` command carried in the check's fix (`owner_command` in JSON, beside any
  `repair_steps`); a resumed step on such a target is `changed-since-plan`. While the user
  state dir is locked or unsafe no digest is printed, since the repair would be refused.

Stored state is used only to report a resumed run and to show which steps an earlier run
finished. Whether a step is done is always decided by its check now.

## Units

### `counterfoil_session/skill_install.py` (build 2, extended)

- `plan_skill(skill, target) -> SkillInstall`: the same decision as `install_skill` for one
  target, without writing. The outcomes `installed` and `updated` mean "would install" and
  "would update". `install_skill` calls it, so the two cannot drift.

### `counterfoil_session/doctor.py` (new)

- `CheckResult`, `RepairStep` (frozen dataclasses), `DoctorReport(checks, plan, plan_digest)`.
- `run_checks(*, cwd, environ=None, probe=False) -> DoctorReport`: read-only.
- `apply_repairs(report, expected_digest, *, state_dir=None) -> RepairResult`.
- `render_text(report) -> str`, `to_json(report) -> dict`.

### `counterfoil_session/cli.py`

- The `doctor` subparser gains `--json`, `--probe`, `--repair`, `--expected-digest`. The
  handler calls `doctor.run_checks` or `doctor.apply_repairs` and returns their exit code.

## Error handling

- A check never raises: any exception becomes `fail` with a one-line `<TypeName>: <message>`
  reason.
- A repair step never raises: it becomes `failed` and its dependents are skipped.
- Doctor never follows a symlink when it chmods or creates. It deletes only its own files (the
  journal, its journal and key temp files) and, through the skill installer, directories that
  hold exactly Counterfoil's two skill files and partial staging directories (the installer's sweep
  of Counterfoil-marked leftovers, and the old copy when it updates its own).
- `apply_repairs` and the doctor CLI never raise: an unusable path, journal or terminal
  encoding is a refusal (exit 2, JSON object under `--json`) or a recorded failure. JSON and
  the journal are ASCII-escaped; text output backslash-escapes unencodable characters.

## Testing

New `session_tests/test_doctor.py` (unittest style, synthetic homes via `patch.object(Path,
"home")`, explicit `environ`, `COUNTERFOIL_STATE_DIR` and `XDG_STATE_HOME` under a temp dir):

- each check's ok, warn, and fail rows, including "running from source";
- the plain run writes nothing: the snapshot of the synthetic home before and after is equal;
- `--repair` with a wrong or missing digest writes nothing and exits 2;
- `--repair` with the right digest fixes a missing skill, a 0755 state dir, and a missing key,
  then the fresh report is all ok and the journal is gone;
- resume: patch the second step to raise `KeyboardInterrupt`; the journal remains; a rerun with
  the same digest reports the first step `already-done` and finishes;
- a stale journal (different digest) is ignored and replaced;
- a precondition that changes between planning and applying gives `changed-since-plan` and no
  write;
- a symlinked state dir, a key owned by someone else, a locally edited skill, and a user skill
  without a marker are left byte-for-byte untouched;
- a concurrent repair (lock held) exits 2;
- `plan_skill` and `install_skill` agree on every outcome row;
- the CLI exit codes 0, 1, 2.

## Docs

- `docs/guide/cli.md`: the `counterfoil doctor` section covers the checks, the repair flow with
  the digest, resume, and the exit codes.
- `README.md:81`: one line on `--repair`.
- `AGENTS.md` architecture list: `doctor.py` and its tests.
