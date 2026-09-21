"""Shared project lifecycle and read-only context inventory services."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from .context_budget import source_transport
from .project import (
    ENTRY_FILES,
    MANIFEST,
    directory_identity,
    initialize,
    load_project,
    project_context,
    safe_path,
)

if TYPE_CHECKING:
    from .store import Store


def new_project_session(store: Store, project: Path, purpose: str = "") -> dict:
    """Create a fresh project-bound session without the purpose reuse path."""
    project = project.expanduser().resolve(strict=True)
    load_project(project)
    if len(purpose) > 4_000:
        raise ValueError("Session purpose is too long")
    return store.create(project, purpose, project_bound=True)


def bootstrap_destination(name: str, parent: Path | None = None) -> Path:
    """Calculate one safe, exact destination without creating it."""
    if not isinstance(name, str) or not name or name in {".", ".."} or Path(name).name != name:
        raise ValueError("Project name must be one directory name")
    root = (parent.expanduser() if parent is not None else Path.home() / "Projects").resolve()
    return root / name


def bootstrap_project(name: str, parent: Path | None = None) -> dict:
    """Exclusively create, revalidate, and adopt one empty project directory."""
    destination = bootstrap_destination(name, parent)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    try:
        destination.mkdir(mode=0o755)
    except FileExistsError as exc:
        raise ValueError(f"Bootstrap destination already exists: {destination}") from exc
    if destination.is_symlink():
        raise ValueError(f"Bootstrap destination became a symlink: {destination}")
    resolved = destination.resolve(strict=True)
    if resolved != destination or not destination.is_dir():
        raise ValueError(f"Bootstrap destination is not the created directory: {destination}")
    manifest = initialize(destination, expected_identity=directory_identity(destination))
    return {"project": str(destination), "manifest": manifest}


def _source(path: Path, role: str, *, declared_context: bool = False) -> dict:
    """Describe one locally readable source without changing it."""
    base = {
        "path": str(path),
        "role": role,
        "declared_context": declared_context,
        "size_bytes": None,
    }
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return {**base, "availability": "unavailable", "digest": None, "modified_at": None}
    except OSError:
        return {**base, "availability": "refused", "digest": None, "modified_at": None}
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            return {**base, "availability": "refused", "digest": None, "modified_at": None}
        data = b"".join(iter(lambda: os.read(fd, 65_536), b""))
        after = os.fstat(fd)
        if (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) != (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        ):
            return {**base, "availability": "refused", "digest": None, "modified_at": None}
    finally:
        os.close(fd)
    return {
        **base,
        "availability": "available",
        "digest": hashlib.sha256(data).hexdigest(),
        "modified_at": metadata.st_mtime_ns,
        "size_bytes": metadata.st_size,
    }


def context_inventory(project: Path) -> dict:
    """Return exact prepared context sources; never claim model acknowledgment."""
    project = project.expanduser().resolve(strict=True)
    manifest = load_project(project)
    current = project_context(project)
    declared = manifest.get("context", [])
    entry_roles = {
        "AGENTS.md": "project entry card",
        "CLAUDE.md": "Claude provider discovery",
        "GEMINI.md": "Gemini provider discovery",
    }
    sources = [
        *[_source(project / name, entry_roles[name]) for name in ENTRY_FILES],
        _source(safe_path(project, MANIFEST), "project manifest"),
        _source(safe_path(project, manifest["method_file"]), "project method"),
        _source(safe_path(project, manifest["guide_file"]), "project guide"),
        *[
            _source(safe_path(project, relative), "declared context", declared_context=True)
            for relative in declared
        ],
    ]
    if (
        load_project(project) != manifest
        or project_context(project)["method_digest"] != current["method_digest"]
    ):
        raise ValueError("Project context changed during inventory; refresh and retry")
    sources = [
        {
            **source,
            "transport": source_transport(
                Path(source["path"]),
                manifest,
                role=source["role"],
                declared_context=source["declared_context"],
            ),
        }
        for source in sources
    ]
    return {
        "project": str(project),
        "project_id": manifest["project_id"],
        "manifest": manifest,
        "method_revision": current["method_revision"],
        "method_digest": current["method_digest"],
        "declared_context_status": "declared" if declared else "not declared",
        "prepared_status": "prepared",
        "observed_status": "not observed",
        "sources": sources,
        "limits": (
            "Prepared sources are local inputs; they do not prove a provider received, "
            "acknowledged, or followed them."
        ),
    }
