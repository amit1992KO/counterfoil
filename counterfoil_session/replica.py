"""Private checkout-local replica identity.

Creating this identity does not select or create the runtime v2 database. That remains
an explicit migration/adoption operation owned by :mod:`counterfoil_session.runtime_store`.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .project import (
    directory_identity,
    project_identity,
    project_lock,
    safe_path,
    state_directory_lock,
)

_REPLICA_PATH = ".counterfoil/state/replica.json"
_SCHEMA = "counterfoil-replica-v1"
_MAX_IDENTITY_BYTES = 16_384

if TYPE_CHECKING:
    from .project_scope import ProjectRef


@dataclass(frozen=True)
class ReplicaIdentity:
    replica_id: str
    device: int
    inode: int


def _uuid(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid {label}") from exc
    if str(parsed) != value:
        raise ValueError(f"Invalid {label}")
    return value


def _read_identity(path: Path, expected_project_id: str) -> ReplicaIdentity:
    if path.is_symlink():
        raise ValueError("Symlink replica identity refused")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Replica identity must be a regular file")
        if stat.S_IMODE(metadata.st_mode) != 0o600:
            raise ValueError("Replica identity mode must be 0600")
        if metadata.st_size > _MAX_IDENTITY_BYTES:
            raise ValueError("Replica identity is too large")
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            descriptor = -1
            payload = json.load(handle)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Replica identity must be valid UTF-8 JSON") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not isinstance(payload, dict) or set(payload) != {
        "schema",
        "project_id",
        "replica_id",
        "directory",
    }:
        raise ValueError("Replica identity has an invalid shape")
    if payload["schema"] != _SCHEMA:
        raise ValueError("Unsupported replica identity schema")
    if payload["project_id"] != expected_project_id:
        raise ValueError("Replica identity belongs to another project")
    replica_id = _uuid(payload["replica_id"], "replica identity")
    directory = payload["directory"]
    if not isinstance(directory, dict) or set(directory) != {"device", "inode"}:
        raise ValueError("Replica directory identity has an invalid shape")
    device = directory["device"]
    inode = directory["inode"]
    if type(device) is not int or device < 0 or type(inode) is not int or inode < 0:
        raise ValueError("Replica directory identity must contain nonnegative integers")
    return ReplicaIdentity(replica_id=replica_id, device=device, inode=inode)


def _write_identity(path: Path, project_id: str, identity: ReplicaIdentity) -> None:
    payload = {
        "schema": _SCHEMA,
        "project_id": project_id,
        "replica_id": identity.replica_id,
        "directory": {"device": identity.device, "inode": identity.inode},
    }
    encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    descriptor, temporary = tempfile.mkstemp(prefix=".replica-", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if os.path.exists(temporary):
            os.unlink(temporary)


def _project_and_state(project: Path) -> tuple[Path, Path, str, tuple[int, int]]:
    supplied = project.expanduser().absolute()
    before = directory_identity(supplied)
    project = supplied.resolve(strict=True)
    project_id = project_identity(project)
    after = directory_identity(project)
    if before != after:
        raise ValueError("Project directory identity changed during replica access")
    state = safe_path(project, ".counterfoil/state")
    if state.exists():
        state_metadata = state.lstat()
        if not stat.S_ISDIR(state_metadata.st_mode):
            raise ValueError("Counterfoil state path must be a directory")
    else:
        state.mkdir(mode=0o700)
    return project, state, project_id, after


def load_or_create_replica(project: Path) -> ReplicaIdentity:
    """Load this checkout's private identity, creating it only when absent."""
    project, state, project_id, current_directory = _project_and_state(project)
    with project_lock(project):
        if directory_identity(project) != current_directory:
            raise ValueError("Project directory identity changed during replica access")
        path = safe_path(project, _REPLICA_PATH)
        if path.exists() or path.is_symlink():
            identity = _read_identity(path, project_id)
            if (identity.device, identity.inode) != current_directory:
                raise ValueError(
                    "Copied private replica identity refused; run explicit replica rebind"
                )
            return identity
        identity = ReplicaIdentity(
            replica_id=str(uuid.uuid4()),
            device=current_directory[0],
            inode=current_directory[1],
        )
        _write_identity(state / "replica.json", project_id, identity)
        return identity


def initialize_project_replica(ref: ProjectRef, replica_id: str) -> ProjectRef:
    """Publish one explicit checkout-local identity without opening or copying a DB."""
    from .project_scope import load_project_ref

    replica_id = _uuid(replica_id, "replica identity")
    load_project_ref(ref)
    repository = ref.repository
    target = ref.private_state_root
    checkout_identity = directory_identity(repository)
    with project_lock(repository):
        if directory_identity(repository) != checkout_identity:
            raise ValueError("Project directory identity changed during replica creation")
        if ref.kind == "internal":
            base = target.parent.parent
            if target != base / "projects" / ref.project_id:
                raise ValueError("Internal private state path mismatch")
        else:
            base = target
        for path in (base, base / "projects" if ref.kind == "internal" else base, target):
            if path.is_symlink():
                raise ValueError("Symlink private state path refused")
            path.mkdir(mode=0o700, exist_ok=True)
            if not path.is_dir():
                raise ValueError("Private state path must be a directory")
        with state_directory_lock(target):
            identity_path = target / "replica.json"
            if identity_path.exists() or identity_path.is_symlink():
                saved = _read_identity(identity_path, ref.project_id)
                if (
                    saved.replica_id != replica_id
                    or (saved.device, saved.inode) != checkout_identity
                ):
                    raise ValueError("Existing project replica identity mismatch")
            else:
                _write_identity(
                    identity_path,
                    ref.project_id,
                    ReplicaIdentity(replica_id, *checkout_identity),
                )
    return replace(ref, replica_id=replica_id)


def load_replica(project: Path, *, expected_project_id: str | None = None) -> ReplicaIdentity:
    """Read an existing replica while validating its current checkout directory."""
    supplied = project.expanduser().absolute()
    before = directory_identity(supplied)
    selected = supplied.resolve(strict=True)
    after = directory_identity(selected)
    if before != after:
        raise ValueError("Project directory identity changed during replica access")
    project_id = (
        project_identity(selected)
        if expected_project_id is None
        else _uuid(expected_project_id, "expected project identity")
    )
    with project_lock(selected, write=False):
        if directory_identity(selected) != after:
            raise ValueError("Project directory identity changed during replica access")
        state = safe_path(selected, ".counterfoil/state")
        try:
            metadata = state.lstat()
        except FileNotFoundError as exc:
            raise ValueError("Replica identity is absent") from exc
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("Counterfoil state path must be an exact directory")
        with state_directory_lock(state, write=False):
            path = safe_path(selected, _REPLICA_PATH)
            if not path.exists() and not path.is_symlink():
                raise ValueError("Replica identity is absent")
            identity = _read_identity(path, project_id)
            if (identity.device, identity.inode) != after:
                raise ValueError(
                    "Copied private replica identity refused; run explicit replica rebind"
                )
            return identity


def rebind_replica(project: Path, expected_replica_id: str) -> ReplicaIdentity:
    """Explicitly replace a copied checkout identity with a fresh replica ID."""
    expected_replica_id = _uuid(expected_replica_id, "expected replica identity")
    project, _, project_id, current_directory = _project_and_state(project)
    with project_lock(project):
        if directory_identity(project) != current_directory:
            raise ValueError("Project directory identity changed during replica rebind")
        state = safe_path(project, ".counterfoil/state")
        state_metadata = state.lstat()
        if not stat.S_ISDIR(state_metadata.st_mode):
            raise ValueError("Counterfoil state path must be an exact directory")
        # Fixed lock order: project policy first, then the shared state directory.
        with state_directory_lock(state):
            path = safe_path(project, _REPLICA_PATH)
            if not path.exists() and not path.is_symlink():
                raise ValueError("No saved replica identity to rebind")
            saved = _read_identity(path, project_id)
            if saved.replica_id != expected_replica_id:
                raise ValueError("Saved replica does not match expected replica identity")
            runtime_database = safe_path(project, ".counterfoil/state/runtime-v2.db")
            if runtime_database.exists() or runtime_database.is_symlink():
                raise ValueError(
                    "runtime-v2.db exists; replica rebind requires the explicit migration owner"
                )
            rebound = ReplicaIdentity(
                replica_id=str(uuid.uuid4()),
                device=current_directory[0],
                inode=current_directory[1],
            )
            _write_identity(state / "replica.json", project_id, rebound)
            return rebound


__all__ = [
    "ReplicaIdentity",
    "initialize_project_replica",
    "load_or_create_replica",
    "load_replica",
    "rebind_replica",
]
