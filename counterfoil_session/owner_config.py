"""Explicit project owner declarations and bounded structural file discovery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from .primitives import FIELDS

if TYPE_CHECKING:
    from .project_scope import ProjectRef

MAX_CONFIG_BYTES = 64_000
DATABASE = ".counterfoil/state/work.db"
DENIED = re.compile(r"(?i)(?:^\.env|secret|credential|password|token|^id_rsa|^id_ed25519)")


def runtime_owner_binding(manifest: Mapping[str, object], owner_name: str) -> dict[str, str]:
    """Resolve one declared owner exactly; resolution does not grant mutation rights."""
    if not isinstance(owner_name, str) or not owner_name or owner_name != owner_name.strip():
        raise ValueError("Invalid owner binding name")
    bindings = manifest.get("bindings")
    if not isinstance(bindings, Mapping):
        raise ValueError("Project manifest lacks declared owner bindings")
    binding = bindings.get(owner_name)
    if (
        not isinstance(binding, Mapping)
        or set(binding) != {"kind", "path"}
        or binding.get("kind") not in {"files", "sqlite"}
        or not isinstance(binding.get("path"), str)
    ):
        raise ValueError(f"No declared owner binding for {owner_name}")
    kind = binding["kind"]
    path = binding["path"]
    if not isinstance(kind, str) or not isinstance(path, str):  # Defensive narrowing.
        raise ValueError(f"No declared owner binding for {owner_name}")
    return {"kind": kind, "path": path}


def owner_path(project: Path, relative: str) -> Path:
    from .project import safe_path

    path = safe_path(project, relative)
    if len(relative) > 500 or any(
        DENIED.search(part) or part in {".git", ".ssh", ".aws", "node_modules"}
        for part in Path(relative).parts
    ):
        raise ValueError("Secret or excluded owner path refused")
    return path


def same_scope_directory(project: Path, relative: str, scope: str) -> bool:
    """Match normalized components only when their scope prefixes are one directory."""
    from .project_scope import _path_key

    prefix = _path_key(scope)
    if _path_key(relative)[: len(prefix)] != prefix:
        return False
    candidate = project.joinpath(*Path(relative).parts[: len(prefix)])
    return candidate.is_dir() and candidate.samefile(project / scope)


def scoped_owner_path(ref: ProjectRef, relative: str) -> Path:
    """Resolve a file owner only inside the selected internal content scope."""
    from .project_scope import load_project_ref

    load_project_ref(ref)
    path = owner_path(ref.repository, relative)
    if ref.kind == "internal" and not any(
        same_scope_directory(ref.repository, relative, scope) for scope in ref.content_scope
    ):
        raise ValueError("File owner is outside selected project content scope")
    return path


def load_owner_config_for(ref: ProjectRef) -> dict:
    """Validate selected bindings without borrowing another project's owners."""
    from .project_scope import load_project_ref

    manifest = load_project_ref(ref)
    if ref.kind == "main":
        return validate_config(
            ref.repository,
            {
                "schema": "counterfoil-owners-v1",
                "bindings": manifest["bindings"],
                "observation": manifest.get("observation", {}),
                "context": manifest.get("context", []),
            },
        )
    expected_database = f".counterfoil/state/projects/{ref.project_id}/work.db"
    declared = manifest["bindings"]
    for binding in declared.values():
        if binding["kind"] == "sqlite":
            if binding["path"] != expected_database:
                raise ValueError("SQLite owner must use selected project private database")
        else:
            path = scoped_owner_path(ref, binding["path"])
            if not (path.is_file() or path.is_dir()):
                raise ValueError("Declared owner is missing or not a regular file/directory")
    bindings = {
        kind: {"kind": "sqlite", "path": expected_database} for kind in (*FIELDS, "graph")
    }
    bindings.update(declared)
    return {
        "schema": "counterfoil-owners-v1",
        "bindings": dict(bindings),
        "observation": {"records": [], "ledgers": []},
        "context": [],
    }


def validate_config(project: Path, value: object) -> dict:
    """Normalize configuration without creating files or assigning implicit owners."""
    if (
        not isinstance(value, dict)
        or set(value) - {"schema", "bindings", "observation", "context"}
        or value.get("schema") != "counterfoil-owners-v1"
    ):
        raise ValueError("Expected counterfoil-owners-v1 configuration with known fields")
    bindings = value.get("bindings", {})
    if not isinstance(bindings, dict) or set(bindings) - {*FIELDS, "graph"}:
        raise ValueError("Unknown primitive binding")
    for binding in bindings.values():
        if not isinstance(binding, dict) or set(binding) != {"kind", "path"}:
            raise ValueError("Binding requires exactly kind and path")
        path = owner_path(project, binding["path"])
        if binding["kind"] == "sqlite":
            if binding["path"] != DATABASE:
                raise ValueError("SQLite binding must use the fallback database")
        elif binding["kind"] == "files":
            if not (path.is_file() or path.is_dir()):
                raise ValueError("Declared owner is missing or not a regular file/directory")
            if binding["path"] == DATABASE:
                raise ValueError("External owner cannot occupy the fallback database")
        else:
            raise ValueError("Unknown owner kind")
    observation = value.get("observation", {})
    if not isinstance(observation, dict) or set(observation) - {"records", "ledgers", "roster"}:
        raise ValueError("Unknown observation fields")
    normalized = {"records": [], "ledgers": []}
    for key in ("records", "ledgers", "context"):
        paths = value.get(key, []) if key == "context" else observation.get(key, [])
        if (
            not isinstance(paths, list)
            or len(paths) > 16
            or any(not isinstance(p, str) for p in paths)
            or len(set(paths)) != len(paths)
        ):
            raise ValueError(f"{key} requires at most 16 distinct paths")
        for relative in paths:
            path = owner_path(project, relative)
            if key == "records" and path.is_dir():
                continue
            suffixes = (
                {".jsonl"}
                if key == "ledgers"
                else {".json"}
                if key == "records"
                else {".md", ".txt"}
            )
            if not path.is_file() or path.suffix not in suffixes:
                raise ValueError(f"Unsupported or missing {key} path")
            if key == "context" and path.stat().st_size > 16_000:
                raise ValueError("Context file exceeds 16000 bytes")
            if key == "context":
                read_context(path)
        if key != "context":
            normalized[key] = list(paths)
    if "roster" in observation:
        path = owner_path(project, observation["roster"])
        if not path.is_file() or path.suffix != ".json":
            raise ValueError("Roster must be an existing JSON file")
        normalized["roster"] = observation["roster"]
    return {
        "schema": "counterfoil-owners-v1",
        "bindings": dict(bindings),
        "observation": normalized,
        "context": list(value.get("context", [])),
    }


def read_config(project: Path, path: Path) -> dict:
    path = path.expanduser().absolute()
    if any(p.is_symlink() for p in (path, *path.parents) if str(p) not in {"/tmp", "/var"}):
        raise ValueError("Symlink owner configuration refused")
    if not path.is_file():
        raise ValueError("Owner configuration must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_CONFIG_BYTES + 1)
    if len(data) > MAX_CONFIG_BYTES:
        raise ValueError("Owner configuration exceeds 64000 bytes")

    def unique_pairs(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("Duplicate owner configuration key")
            result[key] = item
        return result

    return validate_config(project, json.loads(data, object_pairs_hook=unique_pairs))


def declared_files(
    project: Path,
    roots: list[str],
    *,
    suffix: str = ".json",
    excluded: tuple[str, ...] = (),
) -> list[str]:
    """Walk only selected roots, rejecting unsafe paths and oversized traversal."""
    result: set[str] = set()
    visited = 0

    def excluded_path(relative: str) -> bool:
        return any(same_scope_directory(project, relative, scope) for scope in excluded)

    for relative in dict.fromkeys(roots):
        if excluded_path(relative):
            continue
        root = owner_path(project, relative)
        if root.is_file():
            if root.name.endswith(suffix):
                result.add(relative)
            continue
        if not root.is_dir():
            raise ValueError("Declared observation root is unavailable")
        for directory, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(
                d
                for d in dirs
                if not DENIED.search(d)
                and d not in {".git", ".ssh", ".aws", "node_modules"}
                and not (Path(directory) / d).is_symlink()
                and not excluded_path(str((Path(directory) / d).relative_to(project)))
            )
            visited += 1
            if visited > 1000:
                raise ValueError("Owner traversal exceeds 1000 directories")
            for name in sorted(files):
                if name.endswith(suffix):
                    path = Path(directory) / name
                    rel = str(path.relative_to(project))
                    owner_path(project, rel)
                    result.add(rel)
                    if len(result) > 500:
                        raise ValueError("Owner listing exceeds 500 files")
    return sorted(result)


def bounded_owner_file_heads(
    project: Path,
    roots: list[str],
    *,
    excluded: tuple[str, ...] = (),
    ceiling: int = 2048,
) -> tuple[list[dict], bool]:
    """Admit a fair bounded set across roots and typed file schemas.

    Discovery itself is capped. Each admitted head pins bytes; an overflow flag
    marks a partial membership fence with no claim about undiscovered files.
    """
    if not 1 <= ceiling <= 4096:
        raise ValueError("Invalid owner enumeration ceiling")
    visited = 0
    overflow = False
    discovered: list[tuple[str, str, dict]] = []
    seen: set[str] = set()
    discovered_bytes = 0

    def excluded_path(relative: str) -> bool:
        return any(same_scope_directory(project, relative, scope) for scope in excluded)

    def paths(relative: str):
        nonlocal visited, overflow
        if excluded_path(relative):
            return
        root = owner_path(project, relative)
        if root.exists() and not root.is_dir():
            yield relative
            return
        if not root.is_dir():
            raise ValueError("Declared owner root is unavailable")
        for directory, dirs, files in os.walk(root, followlinks=False):
            visited += 1
            if visited > 4096:
                overflow = True
                return
            dirs[:] = sorted(
                name
                for name in dirs
                if not DENIED.search(name)
                and name not in {".git", ".ssh", ".aws", "node_modules"}
                and not (Path(directory) / name).is_symlink()
                and not excluded_path(str((Path(directory) / name).relative_to(project)))
            )
            for name in sorted(files):
                candidate = Path(directory) / name
                relative_path = str(candidate.relative_to(project))
                if (
                    candidate.is_symlink()
                    or excluded_path(relative_path)
                    or candidate.suffix not in {".json", ".jsonl", ".md", ".txt"}
                ):
                    continue
                yield relative_path

    def head(relative: str) -> tuple[dict, str, int]:
        path = owner_path(project, relative)
        try:
            fd = os.open(
                path,
                os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
            )
            with os.fdopen(fd, "rb") as stream:
                mode = os.fstat(stream.fileno()).st_mode
                if not stat.S_ISREG(mode):
                    return (
                        {
                            "path": relative,
                            "sha256": None,
                            "bytes": None,
                            "reason": "nonregular-owner-file",
                            "file_type": stat.S_IFMT(mode),
                        },
                        "nonregular",
                        0,
                    )
                raw = stream.read(1_000_001)
        except OSError:
            return (
                {
                    "path": relative,
                    "sha256": None,
                    "bytes": None,
                    "reason": "owner-unavailable",
                },
                "unavailable",
                0,
            )
        if len(raw) > 1_000_000:
            return (
                {"path": relative, "sha256": None, "bytes": None, "reason": "owner-byte-cap"},
                "oversize",
                len(raw),
            )
        schema_kind = "unsupported"
        if path.suffix in {".json", ".jsonl"}:
            try:
                parsed = (
                    json.loads(raw)
                    if path.suffix == ".json"
                    else json.loads(raw.splitlines()[0])
                )
                schema = parsed.get("schema") if isinstance(parsed, dict) else None
                schema_kind = next(
                    (kind for kind in FIELDS if schema == f"counterfoil-{kind}-v1"),
                    "unsupported",
                )
                if schema == "counterfoil-handoff-record-v1":
                    schema_kind = "handoff"
            except (ValueError, IndexError, UnicodeError, RecursionError):
                pass
        return (
            {
                "path": relative,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            },
            schema_kind,
            len(raw),
        )

    active = deque(
        (root, iter(paths(root))) for root in sorted(set(roots)) if not excluded_path(root)
    )
    while active and len(discovered) < ceiling * 4 and discovered_bytes < 32_000_000:
        root, iterator = active.popleft()
        try:
            relative = next(iterator)
        except StopIteration:
            continue
        active.append((root, iterator))
        if relative in seen:
            continue
        seen.add(relative)
        entry, schema_kind, size = head(relative)
        if discovered_bytes + size > 32_000_000:
            overflow = True
            break
        discovered_bytes += size
        discovered.append((root, schema_kind, entry))
    if active:
        overflow = True

    groups: dict[tuple[str, str], deque[dict]] = defaultdict(deque)
    for root, schema_kind, entry in discovered:
        groups[(root, schema_kind)].append(entry)
    result: list[dict] = []
    admitted_bytes = 0
    while len(result) < ceiling and any(groups.values()):
        for key in sorted(groups):
            if not groups[key] or len(result) >= ceiling:
                continue
            entry = groups[key].popleft()
            size = entry["bytes"] or 0
            if admitted_bytes + size > 8_000_000:
                overflow = True
                continue
            admitted_bytes += size
            result.append(entry)
    if len(result) < len(discovered):
        overflow = True
    return sorted(result, key=lambda entry: entry["path"]), overflow


def observation_roots(manifest: dict, primitive: str = "work") -> list[str]:
    primitives = (
        ("work", "evidence", "claim", "inquiry", "change", "handoff")
        if primitive == "work"
        else (primitive,)
    )
    return [
        binding["path"]
        for key, binding in manifest["bindings"].items()
        if key in primitives and binding["kind"] == "files"
    ] + manifest.get("observation", {}).get("records", [])


def work_entries(document: object) -> list[tuple[str, dict]]:
    """Support object records and the legacy {steps: [{sid: ...}]} container."""
    if not isinstance(document, dict):
        raise ValueError("Work file must be a JSON object")
    if "steps" in document:
        from .primitives import IDENTIFIER

        steps = document["steps"]
        if not isinstance(steps, list) or len(steps) > 500:
            raise ValueError("Step container exceeds 500 rows or is not a list")
        if any(
            not isinstance(s, dict)
            or not isinstance(s.get("sid"), str)
            or not IDENTIFIER.fullmatch(s["sid"])
            for s in steps
        ):
            raise ValueError("Step container requires bounded sid identifiers")
        if len({s["sid"] for s in steps}) != len(steps):
            raise ValueError("Duplicate step identities")
        return [("#" + step["sid"], step) for step in steps]
    if not any(
        isinstance(document.get(k), str) and document[k].strip()
        for k in ("title", "outcome", "work_id")
    ):
        raise ValueError("Unsupported work object: requires title, outcome or work_id")
    for field in ("evidence", "claims", "open_questions", "dependencies"):
        if field in document and not isinstance(document[field], list):
            raise ValueError(f"Work {field} must be a list")
    return [("", document)]


def read_context(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(16_001)
    if len(data) > 16_000:
        raise ValueError("Context file exceeds 16000 bytes")
    return data.decode("utf-8")
