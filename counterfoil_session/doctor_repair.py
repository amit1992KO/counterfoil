"""Apply a reviewed doctor repair plan under a lock, with a journal that resumes.

Whether a step is done is always decided by its check now. The journal only lets a
rerun with the same digest finish the plan the operator reviewed, and report what an
earlier run finished. Doctor deletes only its own journal and, through the skill
installer, directories that hold exactly Counterfoil's two skill files.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import doctor
from .builtin_skill import load as load_builtin_skill
from .doctor import DoctorInputs, DoctorReport, RepairResult, RepairStep, StepOutcome
from .repo_fingerprint import KEY_NAME, _read_key, fingerprint_key
from .skill_install import (
    SKILL_NAME,
    SkillTarget,
    install_skill,
    plan_skill,
    skill_targets,
)

JOURNAL_NAME = "doctor-repair.json"
LOCK_NAME = "doctor-repair.lock"
JOURNAL_SCHEMA = "counterfoil-doctor-repair-v1"
MAX_JOURNAL_BYTES = 1_000_000
DONE = frozenset({"repaired", "already-done"})
STEP_KEYS = frozenset({"id", "check_id", "action", "target", "precondition", "depends_on"})


class RepairBusy(Exception):
    """Another doctor repair holds the lock."""


class RepairFailed(Exception):
    """A step could not be applied; the message is the recorded reason."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class RepairRefused(Exception):
    """The lock or the state dir cannot be used safely; the message is one line."""


def _one_line(exc: BaseException) -> str:
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:200]


@contextmanager
def repair_lock(user_state: Path) -> Iterator[int]:
    """Hold the repair lock; yield a descriptor of the user state dir opened once.

    The dir is opened without following a link and must be a real dir the user owns.
    The lock and the journal are then created relative to that descriptor, so a swap of
    the path afterwards cannot redirect them.
    """
    try:
        user_state.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory = os.open(user_state, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError as exc:
        raise RepairRefused(f"cannot open the user state dir: {_one_line(exc)}") from exc
    try:
        if not doctor.owned_by_user(os.fstat(directory)):
            raise RepairRefused("the user state dir is owned by another user")
        try:
            lock = os.open(
                LOCK_NAME,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
                dir_fd=directory,
            )
        except OSError as exc:
            raise RepairRefused(f"cannot open the repair lock: {_one_line(exc)}") from exc
        try:
            if not stat.S_ISREG(os.fstat(lock).st_mode):
                raise RepairRefused("the repair lock is not a regular file")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RepairBusy(str(user_state / LOCK_NAME)) from exc
            except OSError as exc:
                raise RepairRefused(f"cannot lock: {_one_line(exc)}") from exc
            yield directory
        finally:
            os.close(lock)
    finally:
        os.close(directory)


def _valid_journal(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    completed = value.get("completed")
    return (
        value.get("schema") == JOURNAL_SCHEMA
        and isinstance(value.get("plan_digest"), str)
        and isinstance(value.get("started_at"), str)
        and isinstance(value.get("plan"), list)
        and isinstance(completed, list)
        and all(isinstance(item, str) for item in completed)
    )


def read_journal(
    path: Path | str, dir_fd: int | None = None
) -> tuple[dict[str, Any] | None, bool]:
    """(the journal when well formed, whether anything is at the path)."""
    try:
        info = os.lstat(path, dir_fd=dir_fd)
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JOURNAL_BYTES:
        return None, True
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None, True
            value = json.loads(handle.read(MAX_JOURNAL_BYTES + 1))
    except (OSError, ValueError, RecursionError):
        return None, True
    return (value if _valid_journal(value) else None), True


def write_journal(directory: int, value: Mapping[str, Any]) -> None:
    """Replace the journal atomically, relative to the user state dir descriptor."""
    temporary = f".{JOURNAL_NAME}.{secrets.token_hex(8)}.tmp"
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(dict(value), handle, ensure_ascii=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, JOURNAL_NAME, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary, dir_fd=directory)
        raise


def step_from_json(value: object) -> RepairStep:
    if not isinstance(value, dict) or set(value) != STEP_KEYS:
        raise ValueError("malformed repair step")
    if not all(isinstance(value[key], str) for key in ("id", "check_id", "action", "target")):
        raise ValueError("malformed repair step")
    if value["action"] not in doctor.ACTIONS:
        raise ValueError(f"unknown repair action {value['action']!r}")
    precondition, depends_on = value["precondition"], value["depends_on"]
    if (
        not isinstance(precondition, dict)
        or not isinstance(depends_on, list)
        or not all(isinstance(item, str) for item in depends_on)
    ):
        raise ValueError("malformed repair step")
    return RepairStep(
        id=value["id"],
        check_id=value["check_id"],
        action=value["action"],
        target=value["target"],
        precondition=dict(precondition),
        depends_on=tuple(depends_on),
    )


def step_is_producible(step: RepairStep, inputs: DoctorInputs) -> bool:
    """Whether the current inputs could themselves plan this action on this target."""
    if step.action == "chmod-dir":
        return step.target in {str(path) for _, path in doctor._state_roots(inputs)}
    if step.action in ("create-key", "chmod-key"):
        return step.target == str(inputs.user_state / KEY_NAME)
    if step.action == "place-skill":
        return any(
            target.root is not None
            and target.provider == step.precondition.get("provider")
            and step.target == str(target.root / SKILL_NAME)
            for target in skill_targets(inputs.environ)
        )
    return False


def accepted_plan(
    current: DoctorReport, journal: Mapping[str, Any] | None, expected: str
) -> tuple[RepairStep, ...] | None:
    """The fresh plan when its digest matches, else the journal's own self-verified plan.

    A journal plan is accepted only when every step is one the current inputs could
    plan themselves; anything else raises RepairRefused, so a doctored journal cannot
    point a step at a path this run would never have planned.
    """
    if current.plan and current.plan_digest == expected:
        return current.plan
    if journal is None or journal.get("plan_digest") != expected:
        return None
    try:
        steps = tuple(step_from_json(item) for item in journal["plan"])
        digest = doctor.plan_digest(steps)
    except (KeyError, TypeError, ValueError):
        return None
    if not steps or digest != expected:
        return None
    for step in steps:
        if not step_is_producible(step, current.inputs):
            raise RepairRefused(
                f"the journal plan step {step.id!r} targets {step.target!r}, "
                "which this run would not plan"
            )
    return steps


def _skill_target(step: RepairStep) -> SkillTarget:
    return SkillTarget(str(step.precondition["provider"]), Path(step.target).parent)


def _key_accepted(path: Path) -> bool:
    try:
        _read_key(path)
    except (OSError, ValueError):
        return False
    return True


def is_done(step: RepairStep) -> bool:
    """The step's own check, run now."""
    path = Path(step.target)
    if step.action == "place-skill":
        skill = load_builtin_skill(SKILL_NAME)
        return plan_skill(skill, _skill_target(step)).outcome == "unchanged"
    if step.action == "chmod-dir":
        return doctor.dir_state(path).kind == "ok"
    if step.action in ("create-key", "chmod-key"):
        return _key_accepted(path)
    raise RepairFailed(f"unknown repair action {step.action!r}")


def precondition_problem(step: RepairStep) -> str | None:
    """Why the state the plan recorded no longer holds, or None when it still does."""
    path = Path(step.target)
    expected = step.precondition
    if step.action == "place-skill":
        skill = load_builtin_skill(SKILL_NAME)
        planned = plan_skill(skill, _skill_target(step))
        if planned.outcome != expected["planned"]:
            return f"planned {expected['planned']}, now {planned.outcome}"
        if skill.sha256 != expected["bundled_sha256"]:
            return "the bundled skill changed since the plan"
        if doctor.skill_md_sha256(path) != expected["present_sha256"]:
            return "SKILL.md changed since the plan"
        return None
    if step.action == "create-key":
        return "a key file appeared since the plan" if os.path.lexists(path) else None
    try:
        info = path.lstat()
    except FileNotFoundError:
        return f"{path} no longer exists"
    seen: dict[str, int] = doctor.identity(info)
    if step.action == "chmod-key":
        seen["size"] = info.st_size
        if not stat.S_ISREG(info.st_mode):
            return f"{path} is no longer a regular file"
    elif not stat.S_ISDIR(info.st_mode):
        return f"{path} is no longer a real directory"
    if not doctor.owned_by_user(info):
        return f"{path} is owned by another user"
    mode = stat.S_IMODE(info.st_mode)
    if step.action == "chmod-key" and not mode & 0o400:
        return f"{path} mode {mode:04o} is not readable by you"
    if step.action == "chmod-dir" and mode & 0o700 != 0o700:
        return f"{path} mode {mode:04o} is not usable by you"
    if seen != dict(expected):
        return f"{path} changed since the plan"
    return None


def _chmod_exact(
    path: Path, keep: int, expected: Mapping[str, Any], *, directory: bool
) -> None:
    """Drop every mode bit outside `keep` from the exact inode the plan saw.

    Works through a descriptor that never follows a link, and only ever clears bits.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_DIRECTORY if directory else 0)
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        same = (info.st_dev, info.st_ino) == (expected["dev"], expected["ino"])
        if not same or not doctor.owned_by_user(info):
            raise RepairFailed(f"{path} changed while it was being opened")
        os.fchmod(descriptor, stat.S_IMODE(info.st_mode) & keep)
    finally:
        os.close(descriptor)


def apply_step(step: RepairStep) -> None:
    path = Path(step.target)
    if step.action == "place-skill":
        (result,) = install_skill(load_builtin_skill(SKILL_NAME), [_skill_target(step)])
        if result.outcome not in ("installed", "updated"):
            raise RepairFailed(f"{result.outcome}: {result.reason}")
    elif step.action == "chmod-dir":
        _chmod_exact(path, 0o700, step.precondition, directory=True)
    elif step.action == "create-key":
        fingerprint_key(path.parent)  # exclusive, no-replace create at mode 0600
    elif step.action == "chmod-key":
        _chmod_exact(path, 0o600, step.precondition, directory=False)
    else:
        raise RepairFailed(f"unknown repair action {step.action!r}")


def run_step(step: RepairStep) -> StepOutcome:
    """Recheck, then apply. Never raises, except that an interrupt still stops the run."""
    try:
        if is_done(step):
            return StepOutcome(step.id, "already-done")
        problem = precondition_problem(step)
        if problem is not None:
            return StepOutcome(step.id, "changed-since-plan", problem)
        apply_step(step)
        if is_done(step):
            return StepOutcome(step.id, "repaired")
        return StepOutcome(step.id, "failed", "its check still does not pass")
    except RepairFailed as exc:
        return StepOutcome(step.id, "failed", str(exc)[:200])
    except Exception as exc:  # noqa: BLE001 - a repair step never raises
        return StepOutcome(step.id, "failed", f"{type(exc).__name__}: {exc}"[:200])


def _run(
    inputs: DoctorInputs,
    final_inputs: DoctorInputs,
    plan: tuple[RepairStep, ...],
    digest: str,
    journal: Mapping[str, Any] | None,
    present: bool,
    directory: int,
) -> RepairResult:
    resumed = journal is not None and journal["plan_digest"] == digest
    earlier: tuple[str, ...] = tuple(journal["completed"]) if journal and resumed else ()
    started = journal["started_at"] if journal and resumed else _now()
    completed = list(earlier)
    record = {
        "schema": JOURNAL_SCHEMA,
        "plan_digest": digest,
        "started_at": started,
        "plan": [step.to_json() for step in plan],
        "completed": completed,
    }
    try:
        write_journal(directory, record)
    except (OSError, ValueError) as exc:
        return RepairResult(
            report=doctor.check_inputs(final_inputs),
            refused=f"cannot write the repair journal: {_one_line(exc)}",
        )
    outcomes: list[StepOutcome] = []
    blocked: dict[str, str] = {}
    journal_error: str | None = None
    for step in plan:
        blocker = next((d for d in step.depends_on if d in blocked), None)
        if blocker is not None:
            outcome = StepOutcome(
                step.id, "skipped", f"depends on {blocker} ({blocked[blocker]})"
            )
        else:
            outcome = run_step(step)
        outcomes.append(outcome)
        if outcome.outcome not in DONE:
            blocked[step.id] = outcome.outcome
        elif step.id not in completed:
            completed.append(step.id)
            if journal_error is None:
                try:
                    write_journal(directory, {**record, "completed": list(completed)})
                except (OSError, ValueError) as exc:
                    journal_error = f"cannot update the repair journal: {_one_line(exc)}"
    finished = not blocked
    if finished and journal_error is None:
        try:
            os.unlink(JOURNAL_NAME, dir_fd=directory)
        except FileNotFoundError:
            pass
        except OSError as exc:
            journal_error = f"cannot remove the repair journal: {_one_line(exc)}"
    return RepairResult(
        report=doctor.check_inputs(final_inputs),
        outcomes=tuple(outcomes),
        resumed=resumed,
        previously_completed=earlier,
        stale_journal=present and not resumed,
        journal_kept=not finished or journal_error is not None,
        journal_error=journal_error,
    )


def apply_repairs(
    report: DoctorReport, expected_digest: str, *, state_dir: Path | None = None
) -> RepairResult:
    """Run the plan whose digest the operator reviewed; see the module docstring."""
    inputs = replace(report.inputs, probe=False)
    user_state = (
        inputs.user_state if state_dir is None else Path(state_dir).expanduser().absolute()
    )
    journal_path = user_state / JOURNAL_NAME
    current = doctor.check_inputs(inputs)
    journal, _ = read_journal(journal_path)

    def refuse(reason: str) -> RepairResult:
        # A refusal reports with the caller's own inputs, so a probe report stays one.
        return RepairResult(report=doctor.check_inputs(report.inputs), refused=reason)

    try:
        accepted = accepted_plan(current, journal, expected_digest)
    except RepairRefused as exc:
        return refuse(str(exc))
    if accepted is None:
        shown = current.plan_digest or "nothing to repair"
        reason = (
            f"digest {expected_digest or '(none)'} does not match the current plan ({shown})"
        )
        return refuse(reason)
    state = doctor.dir_state(user_state)
    if state.kind in ("unsafe", "locked"):
        return refuse(f"the user state dir {state.reason}")
    try:
        with repair_lock(user_state) as directory:
            current = doctor.check_inputs(inputs)
            journal, present = read_journal(JOURNAL_NAME, directory)
            plan = accepted_plan(current, journal, expected_digest)
            if plan is None:
                return refuse("the plan changed; review it again")
            return _run(
                inputs, report.inputs, plan, expected_digest, journal, present, directory
            )
    except RepairBusy:
        return refuse("another doctor repair is running")
    except RepairRefused as exc:
        return refuse(str(exc))
