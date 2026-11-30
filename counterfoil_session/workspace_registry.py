"""Explicit, private repository membership for the local Counterfoil workspace."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .git_workspace import GitRepositoryIdentity, inspect_git_identity
from .project import load_project

_SCHEMA = "counterfoil-workspace-registry-v1"
_NAME = "workspace-registry.json"
_MAX_BYTES = 2_000_000
_MAX_REPOSITORIES = 128
_MAX_RETRIES = 4096
_RETRY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _state_path(state_root: Path) -> Path:
    if not isinstance(state_root, Path):
        raise ValueError("Workspace state root must be a path")
    path = state_root.expanduser().absolute()
    if path.resolve(strict=False) != path:
        raise ValueError("Symlink workspace state root refused")
    return path


def _repository_id(common_dir: str, device: int, inode: int) -> str:
    return _digest([common_dir, device, inode])


def _identity_row(identity: GitRepositoryIdentity) -> dict[str, object]:
    return {
        "repository_id": _repository_id(
            str(identity.common_dir), identity.common_device, identity.common_inode
        ),
        "path": str(identity.path),
        "device": identity.device,
        "inode": identity.inode,
        "common_dir": str(identity.common_dir),
        "common_device": identity.common_device,
        "common_inode": identity.common_inode,
    }


def _valid_row(value: object) -> bool:
    if type(value) is not dict or set(value) != {
        "repository_id",
        "path",
        "device",
        "inode",
        "common_dir",
        "common_device",
        "common_inode",
    }:
        return False
    path = value["path"]
    common = value["common_dir"]
    if (
        type(path) is not str
        or type(common) is not str
        or not Path(path).is_absolute()
        or not Path(common).is_absolute()
        or ".." in Path(path).parts
        or ".." in Path(common).parts
        or type(value["device"]) is not int
        or type(value["inode"]) is not int
        or type(value["common_device"]) is not int
        or type(value["common_inode"]) is not int
        or any(value[key] < 0 for key in ("device", "inode", "common_device", "common_inode"))
    ):
        return False
    return value["repository_id"] == _repository_id(
        common, value["common_device"], value["common_inode"]
    )


def _empty() -> dict:
    return {"schema": _SCHEMA, "revision": 0, "repositories": [], "retries": []}


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate registry JSON field")
        result[key] = value
    return result


def _read_root(root: Path) -> tuple[dict, tuple[str, ...]]:
    """Return valid rows and typed row errors without repairing persistent bytes."""
    if not root.exists() and not root.is_symlink():
        return _empty(), ()
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        root_mode = os.fstat(root_fd).st_mode
        if not stat.S_ISDIR(root_mode) or root_mode & 0o077:
            raise ValueError("Workspace registry root must be private")
        try:
            file_fd = os.open(
                _NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd
            )
        except FileNotFoundError:
            return _empty(), ()
        try:
            metadata = os.fstat(file_fd)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) != 0o600
                or metadata.st_size > _MAX_BYTES
            ):
                raise ValueError("Unsafe workspace registry file")
            raw = os.read(file_fd, _MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise ValueError("Workspace registry exceeds byte bound")
        finally:
            os.close(file_fd)
    finally:
        os.close(root_fd)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Invalid workspace registry JSON") from exc
    if (
        type(data) is not dict
        or set(data) != {"schema", "revision", "repositories", "retries"}
        or data["schema"] != _SCHEMA
        or type(data["revision"]) is not int
        or data["revision"] < 0
        or type(data["repositories"]) is not list
        or len(data["repositories"]) > _MAX_REPOSITORIES
        or type(data["retries"]) is not list
        or len(data["retries"]) > _MAX_RETRIES
    ):
        raise ValueError("Invalid workspace registry shape")
    accepted = []
    errors = []
    paths = set()
    for index, row in enumerate(data["repositories"]):
        if not _valid_row(row) or row["path"] in paths:
            errors.append(f"registry-row-invalid:{index}")
            continue
        paths.add(row["path"])
        accepted.append(row)
    retries = []
    keys = set()
    for item in data["retries"]:
        if (
            type(item) is not dict
            or set(item) != {"key", "digest", "action", "path", "revision", "repository_id"}
            or type(item["key"]) is not str
            or _RETRY.fullmatch(item["key"]) is None
            or item["key"] in keys
            or type(item["digest"]) is not str
            or _DIGEST.fullmatch(item["digest"]) is None
            or item["action"] not in {"register", "remove"}
            or type(item["path"]) is not str
            or type(item["revision"]) is not int
            or not 1 <= item["revision"] <= data["revision"]
            or type(item["repository_id"]) is not str
            or _DIGEST.fullmatch(item["repository_id"]) is None
        ):
            errors.append("registry-retry-invalid")
            continue
        keys.add(item["key"])
        retries.append(item)
    return {**data, "repositories": accepted, "retries": retries}, tuple(errors)


def read_registry(state_root: Path) -> tuple[tuple[dict, ...], tuple[str, ...]]:
    """Read only registered paths; bad rows do not suppress healthy rows."""
    data, errors = _read_root(_state_path(state_root))
    return tuple(data["repositories"]), errors


def registry_retry_receipt(
    state_root: Path,
    action: Literal["register", "remove"],
    repository: Path,
    *,
    expected_digest: str,
    retry_key: str,
) -> RegistryChangeReceipt | None:
    """Read an exact prior receipt so a CLI retry needs no mutable preview cache."""
    data, errors = _read_root(_state_path(state_root))
    if errors:
        raise ValueError("Invalid workspace registry rows; repair explicitly")
    prior = next((item for item in data["retries"] if item["key"] == retry_key), None)
    if prior is None:
        return None
    if (
        prior["digest"] != expected_digest
        or prior["action"] != action
        or prior["path"] != str(repository.expanduser().absolute())
    ):
        raise ValueError("Registry retry key belongs to a changed request")
    return RegistryChangeReceipt(
        repository.expanduser().absolute(),
        prior["repository_id"],
        action,
        prior["revision"],
        expected_digest,
        retry_key,
    )


@dataclass(frozen=True)
class RegistryChangePlan:
    state_root: Path
    action: Literal["register", "remove"]
    repository_path: Path
    repository_id: str
    identity: tuple[tuple[str, object], ...] | None
    registry_digest: str
    digest: str


@dataclass(frozen=True)
class RegistryChangeReceipt:
    repository_path: Path
    repository_id: str
    action: Literal["register", "remove"]
    revision: int
    plan_digest: str
    retry_key: str


def _plan_body(plan: RegistryChangePlan) -> dict:
    return {
        "state_root": str(plan.state_root),
        "action": plan.action,
        "repository_path": str(plan.repository_path),
        "repository_id": plan.repository_id,
        "identity": dict(plan.identity) if plan.identity else None,
        "registry_digest": plan.registry_digest,
    }


def preview_registry_change(
    state_root: Path, action: Literal["register", "remove"], repository: Path
) -> RegistryChangePlan:
    """Pin one explicit repository change without creating workspace state."""
    root = _state_path(state_root)
    if action not in {"register", "remove"} or not isinstance(repository, Path):
        raise ValueError("Invalid workspace registry request")
    path = repository.expanduser().absolute()
    data, errors = _read_root(root)
    if errors:
        raise ValueError("Invalid workspace registry rows; repair explicitly")
    existing = next((row for row in data["repositories"] if row["path"] == str(path)), None)
    if action == "register":
        if root.is_relative_to(path):
            raise ValueError("Workspace registry must be outside the repository")
        if existing is not None:
            raise ValueError("Repository already registered")
        identity = _identity_row(inspect_git_identity(path))
        try:
            load_project(path)
        except (OSError, ValueError) as exc:
            raise ValueError("Repository must be adopted before registration") from exc
        repository_id = str(identity["repository_id"])
    else:
        if existing is None:
            raise ValueError("Repository is not registered")
        identity = None
        repository_id = existing["repository_id"]
    plan = RegistryChangePlan(
        root,
        action,
        path,
        repository_id,
        tuple(identity.items()) if identity else None,
        _digest(data),
        "",
    )
    return RegistryChangePlan(
        plan.state_root,
        plan.action,
        plan.repository_path,
        plan.repository_id,
        plan.identity,
        plan.registry_digest,
        _digest(_plan_body(plan)),
    )


def _write_root(root_fd: int, data: dict) -> None:
    encoded = _canonical(data) + b"\n"
    if len(encoded) > _MAX_BYTES:
        raise ValueError("Workspace registry exceeds byte bound")
    temporary = f".workspace-registry-{uuid.uuid4().hex}"
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root_fd
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, _NAME, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        os.fsync(root_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary, dir_fd=root_fd)
        except FileNotFoundError:
            pass


def apply_registry_change(
    plan: RegistryChangePlan, *, expected_digest: str, retry_key: str
) -> RegistryChangeReceipt:
    """Atomically apply one digest-pinned mutation, or replay its exact retry."""
    if (
        type(plan) is not RegistryChangePlan
        or type(expected_digest) is not str
        or expected_digest != plan.digest
        or _digest(_plan_body(plan)) != plan.digest
    ):
        raise ValueError("Registry plan digest mismatch")
    if type(retry_key) is not str or _RETRY.fullmatch(retry_key) is None:
        raise ValueError("Invalid registry retry key")
    root = _state_path(plan.state_root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = os.fstat(root_fd).st_mode
        if mode & 0o077:
            raise ValueError("Workspace registry root must be private")
        fcntl.flock(root_fd, fcntl.LOCK_EX)
        if os.stat(root, follow_symlinks=False).st_ino != os.fstat(root_fd).st_ino:
            raise ValueError("Workspace registry root identity changed")
        data, errors = _read_root(root)
        if errors:
            raise ValueError("Invalid workspace registry rows; repair explicitly")
        prior = next((item for item in data["retries"] if item["key"] == retry_key), None)
        if prior is not None:
            if prior["digest"] != plan.digest:
                raise ValueError("Registry retry key belongs to a changed request")
            return RegistryChangeReceipt(
                plan.repository_path,
                prior["repository_id"],
                prior["action"],
                prior["revision"],
                plan.digest,
                retry_key,
            )
        if _digest(data) != plan.registry_digest:
            raise ValueError("Registry plan is stale")
        rows = list(data["repositories"])
        if plan.action == "register":
            identity = _identity_row(inspect_git_identity(plan.repository_path))
            if identity != dict(plan.identity or ()):
                raise ValueError("Repository identity changed since preview")
            try:
                load_project(plan.repository_path)
            except (OSError, ValueError) as exc:
                raise ValueError("Repository adoption changed since preview") from exc
            if any(row["path"] == str(plan.repository_path) for row in rows):
                raise ValueError("Registry plan is stale")
            rows.append(identity)
        else:
            if not any(
                row["path"] == str(plan.repository_path)
                and row["repository_id"] == plan.repository_id
                for row in rows
            ):
                raise ValueError("Registry plan is stale")
            rows = [row for row in rows if row["path"] != str(plan.repository_path)]
        if len(rows) > _MAX_REPOSITORIES or len(data["retries"]) >= _MAX_RETRIES:
            raise ValueError("Workspace registry bound exceeded")
        revision = data["revision"] + 1
        receipt = RegistryChangeReceipt(
            plan.repository_path,
            plan.repository_id,
            plan.action,
            revision,
            plan.digest,
            retry_key,
        )
        retries = [
            *data["retries"],
            {
                "key": retry_key,
                "digest": plan.digest,
                "action": plan.action,
                "path": str(plan.repository_path),
                "revision": revision,
                "repository_id": plan.repository_id,
            },
        ]
        _write_root(
            root_fd,
            {"schema": _SCHEMA, "revision": revision, "repositories": rows, "retries": retries},
        )
        return receipt
    finally:
        os.close(root_fd)
