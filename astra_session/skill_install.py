"""Place Astra's bundled skill in each provider's native skills directory.

Discovery stays with the provider. Astra places exact bytes it owns, marks them, and
never overwrites a skill it did not write. Placement is not activation: nothing here
shows that a provider loaded or followed the skill.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import stat
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .builtin_skill import BuiltinSkill

MARKER_NAME = ".astra-managed.json"
MARKER_SCHEMA = "astra-managed-skill-v1"
MAX_SKILL_BYTES = 1024 * 1024
HINT = "left in place; remove it or rename it to let Astra install its copy"


@dataclass(frozen=True)
class SkillTarget:
    provider: str
    root: Path | None
    reason: str | None = None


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
    return (
        _target("claude", environ.get("CLAUDE_CONFIG_DIR"), Path.home() / ".claude"),
        _target("codex", environ.get("CODEX_HOME"), Path.home() / ".codex"),
    )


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
    except ValueError:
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
    staged = Path(tempfile.mkdtemp(prefix=f".{skill.name}-", dir=root))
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


def _sweep(root: Path, name: str) -> None:
    """Remove leftovers of an interrupted run, but only ones that carry Astra's marker."""
    for entry in root.iterdir():
        if not entry.name.startswith(f".{name}-"):
            continue
        if entry.is_symlink() or not entry.is_dir() or _marker(entry, name) is None:
            continue
        shutil.rmtree(entry)


def _place(skill: BuiltinSkill, target: SkillTarget) -> SkillInstall:
    assert target.root is not None
    root, provider = target.root, target.provider
    path = root / skill.name

    def result(
        outcome: str, sha256: str | None = None, reason: str | None = None
    ) -> SkillInstall:
        return SkillInstall(provider, str(path), outcome, sha256, reason)

    if root.is_symlink() or (root.exists() and not root.is_dir()):
        return result("conflict", reason=f"{root} is not a plain directory")
    if not root.exists():
        root.mkdir(mode=0o755)
        os.chmod(root, 0o755)  # only a directory this call created; never widen the user's
    _sweep(root, skill.name)
    try:
        info = path.lstat()
    except FileNotFoundError:
        staged = _stage(root, skill)
        try:
            os.rename(staged, path)
        except OSError:
            shutil.rmtree(staged, ignore_errors=True)
            return result("conflict", reason="the target appeared while installing")
        return result("installed", skill.sha256)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return result("conflict", reason="the target is a symlink or not a directory")
    marker = _marker(path, skill.name)
    if marker is None:
        return result("conflict", reason="no Astra marker; this skill is not Astra's")
    current = _digest(path / "SKILL.md")
    if current != marker["sha256"]:
        return result("locally-modified", current, "SKILL.md differs from what Astra wrote")
    if current == skill.sha256:
        return result("unchanged", current)
    staged = _stage(root, skill)
    old = root / f".{skill.name}-old-{secrets.token_hex(4)}"
    try:
        # Re-check immediately before the swap; an edit since inspection wins.
        if _marker(path, skill.name) is None or _digest(path / "SKILL.md") != current:
            shutil.rmtree(staged, ignore_errors=True)
            return result("locally-modified", None, "SKILL.md changed while updating")
        os.rename(path, old)
        try:
            os.rename(staged, path)
        except OSError:
            os.rename(old, path)
            raise
        shutil.rmtree(old)
    finally:
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)
    return result("updated", skill.sha256)


def install_skill(
    skill: BuiltinSkill, targets: Iterable[SkillTarget]
) -> tuple[SkillInstall, ...]:
    """One outcome per target; a per-target problem never raises."""
    results = []
    for target in targets:
        if target.root is None:
            results.append(
                SkillInstall(target.provider, None, "provider-absent", None, target.reason)
            )
            continue
        try:
            results.append(_place(skill, target))
        except OSError as exc:
            results.append(
                SkillInstall(
                    target.provider,
                    str(target.root / skill.name),
                    "error",
                    None,
                    f"{type(exc).__name__}: {exc.strerror or exc}",
                )
            )
    return tuple(results)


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
        else:
            lines.append(f"{head} {item['path']}")
    return lines
