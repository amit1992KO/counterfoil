"""Read-only, typed workspace projection from explicit local ownership."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import stat
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from .git_workspace import GitRepositoryIdentity, git_bytes, inspect_git_identity
from .loadouts import (
    MAX_AGGREGATE_BYTES,
    MAX_SOURCE_BYTES,
    _definitions,
    _exact_file,
    _main_scope_guard,
    _selected_sources,
)
from .primitives import IDENTIFIER, PrimitiveStore
from .project import (
    MAX_MANIFEST_BYTES,
    load_project,
    read_json,
    require_work_session_policy,
    safe_path,
    validate_manifest,
)
from .project_scope import _MAX_PROJECTS, ProjectRef, _read_internal, _validate_internal
from .replica import _read_identity
from .work_session import WorkSessionState, WorkSessionView, valid_work_session_id
from .work_session_store import WorkSessionStore
from .workspace_registry import _identity_row, _state_path, read_registry

Availability = Literal["available", "degraded", "unavailable", "unknown"]
_BUCKETS = (
    "starting",
    "active",
    "finishing",
    "blocked",
    "finished",
    "abandoned",
    "recovery-required",
)


@dataclass(frozen=True)
class WorkspaceProjectKey:
    repository_id: str
    project_id: str
    replica_id: str | None
    checkout_id: str


@dataclass(frozen=True)
class WorkspaceReason:
    code: str
    detail: str = ""


@dataclass(frozen=True)
class WorkspaceProjectStatus:
    key: WorkspaceProjectKey
    kind: Literal["main", "internal"]
    slug: str | None
    display_label: str
    availability: Availability
    reasons: tuple[WorkspaceReason, ...]
    database_state: str
    last_revision: str | None
    last_updated_at: str | None
    last_revision_replica_id: str | None
    lifecycle_counts: tuple[tuple[str, int], ...]
    lifecycle_by_replica: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]
    declaration_state: str
    default_loadout_state: str
    provider_health: Literal["unknown"] = "unknown"
    external_health: Literal["unknown"] = "unknown"


@dataclass(frozen=True)
class WorkspaceRepositoryStatus:
    repository_id: str
    path: Path
    display_label: str
    availability: Availability
    reasons: tuple[WorkspaceReason, ...]
    projects: tuple[WorkspaceProjectStatus, ...]


@dataclass(frozen=True)
class WorkspaceView:
    repositories: tuple[WorkspaceRepositoryStatus, ...]
    reasons: tuple[WorkspaceReason, ...] = ()

    @property
    def repository_paths(self) -> tuple[Path, ...]:
        return tuple(repository.path for repository in self.repositories)

    @property
    def projects(self) -> tuple[WorkspaceProjectStatus, ...]:
        return tuple(
            project for repository in self.repositories for project in repository.projects
        )

    def project(self, key: WorkspaceProjectKey | str) -> WorkspaceProjectStatus:
        matches = [
            project
            for project in self.projects
            if project.key == key or (isinstance(key, str) and project.key.project_id == key)
        ]
        if len(matches) != 1:
            raise ValueError("Workspace project identity is missing or ambiguous")
        return matches[0]


def _availability(reasons: tuple[WorkspaceReason, ...]) -> Availability:
    codes = {reason.code for reason in reasons}
    if codes & {
        "repository-unavailable",
        "repository-identity-changed",
        "declaration-invalid",
        "database-invalid",
        "replica-invalid",
    }:
        return "unavailable"
    if codes:
        return "degraded"
    return "available"


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Durable timestamp lacks timezone")
    return parsed


def _checkout_id(identity: GitRepositoryIdentity) -> str:
    fields = f"{identity.path}\x00{identity.device}\x00{identity.inode}"
    return hashlib.sha256(fields.encode("utf-8")).hexdigest()


def _database_status(path: Path, project_id: str) -> tuple[str, str | None, str | None]:
    if path.is_symlink():
        return "invalid", None, None
    if not path.exists():
        return "not-created", None, None
    try:
        metadata = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Database path is not a regular file")
        wal = Path(f"{path}-wal")
        if wal.exists() or wal.is_symlink():
            return "wal-unobserved", None, None
        # Immutable SQLite opens no WAL/SHM sidecars. A live WAL is reported
        # as unobserved rather than silently reading an older main DB image.
        uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as database:
            database.row_factory = sqlite3.Row
            PrimitiveStore(path, project_id)._identity(database)
            row = database.execute(
                "SELECT id, revision, created_at FROM records "
                "ORDER BY created_at DESC, id DESC, revision DESC LIMIT 1"
            ).fetchone()
        if wal.exists() or wal.is_symlink():
            return "wal-unobserved", None, None
        after = path.stat(follow_symlinks=False)
        if (metadata.st_dev, metadata.st_ino) != (after.st_dev, after.st_ino):
            raise ValueError("Database identity changed during status read")
        if row is None:
            return "valid", None, None
        record_id, revision, at = row
        if (
            type(record_id) is not str
            or type(revision) is not int
            or revision < 1
            or type(at) is not str
        ):
            raise ValueError("Invalid durable record revision")
        _timestamp(at)
        return "valid", f"record:{record_id}:{revision}", at
    except (OSError, ValueError, sqlite3.DatabaseError):
        return "invalid", None, None


def _replica(repository: Path, private_root: Path, project_id: str) -> tuple[str | None, bool]:
    path = private_root / "replica.json"
    if path.is_symlink():
        return None, False
    if not path.exists():
        return None, True
    try:
        identity = _read_identity(path, project_id)
        metadata = repository.stat(follow_symlinks=False)
        if (identity.device, identity.inode) != (metadata.st_dev, metadata.st_ino):
            raise ValueError("Copied replica identity")
        return identity.replica_id, True
    except (OSError, ValueError):
        return None, False


def _private_path_safe(repository: Path, private_root: Path) -> bool:
    relative = private_root.relative_to(repository)
    current = repository
    for part in relative.parts:
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            return True
        if not stat.S_ISDIR(metadata.st_mode):
            return False
    return True


def _bucket(view: WorkSessionView) -> str:
    if view.recovery_required:
        return "recovery-required"
    if view.blocker:
        return "blocked"
    if view.state in {WorkSessionState.PLANNED, WorkSessionState.PROVISIONING}:
        return "starting"
    if view.state in {
        WorkSessionState.ACTIVE,
        WorkSessionState.QUIESCING,
        WorkSessionState.READY,
    }:
        return "active"
    if view.state in {
        WorkSessionState.INTEGRATING,
        WorkSessionState.CANDIDATE_READY,
        WorkSessionState.PUBLISHING,
        WorkSessionState.INTEGRATED_LOCAL,
    }:
        return "finishing"
    if view.state is WorkSessionState.FINISHED:
        return "finished"
    return "abandoned"


def _session_repository(view: WorkSessionView) -> GitRepositoryIdentity | None:
    source = next((event for event in view.events if event.kind == "provision-intent"), None)
    if source is not None:
        try:
            snapshot = source.payload["plan"]["repository"]
            return GitRepositoryIdentity(
                Path(snapshot["project_path"]),
                snapshot["project_device"],
                snapshot["project_inode"],
                Path(snapshot["common_dir"]),
                snapshot["common_device"],
                snapshot["common_inode"],
            )
        except (KeyError, TypeError, ValueError):
            return None
    try:
        return inspect_git_identity(Path(view.identity.project_path))
    except (OSError, ValueError):
        return None


def _sessions(
    state_root: Path,
    selected_repository: Path | None = None,
) -> tuple[tuple[tuple[WorkSessionView, GitRepositoryIdentity], ...], int, int]:
    journal = state_root / "work-sessions"
    if not journal.exists() and not journal.is_symlink():
        return (), 0, 0
    try:
        journal_fd = os.open(journal, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise ValueError("Invalid work-session journal") from exc
    try:
        mode = os.fstat(journal_fd).st_mode
        if not stat.S_ISDIR(mode) or mode & 0o077:
            raise ValueError("Invalid work-session journal")
        names = [name for name in os.listdir(journal_fd) if valid_work_session_id(name)]
    finally:
        os.close(journal_fd)
    if len(names) > 4096:
        raise ValueError("Invalid work-session journal")
    store = WorkSessionStore(state_root)
    views = []
    invalid = 0
    unattributed = 0
    for name in sorted(names):
        try:
            if not (journal / name / "events" / "00000001.json").exists():
                continue
            view = store.read(name)
            if selected_repository is not None:
                source = next(
                    (event for event in view.events if event.kind == "provision-intent"), None
                )
                try:
                    path = (
                        source.payload["plan"]["repository"]["project_path"]
                        if source is not None
                        else view.identity.project_path
                    )
                except (KeyError, TypeError):
                    unattributed += 1
                    continue
                if path != str(selected_repository):
                    continue
            identity = _session_repository(view)
            if identity is not None:
                views.append((view, identity))
            else:
                unattributed += 1
        except (OSError, ValueError):
            invalid += 1
    return tuple(views), invalid, unattributed


def _session_replica(view: WorkSessionView) -> str:
    active = next((event for event in view.events if event.kind == "active"), None)
    if active is None:
        return "unknown"
    try:
        replica_id = active.payload["receipt"]["replica_id"]
        if (
            type(replica_id) is str
            and len(replica_id) == 36
            and str(uuid.UUID(replica_id)) == replica_id
        ):
            return replica_id
    except (KeyError, TypeError, ValueError):
        pass
    return "unknown"


def _exact_declaration_bytes(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 500_000:
            raise ValueError("Invalid internal project declaration")
        return os.read(descriptor, 500_001)
    finally:
        os.close(descriptor)


def _default_loadout_status(
    repository: Path,
    manifest: dict,
    kind: Literal["main", "internal"],
) -> tuple[str, WorkspaceReason | None]:
    """Check the selected default with the launch resolver's source reader."""
    if kind == "main" and "default_loadout_id" not in manifest:
        return "virtual-default", None
    default_id = manifest.get("default_loadout_id")
    if not isinstance(default_id, str):
        return "unconfigured", WorkspaceReason("default-loadout-unavailable")
    try:
        scopes = tuple(manifest["content_scope"]) if kind == "internal" else ()
        packages, loadouts, validated_default = _definitions(
            repository, manifest, kind=kind, content_scope=scopes
        )
        if validated_default != default_id:
            raise ValueError("Default loadout changed")
        sources = _selected_sources(packages, loadouts[default_id].package_ids)
        if kind == "main":
            _main_scope_guard(
                ProjectRef(
                    repository=repository,
                    project_id=manifest["project_id"],
                    kind="main",
                    slug=None,
                    declaration_path=repository / ".counterfoil/project.json",
                    method_path=repository / manifest["guide_file"],
                    content_scope=(),
                    replica_id=None,
                    private_state_root=repository / ".counterfoil/state",
                ),
                sources,
            )
        required_bytes = 0
        optional_bytes = 0
        optional_missing = False
        for source in sources:
            try:
                file = _exact_file(repository, source.path, MAX_SOURCE_BYTES)
            except (OSError, ValueError):
                reason = (
                    "required-context-unavailable"
                    if source.required
                    else "optional-context-invalid"
                )
                return "unavailable", WorkspaceReason(reason)
            if file is None:
                if source.required:
                    return "unavailable", WorkspaceReason("required-context-unavailable")
                optional_missing = True
                continue
            if source.transport == "supplied":
                if source.required:
                    required_bytes += len(file[0])
                else:
                    optional_bytes += len(file[0])
        if required_bytes > MAX_AGGREGATE_BYTES:
            return "unavailable", WorkspaceReason("required-context-budget")
        if optional_missing or required_bytes + optional_bytes > MAX_AGGREGATE_BYTES:
            return "degraded", WorkspaceReason("optional-context-omitted")
        return "available", None
    except (OSError, ValueError, KeyError, TypeError):
        return "unavailable", WorkspaceReason("default-loadout-unavailable")


@dataclass(frozen=True)
class _CommittedTreePath:
    """Read-only Path surface for validating one pinned integration commit."""

    repository: Path
    commit: str
    parts: tuple[str, ...] = ()

    def __truediv__(self, part: str) -> _CommittedTreePath:
        return _CommittedTreePath(self.repository, self.commit, (*self.parts, part))

    def _entry(self) -> tuple[str, str] | None:
        if not self.parts:
            return "040000", self.commit
        relative = "/".join(self.parts)
        encoded = relative.encode("utf-8")
        if len(encoded) > 1024:
            raise ValueError("Committed tree path exceeds bound")
        rows = git_bytes(
            self.repository,
            "--literal-pathspecs",
            "ls-tree",
            "-z",
            self.commit,
            "--",
            relative,
            max_output=len(encoded) + 128,
        ).split(b"\0")
        if len(rows) != 2 or not rows[0]:
            return None
        try:
            header, path = rows[0].split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split(" ")
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Invalid committed tree entry") from exc
        if (
            path != encoded
            or (mode, kind)
            not in {
                ("040000", "tree"),
                ("100644", "blob"),
                ("100755", "blob"),
                ("120000", "blob"),
            }
            or len(oid) not in (40, 64)
            or any(character not in "0123456789abcdef" for character in oid)
        ):
            raise ValueError("Invalid committed tree entry")
        return mode, oid

    def resolve(self) -> _CommittedTreePath:
        return self

    def is_relative_to(self, other: _CommittedTreePath) -> bool:
        return (
            self.repository == other.repository
            and self.commit == other.commit
            and self.parts[: len(other.parts)] == other.parts
        )

    def is_symlink(self) -> bool:
        entry = self._entry()
        return entry is not None and entry[0] == "120000"

    def is_dir(self) -> bool:
        entry = self._entry()
        return entry is not None and entry[0] == "040000"

    def is_file(self) -> bool:
        entry = self._entry()
        return entry is not None and entry[0] in {"100644", "100755"}

    def exists(self) -> bool:
        entry = self._entry()
        return entry is not None and entry[0] != "120000"

    @property
    def suffix(self) -> str:
        return Path(self.parts[-1]).suffix if self.parts else ""

    def stat(self) -> os.stat_result:
        entry = self._entry()
        if entry is None or entry[0] not in {"100644", "100755"}:
            raise ValueError("Committed path is not a regular file")
        raw = git_bytes(self.repository, "cat-file", "-s", entry[1], max_output=32)
        try:
            size = int(raw)
        except ValueError as exc:
            raise ValueError("Invalid committed blob size") from exc
        return os.stat_result((0, 0, 0, 0, 0, 0, size, 0, 0, 0))

    def open(self, mode: str = "rb") -> io.BytesIO:
        entry = self._entry()
        if mode != "rb" or entry is None or entry[0] not in {"100644", "100755"}:
            raise ValueError("Committed path is not a regular file")
        return io.BytesIO(
            git_bytes(self.repository, "cat-file", "blob", entry[1], max_output=16_001)
        )


def _authoritative_integration_ref(
    repository: Path, main: dict | None
) -> tuple[str | None, str]:
    """Use only a committed root policy agreed by its integration tree."""
    if main is None:
        return None, "policy-required"
    try:
        policy = require_work_session_policy(main)
    except ValueError:
        return None, "policy-required"
    try:
        working = _exact_file(repository, ".counterfoil/project.json", MAX_MANIFEST_BYTES)
        committed = git_bytes(
            repository,
            "show",
            "HEAD:.counterfoil/project.json",
            allow_failure=True,
            max_output=MAX_MANIFEST_BYTES + 1,
        )
        if working is None or not committed or working[0] != committed:
            return None, "policy-uncommitted"
        commit = (
            git_bytes(
                repository,
                "rev-parse",
                "--verify",
                f"{policy.integration_ref}^{{commit}}",
                allow_failure=True,
                max_output=70,
            )
            .strip()
            .decode("ascii")
        )
        if len(commit) not in (40, 64) or any(
            character not in "0123456789abcdef" for character in commit
        ):
            return None, "policy-unverified"
        tree = _CommittedTreePath(repository, commit)
        if not (tree / ".counterfoil" / "project.json").is_file():
            return None, "policy-unverified"
        integrated = git_bytes(
            repository,
            "show",
            f"{commit}:.counterfoil/project.json",
            allow_failure=True,
            max_output=MAX_MANIFEST_BYTES + 1,
        )
        if not integrated:
            return None, "policy-unverified"

        def unique_fields(pairs: list[tuple[str, object]]) -> dict:
            fields = {}
            for key, item in pairs:
                if key in fields:
                    raise ValueError(f"Duplicate configuration field: {key}")
                fields[key] = item
            return fields

        authority = json.loads(integrated.decode("utf-8"), object_pairs_hook=unique_fields)
        if not isinstance(authority, dict):
            return None, "policy-unverified"
        validate_manifest(tree, authority)
        if (
            authority.get("project_id") != main["project_id"]
            or require_work_session_policy(authority) != policy
        ):
            return None, "policy-unverified"
    except (OSError, ValueError, KeyError, TypeError):
        return None, "policy-unverified"
    return commit, ""


def _project_status(
    repository: Path,
    repository_id: str,
    project_id: str,
    kind: Literal["main", "internal"],
    slug: str | None,
    label: str,
    manifest: dict | None,
    declaration: str,
    sessions: tuple[tuple[WorkSessionView, GitRepositoryIdentity], ...],
    identity: GitRepositoryIdentity,
    integration_ref: str | None,
    integration_issue: str,
) -> WorkspaceProjectStatus:
    reasons = []
    private_root = (
        repository / ".counterfoil/state"
        if kind == "main"
        else repository / ".counterfoil/state/projects" / project_id
    )
    private_safe = _private_path_safe(repository, private_root)
    replica_id, replica_valid = (
        _replica(repository, private_root, project_id)
        if manifest is not None and private_safe
        else (None, private_safe)
    )
    if not replica_valid:
        reasons.append(WorkspaceReason("replica-invalid"))
    if not private_safe:
        reasons.append(WorkspaceReason("database-invalid"))
    if manifest is None:
        reasons.append(WorkspaceReason("declaration-invalid"))
        database_state = "unknown"
        record_revision = None
        record_at = None
        default_state = "unknown"
    else:
        if kind == "internal":
            relative = f".counterfoil/projects/{slug}/project.json"
            if integration_ref is None:
                declaration = "unknown"
                reasons.append(WorkspaceReason(integration_issue))
            else:
                try:
                    committed = git_bytes(
                        repository,
                        "show",
                        f"{integration_ref}:{relative}",
                        allow_failure=True,
                        max_output=500_000,
                    )
                    working = _exact_declaration_bytes(repository / relative)
                except (OSError, ValueError):
                    committed = b""
                    working = b""
                if not committed or committed != working:
                    declaration = "pending-integration"
                    reasons.append(WorkspaceReason("pending-integration"))
        if not private_safe:
            database_state = "invalid"
            record_revision = None
            record_at = None
        elif kind == "main" and "runtime_contract" in manifest:
            database_state = "runtime-v2-unsupported"
            record_revision = None
            record_at = None
            reasons.append(WorkspaceReason("runtime-v2-worktree-unsupported"))
        else:
            path = private_root / "work.db"
            if kind == "main" and manifest.get("database") != ".counterfoil/state/work.db":
                path = safe_path(repository, manifest["database"])
            database_state, record_revision, record_at = _database_status(path, project_id)
            if database_state == "invalid":
                reasons.append(WorkspaceReason("database-invalid"))
            elif database_state == "wal-unobserved":
                reasons.append(WorkspaceReason("database-wal-unobserved"))
        default_state, default_reason = _default_loadout_status(repository, manifest, kind)
        if default_reason is not None:
            reasons.append(default_reason)
    counts = {bucket: 0 for bucket in _BUCKETS}
    by_replica: dict[str, dict[str, int]] = {}
    latest = []
    if record_at is not None and record_revision is not None:
        latest.append(
            (_timestamp(record_at), record_revision, record_at, replica_id or "unknown")
        )
    for view, source_identity in sessions:
        if (
            manifest is None
            or view.identity.project_id != project_id
            or source_identity.common_dir != identity.common_dir
            or source_identity.path != identity.path
            or (source_identity.device, source_identity.inode)
            != (identity.device, identity.inode)
            or (source_identity.common_device, source_identity.common_inode)
            != (identity.common_device, identity.common_inode)
        ):
            continue
        bucket = _bucket(view)
        counts[bucket] += 1
        contributor = by_replica.setdefault(
            _session_replica(view), {group: 0 for group in _BUCKETS}
        )
        contributor[bucket] += 1
        event = view.events[-1]
        latest.append(
            (
                _timestamp(event.at),
                f"event:{view.identity.work_session_id}:{event.revision}",
                event.at,
                _session_replica(view),
            )
        )
    if latest:
        _, last_revision, last_at, last_replica_id = max(latest)
    else:
        last_revision = last_at = None
        last_replica_id = None
    codes = tuple(reasons)
    return WorkspaceProjectStatus(
        WorkspaceProjectKey(repository_id, project_id, replica_id, _checkout_id(identity)),
        kind,
        slug,
        label,
        _availability(codes),
        codes,
        database_state,
        last_revision,
        last_at,
        last_replica_id,
        tuple(counts.items()),
        tuple((name, tuple(values.items())) for name, values in sorted(by_replica.items())),
        declaration,
        default_state,
    )


def _repository_status(
    path: Path,
    pinned: dict | None,
    sessions: tuple[tuple[WorkSessionView, GitRepositoryIdentity], ...],
) -> WorkspaceRepositoryStatus:
    label = path.name
    try:
        identity = inspect_git_identity(path)
    except (OSError, ValueError):
        repository_id = str(pinned["repository_id"]) if pinned else "unknown"
        reason = WorkspaceReason("repository-unavailable")
        return WorkspaceRepositoryStatus(
            repository_id, path, label, "unavailable", (reason,), ()
        )
    row = _identity_row(identity)
    repository_id = str(row["repository_id"])
    if pinned is not None and row != pinned:
        reason = WorkspaceReason("repository-identity-changed")
        return WorkspaceRepositoryStatus(
            str(pinned["repository_id"]), path, label, "unavailable", (reason,), ()
        )
    try:
        main = load_project(path)
    except (OSError, ValueError):
        main = None
    main_id = main["project_id"] if main is not None else "invalid:main"
    if main is None:
        try:
            raw_main = read_json(
                safe_path(path, ".counterfoil/project.json"), MAX_MANIFEST_BYTES
            )
            candidate = raw_main.get("project_id")
            if type(candidate) is str and IDENTIFIER.fullmatch(candidate):
                main_id = candidate
        except (OSError, ValueError):
            pass
    integration_ref, integration_issue = _authoritative_integration_ref(path, main)
    projects = [
        _project_status(
            path,
            repository_id,
            main_id,
            "main",
            None,
            "Main",
            main,
            "valid" if main is not None else "invalid",
            sessions,
            identity,
            integration_ref,
            integration_issue,
        )
    ]
    declarations = path / ".counterfoil/projects"
    if declarations.is_symlink() or (declarations.exists() and not declarations.is_dir()):
        reason = WorkspaceReason("declaration-invalid")
        return WorkspaceRepositoryStatus(
            repository_id, path, label, "degraded", (reason,), tuple(projects)
        )
    if declarations.exists():
        try:
            children = sorted(declarations.iterdir(), key=lambda child: child.name)
        except OSError:
            children = []
            projects[0] = _with_reason(projects[0], "project-list-unavailable")
        if len(children) > _MAX_PROJECTS:
            children = children[:_MAX_PROJECTS]
            projects[0] = _with_reason(projects[0], "project-list-truncated")
        seen_ids = {main_id}
        for child in children:
            if not child.is_dir() and not child.is_symlink():
                continue
            slug = child.name
            manifest = None
            project_id = f"invalid:{slug}"
            project_label = slug
            try:
                if child.is_symlink():
                    raise ValueError("Symlink declaration directory")
                declaration_path = child / "project.json"
                if not declaration_path.exists() and not declaration_path.is_symlink():
                    continue
                raw = _read_internal(declaration_path)
                if isinstance(raw.get("display_name"), str):
                    project_label = raw["display_name"][:160]
                _validate_internal(path, slug, raw)
                project_id = raw["project_id"]
                if project_id in seen_ids:
                    raise ValueError("Duplicate project ID")
                seen_ids.add(project_id)
                manifest = raw
            except (OSError, ValueError):
                pass
            projects.append(
                _project_status(
                    path,
                    repository_id,
                    project_id,
                    "internal",
                    slug,
                    project_label,
                    manifest,
                    "valid" if manifest is not None else "invalid",
                    sessions,
                    identity,
                    integration_ref,
                    integration_issue,
                )
            )
    repository_reasons = (WorkspaceReason("main-declaration-invalid"),) if main is None else ()
    return WorkspaceRepositoryStatus(
        repository_id,
        path,
        label,
        "degraded" if repository_reasons else "available",
        repository_reasons,
        tuple(projects),
    )


def _with_reason(project: WorkspaceProjectStatus, code: str) -> WorkspaceProjectStatus:
    from dataclasses import replace

    reasons = (*project.reasons, WorkspaceReason(code))
    return replace(project, reasons=reasons, availability=_availability(reasons))


def selected_workspace_status(state_root: Path, repository: Path) -> WorkspaceView:
    """Inspect this repository only, without reading or visiting the registry."""
    return workspace_status(state_root, repository, include_registered=False)


def workspace_status(
    state_root: Path, entry_repository: Path | None, *, include_registered: bool = True
) -> WorkspaceView:
    """Project local registered repositories and the current entry without writes."""
    reasons = []
    try:
        root = _state_path(state_root)
    except (OSError, ValueError):
        root = None
        reasons.append(WorkspaceReason("workspace-state-invalid"))
    try:
        rows, row_errors = (
            read_registry(root) if root is not None and include_registered else ((), ())
        )
        reasons.extend(WorkspaceReason(error.split(":", 1)[0], error) for error in row_errors)
    except (OSError, ValueError):
        rows = ()
        reasons.append(WorkspaceReason("registry-invalid"))
    paths: list[tuple[Path, dict | None]] = []
    if entry_repository is not None:
        entry = entry_repository.expanduser().absolute()
        paths.append((entry, None))
    for row in rows:
        path = Path(row["path"])
        if any(existing == path for existing, _ in paths):
            continue
        paths.append((path, row))
    try:
        sessions, invalid, unattributed = (
            _sessions(root, None if include_registered else entry_repository)
            if root is not None
            else ((), 0, 0)
        )
        if invalid:
            reasons.append(WorkspaceReason("work-session-invalid", str(invalid)))
        if unattributed:
            reasons.append(WorkspaceReason("work-session-unattributed", str(unattributed)))
    except (OSError, ValueError):
        sessions = ()
        reasons.append(WorkspaceReason("work-session-journal-invalid"))
    return WorkspaceView(
        tuple(_repository_status(path, pinned, sessions) for path, pinned in paths),
        tuple(reasons),
    )
