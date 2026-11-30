"""Read-only checks of what Counterfoil owns, and the digest-bound plan to repair it.

`run_checks` never writes. `apply_repairs` hands a reviewed plan to `doctor_repair`,
which runs it under a lock with a resumable journal. Doctor never checks provider auth,
never writes provider config, and never replays another owner's journal.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .builtin_skill import load as load_builtin_skill
from .git_workspace import git_command
from .install import MARKER, RECEIPT_FORMAT
from .project import (
    MANIFEST,
    METHOD_VERSION,
    PENDING,
    RUNTIME_MIGRATION_PENDING,
    SETUP_PENDING,
    UPGRADE_PENDING,
    discover_project,
    load_project,
    validate_bridges,
)
from .repo_fingerprint import KEY_BYTES, KEY_NAME, _read_key
from .skill_install import HINT, SKILL_NAME, _digest, plan_skill, skill_targets

SCHEMA = "counterfoil-doctor-v1"
REPAIR_RESULT_SCHEMA = "counterfoil-doctor-repair-result-v1"
PYTHON_FLOOR = (3, 11)
INSTALL_FIX = "python3 -m counterfoil_session.install"
RUNNING_FROM_SOURCE = "running from source"
PROVIDERS = ("claude", "codex", "gemini")
EXECUTABLES = ("git", *PROVIDERS, "tmux", "cmux")
ACCESS_NOTE = "Executable presence does not establish account or connector access."
PLACEMENT_NOTE = "Placement is not activation; it does not show a provider loaded the skill."
PROBE_TIMEOUT = 5
PROBE_BYTES = 4096
MAX_RECEIPT_BYTES = 1_000_000
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
ACTIONS = ("place-skill", "chmod-dir", "create-key", "chmod-key")
CHECK_IDS = (
    "runtime",
    "executables",
    "install",
    "source-drift",
    "skills",
    "state-dirs",
    "fingerprint-key",
    "project",
    "interrupted",
)
STATUS_MARKS = {"ok": "ok  ", "warn": "warn", "fail": "FAIL", "skip": "skip"}
SKILL_WORDS = {
    "installed": "would install",
    "updated": "would update",
    "unchanged": "current",
    "conflict": "conflict",
    "locally-modified": "locally modified",
    "provider-absent": "not installed",
    "error": "error",
}
PROJECT_JOURNALS = (
    (PENDING, "adoption", "counterfoil init ."),
    (SETUP_PENDING, "setup apply", "counterfoil setup apply"),
    (UPGRADE_PENDING, "method upgrade", "counterfoil method upgrade --apply"),
    (RUNTIME_MIGRATION_PENDING, "runtime migration", "counterfoil runtime migrate --apply"),
)

Runner = Callable[..., subprocess.CompletedProcess[bytes]]


@dataclass(frozen=True)
class RepairStep:
    id: str
    check_id: str
    action: str
    target: str
    precondition: dict[str, Any]
    depends_on: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "check_id": self.check_id,
            "action": self.action,
            "target": self.target,
            "precondition": dict(self.precondition),
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True)
class CheckResult:
    id: str
    status: str
    summary: str
    detail: tuple[str, ...] = ()
    fix: str | tuple[RepairStep, ...] | None = None
    owner_command: str | None = None

    @property
    def repairs(self) -> tuple[RepairStep, ...]:
        return self.fix if isinstance(self.fix, tuple) else ()

    def to_json(self) -> dict[str, Any]:
        fix: dict[str, Any] | None = None
        if isinstance(self.fix, str):
            fix = {"owner_command": self.fix}
        elif self.fix:
            fix = {"repair_steps": [step.id for step in self.fix]}
        if self.owner_command and not isinstance(self.fix, str):
            fix = {**(fix or {}), "owner_command": self.owner_command}
        return {
            "id": self.id,
            "status": self.status,
            "summary": self.summary,
            "detail": list(self.detail),
            "fix": fix,
        }


@dataclass(frozen=True)
class DoctorInputs:
    cwd: Path
    environ: dict[str, str]
    probe: bool
    package_root: Path
    project_state: Path
    user_state: Path
    runner: Runner


@dataclass(frozen=True)
class DoctorReport:
    checks: tuple[CheckResult, ...]
    plan: tuple[RepairStep, ...]
    plan_digest: str | None
    inputs: DoctorInputs


@dataclass(frozen=True)
class StepOutcome:
    step_id: str
    outcome: str
    reason: str | None = None


@dataclass(frozen=True)
class RepairResult:
    report: DoctorReport
    refused: str | None = None
    outcomes: tuple[StepOutcome, ...] = ()
    resumed: bool = False
    previously_completed: tuple[str, ...] = ()
    stale_journal: bool = False
    journal_kept: bool = False
    journal_error: str | None = None

    @property
    def exit_code(self) -> int:
        return 2 if self.refused else report_exit_code(self.report)


@dataclass(frozen=True)
class DirState:
    kind: str
    reason: str
    info: os.stat_result | None = None


def project_state_path(environ: Mapping[str, str], override: Path | str | None = None) -> Path:
    """store.state_root() without resolving, so a symlinked state root stays visible."""
    value = override or environ.get("COUNTERFOIL_STATE_DIR")
    if not value:
        return Path.home() / ".local" / "state" / "counterfoil"
    return Path(value).expanduser().absolute()


def user_state_path(environ: Mapping[str, str]) -> Path:
    """repo_fingerprint.user_state_dir() computed from an explicit environment."""
    base = environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return (root / "counterfoil").absolute()


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8", "surrogateescape")


def plan_digest(plan: tuple[RepairStep, ...]) -> str | None:
    if not plan:
        return None
    return hashlib.sha256(canonical([step.to_json() for step in plan])).hexdigest()


def report_exit_code(report: DoctorReport) -> int:
    return 1 if any(check.status == "fail" for check in report.checks) else 0


def owned_by_user(info: os.stat_result) -> bool:
    """The ownership test shared by the checks and the repair rechecks."""
    return info.st_uid == os.getuid()


def identity(info: os.stat_result) -> dict[str, int]:
    return {
        "dev": info.st_dev,
        "ino": info.st_ino,
        "uid": info.st_uid,
        "mode": stat.S_IMODE(info.st_mode),
    }


def dir_state(path: Path) -> DirState:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return DirState("missing", "does not exist yet")
    except OSError as exc:
        reason = " ".join(f"{type(exc).__name__}: {exc}".split())[:200]
        return DirState("unsafe", f"cannot be inspected ({reason})")
    if stat.S_ISLNK(info.st_mode):
        return DirState("unsafe", "is a symlink", info)
    if not stat.S_ISDIR(info.st_mode):
        return DirState("unsafe", "is not a directory", info)
    if not owned_by_user(info):
        return DirState("unsafe", "is owned by another user", info)
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o700 != 0o700:
        command = f"chmod 700 {shlex.quote(str(path))}"
        reason = f"has mode {mode:04o}; the owner cannot use it; run {command}"
        return DirState("locked", reason, info)
    if mode & 0o077:
        return DirState("mode", f"mode {mode:04o} allows group or other access", info)
    return DirState("ok", f"private (mode {mode:04o})", info)


def skill_md_sha256(skill_dir: Path) -> str | None:
    """The present SKILL.md digest, read without following a symlink."""
    return _digest(skill_dir / "SKILL.md")


def _guarded(check_id: str, check: Callable[[], CheckResult]) -> CheckResult:
    try:
        return check()
    except Exception as exc:  # noqa: BLE001 - a check never raises
        return CheckResult(check_id, "fail", f"{type(exc).__name__}: {exc}"[:200])


def _runtime(inputs: DoctorInputs) -> CheckResult:
    version = ".".join(str(part) for part in sys.version_info[:3])
    detail = (
        f"counterfoil {__version__}",
        f"python {sys.executable}",
        f"project state root: {inputs.project_state}",
        f"user state dir: {inputs.user_state}",
    )
    if tuple(sys.version_info[:2]) < PYTHON_FLOOR:
        floor = ".".join(str(part) for part in PYTHON_FLOOR)
        return CheckResult("runtime", "fail", f"Python {version} is older than {floor}", detail)
    return CheckResult("runtime", "ok", f"Python {version}, Counterfoil {__version__}", detail)


def _probe(executable: str, runner: Runner) -> str:
    try:
        completed = runner(
            [executable, "--version"],
            shell=False,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return f"failed: no answer within {PROBE_TIMEOUT} s"
    except OSError as exc:
        return f"failed: {type(exc).__name__}: {exc}"[:200]
    if completed.returncode != 0:
        return f"failed: exit {completed.returncode}"
    output = (completed.stdout or b"") + b"\n" + (completed.stderr or b"")
    text = output[:PROBE_BYTES].decode("utf-8", "replace").strip()
    return (text.splitlines()[0] if text else "")[:200] or "(no output)"


def _executables(inputs: DoctorInputs) -> CheckResult:
    search = inputs.environ.get("PATH", os.defpath)
    found = {name: shutil.which(name, path=search) for name in EXECUTABLES}
    detail = [f"{name}: {found[name] or 'not installed'}" for name in EXECUTABLES]
    problems = [f"{name} not found" for name in PROVIDERS if found[name] is None]
    if inputs.probe:
        for name in PROVIDERS:
            executable = found[name]
            if executable is not None:
                line = _probe(executable, inputs.runner)
                detail.append(f"{name} --version: {line}")
                if line.startswith("failed"):
                    problems.append(f"{name} --version failed")
    detail.append(ACCESS_NOTE)
    if found["git"] is None:
        return CheckResult("executables", "fail", "git is not on PATH", tuple(detail))
    if problems:
        return CheckResult("executables", "warn", "; ".join(problems), tuple(detail))
    return CheckResult("executables", "ok", "git and every provider found", tuple(detail))


def read_receipt(package_root: Path) -> dict[str, Any] | None:
    path = package_root / "install-receipt.json"
    if not path.exists():
        return None
    if path.stat().st_size > MAX_RECEIPT_BYTES:
        raise ValueError("install receipt is too large")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("install receipt is not a JSON object")
    return value


def _shim_problems(shim: Path, package_root: Path) -> list[str]:
    try:
        info = shim.lstat()
    except FileNotFoundError:
        return [f"shim {shim} is missing"]
    if not stat.S_ISREG(info.st_mode):
        return [f"shim {shim} is not a regular file"]
    head = shim.read_bytes()[:4096].decode("utf-8", "replace")
    if MARKER not in head[:300]:
        return [f"shim {shim} lacks the Counterfoil installer marker"]
    if shlex.quote(str(package_root / "counterfoil_session" / "run.py")) not in head:
        return [f"shim {shim} does not start this installed copy"]
    return []


MAX_WRAPPER_BYTES = 64 * 1024


def _wrapper_references_shim(found: Path, shim: Path) -> bool:
    """True when `found` is a small regular text file naming the shim. Never raises."""
    try:
        target = Path(os.path.realpath(found))
        if not stat.S_ISREG(target.lstat().st_mode):
            return False
        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(MAX_WRAPPER_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_WRAPPER_BYTES:
            return False
        text = raw.decode("utf-8")
    except (OSError, ValueError):
        return False
    spellings = [str(shim)]
    try:
        relative = shim.relative_to(Path.home()).as_posix()
    except (ValueError, RuntimeError, OSError):
        relative = None
    if relative is not None:
        spellings += [f"{head}/{relative}" for head in ("$HOME", "${HOME}", "~")]
    return any(spelling in text for spelling in spellings)


def _install(inputs: DoctorInputs) -> CheckResult:
    path = inputs.package_root / "install-receipt.json"
    if not path.exists():
        return CheckResult("install", "warn", RUNNING_FROM_SOURCE, (f"no receipt at {path}",))
    try:
        receipt = read_receipt(inputs.package_root) or {}
    except (OSError, ValueError) as exc:
        summary = f"install receipt unreadable: {exc}"[:200]
        return CheckResult("install", "fail", summary, (str(path),), INSTALL_FIX)
    problems: list[str] = []
    notes: list[str] = []
    if receipt.get("format") != RECEIPT_FORMAT:
        problems.append(f"receipt format is {receipt.get('format')!r}, not {RECEIPT_FORMAT}")
    if receipt.get("version") != __version__:
        problems.append(
            f"receipt version {receipt.get('version')!r} differs from {__version__}"
        )
    shim = inputs.package_root.parents[2] / "bin" / "counterfoil"
    problems.extend(_shim_problems(shim, inputs.package_root))
    found = shutil.which("counterfoil", path=inputs.environ.get("PATH", os.defpath))
    if found is None:
        problems.append("counterfoil is not on PATH")
    elif Path(found).resolve() == shim.resolve():
        pass
    elif _wrapper_references_shim(Path(found), shim):
        notes.append(f"counterfoil on PATH is a wrapper that references the shim: {found}")
    else:
        problems.append(f"counterfoil on PATH is {found}, not {shim}")
    detail = (f"receipt: {path}", f"shim: {shim}", *notes, *problems)
    if problems:
        return CheckResult("install", "fail", problems[0], detail, INSTALL_FIX)
    return CheckResult("install", "ok", f"Counterfoil {__version__} installed", detail)


def _source_drift(inputs: DoctorInputs, install: CheckResult) -> CheckResult:
    if install.status != "ok":
        reason = install.summary if install.summary == RUNNING_FROM_SOURCE else None
        return CheckResult("source-drift", "skip", reason or "install check did not pass")
    receipt = read_receipt(inputs.package_root) or {}
    revision, source = receipt.get("source_revision"), receipt.get("source")
    if receipt.get("source_status") == "unversioned" or not isinstance(revision, str):
        summary = "installed from an unversioned source; drift cannot be judged"
        return CheckResult("source-drift", "skip", summary)
    if not isinstance(source, str) or not Path(source).is_dir():
        return CheckResult("source-drift", "skip", "the source checkout no longer exists")
    try:
        head = git_command(Path(source), "rev-parse", "HEAD", timeout=5)
    except ValueError as exc:
        summary = f"could not read the source checkout HEAD: {exc}"[:200]
        return CheckResult("source-drift", "warn", summary, (f"source: {source}",))
    detail = (f"source: {source}", f"installed: {revision}", f"checkout HEAD: {head}")
    if head != revision:
        summary = f"source moved from {revision[:12]} to {head[:12]} since install"
        return CheckResult("source-drift", "warn", summary, detail, INSTALL_FIX)
    if receipt.get("installed_from_dirty_tree") is True:
        summary = "installed from a tree with uncommitted changes"
        return CheckResult("source-drift", "warn", summary, detail, INSTALL_FIX)
    return CheckResult("source-drift", "ok", "installed copy matches the checkout HEAD", detail)


def _skills(inputs: DoctorInputs, install: CheckResult) -> CheckResult:
    if install.status not in ("ok", "warn"):
        return CheckResult("skills", "skip", "install check failed")
    skill = load_builtin_skill(SKILL_NAME)
    steps: list[RepairStep] = []
    detail: list[str] = []
    failed: list[str] = []
    warned: list[str] = []
    for target in skill_targets(inputs.environ):
        planned = plan_skill(skill, target)
        word = SKILL_WORDS.get(planned.outcome, planned.outcome)
        line = f"{planned.provider}: {word} {planned.path or planned.reason or ''}".rstrip()
        if planned.outcome in ("conflict", "locally-modified"):
            line += f" ({planned.reason}); {HINT}"
            warned.append(planned.provider)
        elif planned.outcome == "error":
            line += f" ({planned.reason})"
            failed.append(planned.provider)
        elif planned.outcome in ("installed", "updated") and planned.path is not None:
            failed.append(planned.provider)
            steps.append(
                RepairStep(
                    id=f"place-skill:{planned.provider}",
                    check_id="skills",
                    action="place-skill",
                    target=planned.path,
                    precondition={
                        "provider": planned.provider,
                        "planned": planned.outcome,
                        "bundled_sha256": skill.sha256,
                        "present_sha256": skill_md_sha256(Path(planned.path)),
                    },
                )
            )
        detail.append(line)
    detail.append(PLACEMENT_NOTE)
    if failed:
        summary = f"skill copy needs attention: {', '.join(failed)}"
        return CheckResult("skills", "fail", summary, tuple(detail), tuple(steps) or None)
    if warned:
        summary = f"left in place: {', '.join(warned)}"
        return CheckResult("skills", "warn", summary, tuple(detail))
    return CheckResult(
        "skills", "ok", "every present provider has the current skill", tuple(detail)
    )


def _state_roots(inputs: DoctorInputs) -> tuple[tuple[str, Path], ...]:
    if inputs.project_state == inputs.user_state:
        return (("user-state", inputs.user_state),)
    return (("project-state", inputs.project_state), ("user-state", inputs.user_state))


def _state_dirs(inputs: DoctorInputs) -> CheckResult:
    steps: list[RepairStep] = []
    detail: list[str] = []
    blocking: list[str] = []
    commands: list[str] = []
    for label, path in _state_roots(inputs):
        state = dir_state(path)
        detail.append(f"{label}: {path} {state.reason}")
        if state.kind == "mode" and state.info is not None:
            steps.append(
                RepairStep(
                    id=f"chmod-dir:{label}",
                    check_id="state-dirs",
                    action="chmod-dir",
                    target=str(path),
                    precondition=identity(state.info),
                )
            )
        elif state.kind == "unsafe":
            blocking.append(f"{label} {path} {state.reason}")
        elif state.kind == "locked":
            blocking.append(f"{label} {path} {state.reason}")
            commands.append(f"chmod 700 {shlex.quote(str(path))}")
    owner = "; ".join(commands) or None
    fix: str | tuple[RepairStep, ...] | None = tuple(steps) or owner
    if blocking:
        return CheckResult("state-dirs", "fail", blocking[0], tuple(detail), fix, owner)
    if steps:
        summary = f"{len(steps)} state dir(s) allow group or other access"
        return CheckResult("state-dirs", "fail", summary, tuple(detail), fix)
    return CheckResult("state-dirs", "ok", "state dirs are private", tuple(detail))


def _fingerprint_key(
    inputs: DoctorInputs, state_repairs: tuple[RepairStep, ...]
) -> CheckResult:
    user = dir_state(inputs.user_state)
    if user.kind in ("unsafe", "locked"):
        return CheckResult("fingerprint-key", "skip", f"the user state dir {user.reason}")
    path = inputs.user_state / KEY_NAME
    detail = (str(path),)
    after = tuple(s.id for s in state_repairs if s.id == "chmod-dir:user-state")

    def report_only(summary: str, fix: str | None = None) -> CheckResult:
        return CheckResult("fingerprint-key", "fail", summary, detail, fix)

    try:
        info = path.lstat()
    except FileNotFoundError:
        step = RepairStep(
            "create-key", "fingerprint-key", "create-key", str(path), {"exists": False}, after
        )
        return CheckResult(
            "fingerprint-key", "fail", "fingerprint key is missing", detail, (step,)
        )
    if not stat.S_ISREG(info.st_mode):
        return report_only("fingerprint key is not a regular file")
    if not owned_by_user(info):
        return report_only("fingerprint key is owned by another user")
    if info.st_size != KEY_BYTES:
        return report_only("fingerprint key has the wrong length")
    if not info.st_mode & 0o400:
        return report_only(
            f"fingerprint key mode {stat.S_IMODE(info.st_mode):04o} is not readable by you",
            f"chmod 600 {shlex.quote(str(path))}",
        )
    if info.st_mode & 0o077:
        precondition = {**identity(info), "size": info.st_size}
        step = RepairStep(
            "chmod-key", "fingerprint-key", "chmod-key", str(path), precondition, after
        )
        summary = f"fingerprint key mode {stat.S_IMODE(info.st_mode):04o} is not private"
        return CheckResult("fingerprint-key", "fail", summary, detail, (step,))
    try:
        _read_key(path)
    except (OSError, ValueError) as exc:
        return report_only(str(exc)[:200])
    return CheckResult("fingerprint-key", "ok", "fingerprint key is private and valid", detail)


def _project(inputs: DoctorInputs) -> CheckResult:
    root = discover_project(inputs.cwd)
    if root is None or not (root / MANIFEST).exists():
        return CheckResult("project", "skip", "not inside a Counterfoil project")
    blocking = [
        label
        for relative, label, _ in PROJECT_JOURNALS
        if relative != PENDING and os.path.lexists(root / relative)
    ]
    if blocking:
        summary = f"an interrupted {blocking[0]} blocks loading; see interrupted"
        return CheckResult("project", "skip", summary)
    try:
        manifest = load_project(root)
        validate_bridges(root)
    except (OSError, ValueError) as exc:
        return CheckResult(
            "project", "fail", str(exc)[:200], (str(root),), "counterfoil init ."
        )
    version = manifest.get("method_version")
    if manifest.get("runtime_contract") is None and version != METHOD_VERSION:
        summary = f"method {version} is not the current {METHOD_VERSION}"
        return CheckResult(
            "project", "fail", summary, (str(root),), "counterfoil method upgrade"
        )
    return CheckResult("project", "ok", f"{root}: method {version}", (str(root),))


def _interrupted(inputs: DoctorInputs) -> CheckResult:
    root = discover_project(inputs.cwd)
    if root is None or not (root / ".counterfoil").is_dir():
        return CheckResult("interrupted", "skip", "not inside a Counterfoil project")
    found = [
        (label, command, root / relative)
        for relative, label, command in PROJECT_JOURNALS
        if os.path.lexists(root / relative)
    ]
    if not found:
        return CheckResult("interrupted", "ok", "no interrupted owner journal")
    detail = tuple(f"{label}: {path} (resume with {command})" for label, command, path in found)
    detail += ("doctor never replays another owner's journal",)
    commands = "; ".join(command for _, command, _ in found)
    return CheckResult("interrupted", "warn", f"interrupted {found[0][0]}", detail, commands)


def check_inputs(inputs: DoctorInputs) -> DoctorReport:
    runtime = _guarded("runtime", lambda: _runtime(inputs))
    executables = _guarded("executables", lambda: _executables(inputs))
    install = _guarded("install", lambda: _install(inputs))
    drift = _guarded("source-drift", lambda: _source_drift(inputs, install))
    skills = _guarded("skills", lambda: _skills(inputs, install))
    state_dirs = _guarded("state-dirs", lambda: _state_dirs(inputs))
    key = _guarded("fingerprint-key", lambda: _fingerprint_key(inputs, state_dirs.repairs))
    project = _guarded("project", lambda: _project(inputs))
    interrupted = _guarded("interrupted", lambda: _interrupted(inputs))
    checks = (
        runtime,
        executables,
        install,
        drift,
        skills,
        state_dirs,
        key,
        project,
        interrupted,
    )
    plan = tuple(step for check in checks for step in check.repairs)
    try:
        digest = plan_digest(plan)
    except Exception:  # noqa: BLE001 - run_checks never raises; no digest means no repair
        return DoctorReport(checks, (), None, inputs)
    return DoctorReport(checks, plan, digest, inputs)


def run_checks(
    *,
    cwd: Path,
    environ: Mapping[str, str] | None = None,
    probe: bool = False,
    project_state: Path | None = None,
    package_root: Path | None = None,
    runner: Runner | None = None,
) -> DoctorReport:
    """Every check, read-only, in the spec's order; never raises for a check's failure."""
    env = dict(os.environ if environ is None else environ)
    inputs = DoctorInputs(
        cwd=Path(cwd),
        environ=env,
        probe=probe,
        package_root=package_root or PACKAGE_ROOT,
        project_state=project_state_path(env, project_state),
        user_state=user_state_path(env),
        runner=runner or subprocess.run,
    )
    return check_inputs(inputs)


def apply_repairs(
    report: DoctorReport, expected_digest: str, *, state_dir: Path | None = None
) -> RepairResult:
    """Run a reviewed plan; `doctor_repair` owns the lock, the journal and resume."""
    repair = importlib.import_module(".doctor_repair", __package__)
    result = repair.apply_repairs(report, expected_digest, state_dir=state_dir)
    assert isinstance(result, RepairResult)
    return result


def render_text(report: DoctorReport) -> str:
    lines = [f"Counterfoil doctor {__version__}"]
    for check in report.checks:
        lines.append(f"{STATUS_MARKS[check.status]}  {check.id:<15}  {check.summary}")
        lines.extend(f"      {line}" for line in check.detail)
        if isinstance(check.fix, str):
            lines.append(f"      fix: {check.fix}")
        elif check.owner_command:
            lines.append(f"      fix: {check.owner_command}")
        lines.extend(f"      repair: {step.id}" for step in check.repairs)
    if report.plan:
        count = len(report.plan)
        lines += ["", f"Repair plan ({count} step{'' if count == 1 else 's'}):"]
        lines += [f"  {n}. {step.id}: {step.target}" for n, step in enumerate(report.plan, 1)]
        user = dir_state(report.inputs.user_state)
        if user.kind in ("unsafe", "locked"):
            lines.append(f"Repair is unavailable: the user state dir {user.reason}")
        else:
            lines += [
                f"plan_digest: {report.plan_digest}",
                "Apply it with: counterfoil doctor --repair "
                f"--expected-digest {report.plan_digest}",
            ]
    return "\n".join(lines)


def to_json(report: DoctorReport) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "version": __version__,
        "exit_code": report_exit_code(report),
        "checks": [check.to_json() for check in report.checks],
        "plan": [step.to_json() for step in report.plan],
        "plan_digest": report.plan_digest,
    }


def render_repair_text(result: RepairResult) -> str:
    if result.refused:
        return "\n".join([f"Repair refused: {result.refused}", "", render_text(result.report)])
    lines: list[str] = []
    if result.stale_journal:
        lines.append("Replaced a repair journal left by a different plan.")
    if result.resumed:
        earlier = ", ".join(result.previously_completed) or "none"
        lines.append(
            f"Resuming an interrupted repair of this plan; finished earlier: {earlier}"
        )
    for outcome in result.outcomes:
        suffix = f" ({outcome.reason})" if outcome.reason else ""
        lines.append(f"{outcome.step_id}: {outcome.outcome}{suffix}")
    if result.journal_error:
        lines.append(f"Journal problem: {result.journal_error}")
    if result.journal_kept:
        remaining = [
            o.step_id for o in result.outcomes if o.outcome not in ("repaired", "already-done")
        ]
        left = f"remaining: {', '.join(remaining)}" if remaining else "no step remains"
        lines.append(
            f"Journal kept; {left}. Rerun the same command after "
            "an interruption, or review a fresh plan with counterfoil doctor."
        )
    lines += ["", render_text(result.report)]
    return "\n".join(lines)


def repair_to_json(result: RepairResult) -> dict[str, Any]:
    return {
        "schema": REPAIR_RESULT_SCHEMA,
        "refused": result.refused,
        "resumed": result.resumed,
        "previously_completed": list(result.previously_completed),
        "stale_journal": result.stale_journal,
        "journal_kept": result.journal_kept,
        "journal_error": result.journal_error,
        "steps": [
            {"id": o.step_id, "outcome": o.outcome, "reason": o.reason} for o in result.outcomes
        ],
        "exit_code": result.exit_code,
        "report": to_json(result.report),
    }
