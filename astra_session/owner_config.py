"""Explicit project owner declarations and bounded structural file discovery."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

from .primitives import FIELDS

MAX_CONFIG_BYTES = 64_000
DATABASE = ".astra/state/work.db"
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


def validate_config(project: Path, value: object) -> dict:
    """Normalize configuration without creating files or assigning implicit owners."""
    if (
        not isinstance(value, dict)
        or set(value) - {"schema", "bindings", "observation", "context"}
        or value.get("schema") != "astra-owners-v1"
    ):
        raise ValueError("Expected astra-owners-v1 configuration with known fields")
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
        "schema": "astra-owners-v1",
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


def declared_files(project: Path, roots: list[str], *, suffix: str = ".json") -> list[str]:
    """Walk only selected roots, rejecting unsafe paths and oversized traversal."""
    result: set[str] = set()
    visited = 0
    for relative in dict.fromkeys(roots):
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
