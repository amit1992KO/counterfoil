"""Place Counterfoil's bundled skill in each provider's native skills directory.

Discovery stays with the provider. Counterfoil places exact bytes it owns, marks them, and
never overwrites a skill it did not write. Placement is not activation: nothing here
shows that a provider loaded or followed the skill.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .builtin_skill import BuiltinSkill
from .builtin_skill import load as load_builtin_skill

MARKER_NAME = ".counterfoil-managed.json"
MARKER_SCHEMA = "counterfoil-managed-skill-v1"
MAX_SKILL_BYTES = 1024 * 1024
SKILL_NAME = "counterfoil-work-session"
EXPECTED_ENTRIES = frozenset({"SKILL.md", MARKER_NAME})
HINT = (
    "left in place; move it out of this skills directory (or delete it) "
    "to let Counterfoil install its copy"
)


@dataclass(frozen=True)
class SkillTarget:
    provider: str
    root: Path | None
    reason: str | None = None
    error: bool = False  # the reason is an exception raised while resolving this provider


@dataclass(frozen=True)
class SkillInstall:
    provider: str
    path: str | None
    outcome: str
    sha256: str | None
    reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _target(provider: str, configured: str | None, default: Path) -> SkillTarget:
    if configured:
        config = Path(configured).expanduser()
        if not config.is_absolute():
            return SkillTarget(
                provider, None, f"relative config directory {configured!r} cannot be resolved"
            )
    else:
        config = default
    if not config.is_dir():
        return SkillTarget(provider, None, f"{config} does not exist")
    return SkillTarget(provider, config.resolve() / "skills")


def skill_targets(environ: Mapping[str, str] | None = None) -> tuple[SkillTarget, ...]:
    """Claude, then Codex; a provider without its config directory is reported absent."""
    environ = os.environ if environ is None else environ
    providers = (
        ("claude", "CLAUDE_CONFIG_DIR", ".claude"),
        ("codex", "CODEX_HOME", ".codex"),
    )
    targets = []
    for provider, variable, directory in providers:
        try:
            targets.append(_target(provider, environ.get(variable), Path.home() / directory))
        except Exception as exc:  # noqa: BLE001 - one provider's failure must not hide the other
            detail = getattr(exc, "strerror", None) or exc
            reason = f"{type(exc).__name__}: {detail}"[:200]
            targets.append(SkillTarget(provider, None, reason, error=True))
    return tuple(targets)


def _read_bounded(path: Path) -> bytes | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SKILL_BYTES:
            return None
        return handle.read(MAX_SKILL_BYTES + 1)


def _marker(directory: Path, name: str) -> dict[str, Any] | None:
    raw = _read_bounded(directory / MARKER_NAME)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("schema") != MARKER_SCHEMA
        or value.get("name") != name
        or not isinstance(value.get("sha256"), str)
    ):
        return None
    return value


def _digest(path: Path) -> str | None:
    data = _read_bounded(path)
    return None if data is None else hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(path, 0o644)


def _stage(root: Path, skill: BuiltinSkill) -> Path:
    staged = Path(tempfile.mkdtemp(prefix=f".{skill.name}-stage-", dir=root))
    try:
        os.chmod(staged, 0o755)
        _write(staged / "SKILL.md", skill.data)
        marker = {
            "schema": MARKER_SCHEMA,
            "name": skill.name,
            "version": skill.version,
            "sha256": skill.sha256,
        }
        _write(staged / MARKER_NAME, json.dumps(marker).encode() + b"\n")
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged


def _entries(directory: Path) -> set[str] | None:
    try:
        return {entry.name for entry in directory.iterdir()}
    except OSError:
        return None


def _counterfoil_owned(directory: Path, name: str) -> str | None:
    """The marker sha256, only if the directory holds exactly what Counterfoil wrote."""
    try:
        if directory.is_symlink() or not directory.is_dir():
            return None
        if _entries(directory) != EXPECTED_ENTRIES:
            return None
        for entry in EXPECTED_ENTRIES:
            if not stat.S_ISREG((directory / entry).lstat().st_mode):
                return None
    except OSError:
        return None
    marker = _marker(directory, name)
    if marker is None or _digest(directory / "SKILL.md") != marker["sha256"]:
        return None
    return marker["sha256"]


def _not_owned_reason(directory: Path, marker: dict[str, Any]) -> str:
    entries = _entries(directory) or set()
    extra = sorted(entries - EXPECTED_ENTRIES)
    if extra:
        listed = ", ".join(extra[:3])
        return f"contains files Counterfoil did not write: {listed}"
    if _digest(directory / "SKILL.md") != marker["sha256"]:
        return "SKILL.md differs from what Counterfoil wrote"
    return "contents are not exactly what Counterfoil wrote"


def _sweep(root: Path, name: str) -> None:
    """Remove an interrupted run's leftovers only if Counterfoil's naming and contents match."""
    pattern = re.compile(rf"\.{re.escape(name)}-(stage|old)-[A-Za-z0-9_]{{8}}")
    for entry in root.iterdir():
        if pattern.fullmatch(entry.name) and _counterfoil_owned(entry, name) is not None:
            shutil.rmtree(entry)


WRITE_OUTCOMES = frozenset({"installed", "updated"})


def _decide(skill: BuiltinSkill, target: SkillTarget) -> tuple[SkillInstall, str | None]:
    """The read-only decision for one present target, plus Counterfoil's owned marker sha256."""
    assert target.root is not None
    root = target.root
    path = root / skill.name

    def result(
        outcome: str, sha256: str | None = None, reason: str | None = None
    ) -> SkillInstall:
        return SkillInstall(target.provider, str(path), outcome, sha256, reason)

    if root.is_symlink() or (root.exists() and not root.is_dir()):
        return result("conflict", reason=f"{root} is not a plain directory"), None
    try:
        info = path.lstat()
    except FileNotFoundError:
        return result("installed", skill.sha256), None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return result("conflict", reason="the target is a symlink or not a directory"), None
    marker = _marker(path, skill.name)
    if marker is None:
        return result(
            "conflict", reason="no Counterfoil marker; this skill is not Counterfoil's"
        ), None
    owned = _counterfoil_owned(path, skill.name)
    if owned is None:
        reason = _not_owned_reason(path, marker)
        return result("locally-modified", _digest(path / "SKILL.md"), reason), None
    if owned == skill.sha256:
        return result("unchanged", owned), owned
    return result("updated", skill.sha256), owned


def _error(skill: BuiltinSkill, target: SkillTarget, exc: Exception) -> SkillInstall:
    detail = getattr(exc, "strerror", None) or exc
    path = None if target.root is None else str(target.root / skill.name)
    reason = f"{type(exc).__name__}: {detail}"[:200]
    return SkillInstall(target.provider, path, "error", None, reason)


def plan_skill(skill: BuiltinSkill, target: SkillTarget) -> SkillInstall:
    """What install_skill would do for one target, without writing anything.

    `installed` and `updated` mean "would install" and "would update". install_skill
    decides through this function, so a plan and an install cannot drift apart.
    """
    if target.root is None:
        outcome = "error" if target.error else "provider-absent"
        return SkillInstall(target.provider, None, outcome, None, target.reason)
    try:
        return _decide(skill, target)[0]
    except Exception as exc:  # noqa: BLE001 - a plan reports; it never raises
        return _error(skill, target, exc)


def _place(skill: BuiltinSkill, target: SkillTarget) -> SkillInstall:
    """Write for a target planned `installed` or `updated`; decides again after the sweep."""
    assert target.root is not None
    root = target.root
    path = root / skill.name

    def result(
        outcome: str, sha256: str | None = None, reason: str | None = None
    ) -> SkillInstall:
        return SkillInstall(target.provider, str(path), outcome, sha256, reason)

    decided, _ = _decide(skill, target)
    if decided.outcome not in WRITE_OUTCOMES:
        return decided
    if not root.exists():
        root.mkdir(mode=0o755)
        os.chmod(root, 0o755)  # only a directory this call created; never widen the user's
    _sweep(root, skill.name)
    decided, owned = _decide(skill, target)
    if decided.outcome == "installed":
        staged = _stage(root, skill)
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        else:
            shutil.rmtree(staged, ignore_errors=True)
            return result("conflict", reason="the target appeared while installing")
        try:
            # Residual window, by design (no locking): an empty directory created at `path`
            # after the lstat above is replaced by this rename on POSIX. Concurrent
            # installs are unsupported.
            os.rename(staged, path)
        except OSError:
            shutil.rmtree(staged, ignore_errors=True)
            return result("conflict", reason="the target appeared while installing")
        return decided
    if decided.outcome != "updated" or owned is None:
        return decided
    staged = _stage(root, skill)
    old = root / f".{skill.name}-old-{secrets.token_hex(4)}"
    try:
        # Re-check immediately before the swap; an edit or added file since inspection wins.
        if _counterfoil_owned(path, skill.name) != owned:
            shutil.rmtree(staged, ignore_errors=True)
            return result("locally-modified", None, "the skill changed while updating")
        # Residual window, by design (no locking): a file written between the re-check and
        # this rename is caught by the ownership check on `old` below, so it is kept; a
        # directory swapped in at `path` in that instant is not detected. Concurrent
        # installs are unsupported.
        os.rename(path, old)
        try:
            os.rename(staged, path)
        except OSError:
            os.rename(old, path)
            raise
        # The new copy is in place. `old` is deleted only while it is still exactly what
        # the re-check saw; anything added since is the user's and stays where it is.
        if _counterfoil_owned(old, skill.name) != owned:
            return result(
                "updated",
                skill.sha256,
                f"previous copy kept at {old}: it changed during the update",
            )
        try:
            shutil.rmtree(old)
        except OSError as exc:
            return result("updated", skill.sha256, f"previous copy could not be removed: {exc}")
    finally:
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)
    return decided


def _sweep_safe_root(skill: BuiltinSkill, target: SkillTarget) -> None:
    """Sweep leftovers whenever the skills root is a real directory, whatever is planned."""
    root = target.root
    if root is None or root.is_symlink() or not root.is_dir():
        return
    if os.path.realpath(root) != os.path.abspath(root):
        return  # a symlinked component; never sweep through it
    _sweep(root, skill.name)


def install_skill(
    skill: BuiltinSkill, targets: Iterable[SkillTarget]
) -> tuple[SkillInstall, ...]:
    """One outcome per target; a per-target problem never raises."""
    results = []
    for target in targets:
        try:
            _sweep_safe_root(skill, target)
        except Exception as exc:  # noqa: BLE001 - one target's failure must not stop the rest
            results.append(_error(skill, target, exc))
            continue
        planned = plan_skill(skill, target)
        if planned.outcome not in WRITE_OUTCOMES:
            results.append(planned)
            continue
        try:
            results.append(_place(skill, target))
        except Exception as exc:  # noqa: BLE001 - one target's failure must not stop the rest
            results.append(_error(skill, target, exc))
    return tuple(results)


def record_skill_installs(receipt_path: Path, installs: list[dict[str, Any]]) -> None:
    """Rewrite the app receipt atomically with each provider's skill outcome."""
    receipt = json.loads(receipt_path.read_text())
    receipt["skill_installs"] = installs
    fd, temporary = tempfile.mkstemp(prefix=".receipt-", dir=receipt_path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(receipt, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, receipt_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def place_skills(
    receipt_path: Path, targets: Iterable[SkillTarget] | None = None
) -> tuple[tuple[SkillInstall, ...], str | None]:
    """Place the skill and record it in the receipt; never raises, warns instead."""
    try:
        resolved = skill_targets() if targets is None else tuple(targets)
        results = install_skill(load_builtin_skill(SKILL_NAME), resolved)
    except Exception as exc:  # noqa: BLE001 - the app install already succeeded
        return (), f"skills were not placed: {type(exc).__name__}: {exc}"[:300]
    try:
        record_skill_installs(receipt_path, [r.to_json() for r in results])
    except Exception as exc:  # noqa: BLE001
        return results, f"skill receipt was not updated: {type(exc).__name__}: {exc}"[:300]
    return results, None


def summary_lines(installs: list[dict[str, Any]] | None) -> list[str]:
    """One human line per provider for the installer's output."""
    if installs is None:
        return ["skills: not placed (--no-skills)"]
    lines = []
    for item in installs:
        head = f"skill {item['provider']}: {item['outcome']}"
        if item["outcome"] in ("conflict", "locally-modified"):
            lines.append(f"{head} {item['path']} ({item['reason']}); {HINT}")
        elif item["path"] is None or item["outcome"] == "error":
            lines.append(f"{head} ({item['reason']})")
        elif item["outcome"] == "updated" and item.get("reason"):
            lines.append(f"{head} {item['path']} ({item['reason']})")
        else:
            lines.append(f"{head} {item['path']}")
    return lines
