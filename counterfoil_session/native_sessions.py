"""Read-only finder for native provider sessions that belong to one Counterfoil project.

Only identity fields and title lines are parsed from bounded head and tail reads;
message bodies are never parsed or emitted. Each session states how strongly it is
tied to the project, and nothing here binds a worker by itself.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from .observer import _encoded, _safe_path, _safe_text
from .owner_config import same_scope_directory
from .project_scope import declared_internal_content_scopes
from .repo_fingerprint import RepositoryFingerprint, fingerprint_key, repository_fingerprint

Provider = Literal["claude", "codex"]
Confidence = Literal["authoritative", "corroborated", "heuristic", "unresolved"]
MAX_FILES = 300
HEAD_BYTES = 64 * 1024
TAIL_BYTES = 256 * 1024
TITLE_LIMIT = 120
RECENT_SECONDS = 600
CONFIDENCE_RANK = {"authoritative": 0, "corroborated": 1, "heuristic": 2, "unresolved": 3}
_SINCE = re.compile(r"^([1-9][0-9]{0,4})([mhd])$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class SessionSource:
    provider: Provider
    roots: Callable[[Path], tuple[Path, ...]]
    file_glob: str
    verification: Literal["documented", "observed"]


@dataclass(frozen=True)
class NativeSession:
    provider: Provider
    session_id: str | None
    path: Path
    cwd: str | None
    cwd_evidence: Literal["log-cwd", "folder-name", "none"]
    confidence: Confidence
    match: Literal["exact", "worktree", "same-remote", "folder-name", "none"]
    title: str | None
    title_source: Literal["custom", "ai"] | None
    updated_at: str
    size_bytes: int
    git_branch: str | None
    workspace: RepositoryFingerprint | None

    def to_json(self) -> dict[str, Any]:
        value = asdict(self)
        value["path"] = str(self.path)
        return value


@dataclass(frozen=True)
class Omissions:
    unreadable: int = 0
    capped: int = 0
    unsafe: int = 0
    unresolved: int = 0


@dataclass(frozen=True)
class FindResult:
    sessions: tuple[NativeSession, ...]
    omissions: Omissions
    warnings: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "sessions": [session.to_json() for session in self.sessions],
            "omissions": asdict(self.omissions),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class SelfIdentity:
    provider: Provider
    session_id: str
    identity_source: Literal["provider-environment", "unique-recent-session"]
    match_confidence: Confidence | None
    log_path: Path | None
    workspace: RepositoryFingerprint | None


class AmbiguousIdentity(ValueError):
    """Refusal to guess a worker identity; carries the sessions an operator can choose."""

    def __init__(self, message: str, candidates: tuple[NativeSession, ...]) -> None:
        super().__init__(message)
        self.candidates = candidates


def _deduplicated(paths: Iterable[Path]) -> tuple[Path, ...]:
    seen: dict[Path, Path] = {}
    for path in paths:
        seen.setdefault(path.resolve(), path)
    return tuple(seen.values())


def _claude_roots(project: Path) -> tuple[Path, ...]:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(configured).expanduser() if configured else Path.home() / ".claude"
    return (base / "projects",)


def _codex_roots(project: Path) -> tuple[Path, ...]:
    roots: list[Path] = []
    configured = os.environ.get("CODEX_HOME")
    if configured:
        home = Path(configured).expanduser()
        roots.append((home if home.is_absolute() else project / home) / "sessions")
    roots.append(Path.home() / ".codex" / "sessions")
    return _deduplicated(roots)


SOURCES: tuple[SessionSource, ...] = (
    SessionSource("claude", _claude_roots, "*/*.jsonl", "observed"),
    SessionSource(
        "codex",
        _codex_roots,
        "[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]/rollout-*.jsonl",
        "observed",
    ),
)


def parse_since(value: str, *, now: datetime | None = None) -> datetime:
    """`30m`, `12h` or `7d` before now."""
    match = _SINCE.match(value or "")
    if match is None:
        raise ValueError("--since takes a positive count with m, h or d, such as 7d")
    amount, unit = int(match[1]), match[2]
    delta = {"m": timedelta(minutes=amount), "h": timedelta(hours=amount)}.get(
        unit, timedelta(days=amount)
    )
    return (now or datetime.now(UTC)) - delta


def printable(value: str) -> str:
    """`value` without C0/C1 control characters, so a log cannot steer a terminal."""
    return _CONTROL.sub("", value)


def _string(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 4096 and "\x00" not in value:
        try:
            value.encode("utf-8")  # a lone surrogate cannot be printed or serialized
        except UnicodeEncodeError:
            return None
        return value
    return None


def _json_rows(data: bytes) -> list[dict[str, Any]]:
    rows = []
    for raw in data.split(b"\n"):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _head(path: Path) -> list[dict[str, Any]]:
    with path.open("rb") as handle:
        data = handle.read(HEAD_BYTES)
    if len(data) == HEAD_BYTES:
        data = data[: data.rfind(b"\n") + 1]  # a cut line is dropped, not parsed
    return _json_rows(data)


def _claude_title(path: Path, size: int) -> tuple[str | None, Literal["custom", "ai"] | None]:
    start = max(0, size - TAIL_BYTES)
    with path.open("rb") as handle:
        handle.seek(start)
        data = handle.read(TAIL_BYTES)
    if start:
        data = data[data.find(b"\n") + 1 :]
    custom = ai = None
    for raw in data.split(b"\n"):
        if b"-title" not in raw:  # skip message lines without parsing them
            continue
        for row in _json_rows(raw):
            if row.get("type") == "custom-title":
                custom = _string(row.get("customTitle")) or custom
            elif row.get("type") == "ai-title":
                ai = _string(row.get("aiTitle")) or ai
    chosen, source = (custom, "custom") if custom else (ai, "ai") if ai else (None, None)
    if chosen is None:
        return None, None
    return printable(_safe_text(chosen, TITLE_LIMIT - 1))[:TITLE_LIMIT], source


def _exact_logs(root: Path, name: str) -> Iterable[Path]:
    """Yield every ``<child>/<name>`` under ``root`` that exists, dangling symlinks included.

    ``Path.glob`` with a literal last component follows symlinks before Python 3.13, so it
    silently skips a dangling one; the exact lookup must still see it to refuse it as unsafe.
    """
    try:
        children = sorted(root.iterdir())
    except OSError:
        return
    for child in children:
        candidate = child / name
        if os.path.lexists(candidate):
            yield candidate


def _candidates(
    source: SessionSource,
    project: Path,
    since: datetime | None,
    counts: Counter[str],
    *,
    exact_session_id: str | None = None,
) -> list[tuple[Path, os.stat_result]]:
    found: dict[Path, tuple[Path, os.stat_result]] = {}
    roots: dict[Path, None] = {}
    for configured in source.roots(project):
        try:
            roots.setdefault(configured.resolve(), None)  # a symlinked home is one root
        except (OSError, RuntimeError):
            counts["unreadable"] += 1
    for root in roots:
        if not root.is_dir():
            continue  # a missing provider root is not an error
        if not _safe_path(root):
            counts["unsafe"] += 1
            continue
        paths = (
            _exact_logs(root, f"{exact_session_id}.jsonl")
            if exact_session_id
            else root.glob(source.file_glob)
        )
        for path in paths:
            try:
                info = path.lstat()
            except OSError:
                counts["unreadable"] += 1
                continue
            if since is not None and info.st_mtime < since.timestamp():
                continue
            if not stat.S_ISREG(info.st_mode):
                counts["unsafe"] += 1  # a FIFO, device or symlink is never opened
                continue
            found.setdefault(path, (path, info))
    ordered = sorted(found.values(), key=lambda item: item[1].st_mtime, reverse=True)
    if exact_session_id is not None:
        return ordered[:2]  # Two matches suffice to refuse an ambiguous exact ID.
    counts["capped"] += max(0, len(ordered) - MAX_FILES)
    return ordered[:MAX_FILES]


def _identity(
    provider: str, path: Path, rows: list[dict[str, Any]]
) -> tuple[str | None, str | None, str | None]:
    """(session_id, cwd, git_branch) from identity fields only."""
    if provider == "codex":
        first = rows[0] if rows else {}
        payload = first.get("payload") if first.get("type") == "session_meta" else None
        if not isinstance(payload, dict):
            return None, None, None
        return _string(payload.get("id")), _string(payload.get("cwd")), None
    cwd = branch = None
    for row in rows:
        cwd = cwd or _string(row.get("cwd"))
        branch = branch or _string(row.get("gitBranch"))
        if cwd and branch:
            break
    return path.stem, cwd, branch  # a Claude log is named by its own session ID


def _same_project_cwd(project: Path, recorded: Path, internal_scopes: tuple[str, ...]) -> bool:
    """A descendant is exact only when no separate owner intervenes."""
    if recorded == project:
        return True
    if project not in recorded.parents:
        return False
    relative = str(recorded.relative_to(project))
    if any(same_scope_directory(project, relative, scope) for scope in internal_scopes):
        return False
    for directory in (recorded, *recorded.parents):
        if directory == project:
            return True
        if any(
            (directory / marker).exists() or (directory / marker).is_symlink()
            for marker in (".git", ".counterfoil/project.json")
        ):
            return False
    return False


def _find_sessions(
    project: Path,
    *,
    providers: Iterable[str] | None = None,
    since: datetime | None = None,
    include_unresolved: bool = False,
    state_dir: Path,
    _exact_session_id: str | None = None,
) -> FindResult:
    """Every native session tied to this project, newest first, with its confidence."""
    project = Path(project).expanduser().resolve()
    known = {source.provider for source in SOURCES}
    wanted = set(providers) if providers is not None else known
    if wanted - known:
        raise ValueError(f"Unknown provider: {', '.join(sorted(wanted - known))}")
    counts: Counter[str] = Counter()
    warnings: list[str] = []
    try:
        key: bytes | None = fingerprint_key(state_dir)
    except (ValueError, OSError) as exc:
        key = None
        warnings.append(f"Repository fingerprints disabled: {exc}")
    cache: dict[Path, RepositoryFingerprint | None] = {}

    def workspace_of(path: Path) -> RepositoryFingerprint | None:
        if path not in cache:
            cache[path] = repository_fingerprint(path, key) if path.is_dir() else None
        return cache[path]

    own = workspace_of(project)
    internal_scopes = (
        declared_internal_content_scopes(project)
        if (project / ".counterfoil/projects").exists()
        else ()
    )
    encoded = _encoded(project)
    found: list[tuple[float, NativeSession]] = []
    for source in SOURCES:
        if source.provider not in wanted:
            continue
        for path, info in _candidates(
            source, project, since, counts, exact_session_id=_exact_session_id
        ):
            if not _safe_path(path):
                counts["unsafe"] += 1
                continue
            try:
                session_id, cwd, branch = _identity(source.provider, path, _head(path))
                title, title_source = (
                    _claude_title(path, info.st_size)
                    if source.provider == "claude"
                    else (None, None)
                )
            except OSError:
                counts["unreadable"] += 1
                continue
            try:
                recorded = Path(cwd) if cwd and Path(cwd).is_absolute() else None
                workspace = None
                if recorded is not None:
                    resolved = recorded.resolve()
                    workspace = workspace_of(resolved)
                    evidence = "log-cwd"
                    if _same_project_cwd(project, resolved, internal_scopes):
                        confidence, match = "authoritative", "exact"
                    elif own and workspace and workspace.common_dir == own.common_dir:
                        confidence, match = "corroborated", "worktree"
                    elif (
                        own
                        and workspace
                        and own.fingerprint
                        and workspace.fingerprint == own.fingerprint
                    ):
                        confidence, match = "corroborated", "same-remote"
                    else:
                        confidence, match = "unresolved", "none"
                elif source.provider == "claude" and path.parent.name == encoded:
                    evidence, confidence, match = "folder-name", "heuristic", "folder-name"
                else:
                    evidence, confidence, match = "none", "unresolved", "none"
            except (ValueError, RuntimeError, OSError):
                counts["unreadable"] += 1
                continue
            if confidence == "unresolved":
                counts["unresolved"] += 1
                if not include_unresolved:
                    continue
            found.append(
                (
                    info.st_mtime,
                    NativeSession(
                        provider=source.provider,
                        session_id=session_id,
                        path=path,
                        cwd=cwd,
                        cwd_evidence=evidence,
                        confidence=confidence,
                        match=match,
                        title=title,
                        title_source=title_source,
                        updated_at=datetime.fromtimestamp(info.st_mtime, UTC).isoformat(
                            timespec="seconds"
                        ),
                        size_bytes=info.st_size,
                        git_branch=branch,
                        workspace=workspace,
                    ),
                )
            )
    found.sort(key=lambda item: item[0], reverse=True)
    return FindResult(
        sessions=tuple(session for _, session in found),
        omissions=Omissions(
            unreadable=counts["unreadable"],
            capped=counts["capped"],
            unsafe=counts["unsafe"],
            unresolved=counts["unresolved"],
        ),
        warnings=tuple(warnings),
    )


def find_sessions(
    project: Path,
    *,
    providers: Iterable[str] | None = None,
    since: datetime | None = None,
    include_unresolved: bool = False,
    state_dir: Path,
) -> FindResult:
    """Bounded native discovery; exact declared identity uses its own lookup."""
    return _find_sessions(
        project,
        providers=providers,
        since=since,
        include_unresolved=include_unresolved,
        state_dir=state_dir,
    )


def _refusal_reason(recent: tuple[NativeSession, ...], minutes: int) -> str:
    if len(recent) != 1:
        return (
            f"{len(recent)} sessions were updated in the last {minutes} minutes"
            if recent
            else f"no authoritative session was updated in the last {minutes} minutes"
        )
    only = recent[0]
    if only.confidence != "authoritative":
        return (
            f"the one session updated in the last {minutes} minutes is "
            f"{only.confidence}, not an exact project match"
        )
    return (
        f"the one session updated in the last {minutes} minutes is a Codex session "
        "that did not start at the project root or lacks a session ID"
    )


def resolve_self_identity(
    project: Path,
    *,
    state_dir: Path,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
    provider: str | None = None,
) -> SelfIdentity:
    """The calling worker's own session, or a refusal listing candidates; never a guess.

    An ID the provider exported binds when its log is an exact project match or is not
    written yet. Otherwise the one recent session binds only when nothing else was
    recently active for the project, it is authoritative and, for Codex, it started at
    the project root (a rollout binds only when its header cwd equals the project).
    """
    environ = os.environ if environ is None else environ
    now = now or datetime.now(UTC)
    project = Path(project).expanduser().resolve()
    declared = (environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if declared:
        if provider not in (None, "claude"):
            raise ValueError(
                f"--provider {provider} contradicts CLAUDE_CODE_SESSION_ID, "
                "which names a claude session"
            )
        if re.fullmatch(r"[A-Za-z0-9_-]{1,200}", declared) is None:
            raise ValueError("CLAUDE_CODE_SESSION_ID is not a safe bounded session ID")
        result = _find_sessions(
            project,
            providers=("claude",),
            include_unresolved=True,
            state_dir=state_dir,
            _exact_session_id=declared,
        )
        if result.omissions.unsafe or result.omissions.unreadable or len(result.sessions) > 1:
            raise AmbiguousIdentity(
                "CLAUDE_CODE_SESSION_ID exact log lookup is unsafe, unreadable or ambiguous; "
                "name it with --provider-session-id",
                result.sessions,
            )
        match = result.sessions[0] if result.sessions else None
        if match is not None and match.confidence != "authoritative":
            raise AmbiguousIdentity(
                f"CLAUDE_CODE_SESSION_ID names a session whose log is {match.confidence} "
                "for this project, not an exact match; name it with --provider-session-id",
                (match,),
            )
        return SelfIdentity(
            "claude",
            declared,
            "provider-environment",
            match.confidence if match else None,
            match.path if match else None,
            match.workspace if match else _cwd_workspace(state_dir),
        )
    result = find_sessions(
        project, providers=(provider,) if provider else None, state_dir=state_dir
    )
    recent = tuple(
        s
        for s in result.sessions
        if now - datetime.fromisoformat(s.updated_at) <= timedelta(seconds=RECENT_SECONDS)
    )
    if len(recent) == 1:
        (only,) = recent
        starts_at_root = only.provider != "codex" or (
            only.cwd is not None and Path(only.cwd).resolve() == project
        )
        if only.confidence == "authoritative" and only.session_id and starts_at_root:
            return SelfIdentity(
                only.provider,
                only.session_id,
                "unique-recent-session",
                "authoritative",
                only.path,
                only.workspace,
            )
    minutes = RECENT_SECONDS // 60
    raise AmbiguousIdentity(
        "Cannot identify this worker: "
        f"{_refusal_reason(recent, minutes)}; name it with --provider-session-id",
        recent or result.sessions[:10],
    )


def _cwd_workspace(state_dir: Path) -> RepositoryFingerprint | None:
    try:
        key: bytes | None = fingerprint_key(state_dir)
    except (ValueError, OSError):
        key = None
    return repository_fingerprint(Path.cwd(), key)
