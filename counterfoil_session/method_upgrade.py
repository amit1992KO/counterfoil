"""Explicit three-way method upgrades with fail-closed journaled recovery."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .project import (
    BASE_GUIDE_2_0,
    ENTRY_FILES,
    GUIDE_ADDITION,
    MANIFEST,
    METHOD_VERSION,
    UPGRADE_PENDING,
    _write_text,
    load_project,
    project_context,
    project_lock,
    read_json,
    safe_path,
    validate_manifest,
    validate_method_document,
)
from .store import BASE_METHOD_2_0, METHOD_ADDITIONS, RevisionConflict, atomic_json, now


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _merge(current: str, base: str, addition: str, name: str) -> str:
    if current.count(base) != 1:
        raise RevisionConflict(
            f"Unknown or edited old base in {name}; reconcile explicitly before upgrade"
        )
    if addition.strip() in current:
        raise RevisionConflict(
            f"Ambiguous pre-existing new clause in {name}; reconcile explicitly"
        )
    return current.replace(base, base + addition, 1)


def _preview(project: Path) -> dict:
    manifest = load_project(project)
    context = project_context(project)
    result = {
        "schema": "counterfoil-method-upgrade-v1",
        "from_version": manifest["method_version"],
        "to_version": METHOD_VERSION,
        "expected_revision": context["method_revision"],
        "expected_digest": context["method_digest"],
        "conflicts": [],
        "changes": {},
        "ready": False,
    }
    if manifest.get("runtime_contract", {}).get("schema") == "counterfoil-runtime-v2":
        return {
            **result,
            "conflicts": [
                "Runtime v2 policy is already active; use runtime migration or an "
                "explicit v2 method revision, not the legacy default upgrade"
            ],
        }
    if manifest["method_version"] == METHOD_VERSION:
        return {**result, "ready": True, "already_current": True}
    if manifest["method_version"] != "2.0.0":
        return {
            **result,
            "conflicts": [
                "Unknown old method version; explicit manual reconciliation required"
            ],
        }
    method = read_json(safe_path(project, manifest["method_file"]), 2_000_000)
    guide = safe_path(project, manifest["guide_file"]).read_text()
    merged = {}
    for key, base in BASE_METHOD_2_0.items():
        try:
            merged[key] = _merge(method["method"][key], base, METHOD_ADDITIONS[key], key)
        except RevisionConflict as exc:
            result["conflicts"].append(str(exc))
    try:
        merged_guide = _merge(guide, BASE_GUIDE_2_0, GUIDE_ADDITION, "guide")
    except RevisionConflict as exc:
        result["conflicts"].append(str(exc))
    if result["conflicts"]:
        return result
    method["revision"] += 1
    method["method"] = merged
    method["history"].append(
        {
            "revision": method["revision"],
            "method": merged,
            "reason": "Explicit default-method upgrade to 2.1.0; retained custom clauses",
            "at": now(),
        }
    )
    validate_method_document(method)
    if len(merged_guide.encode()) > 32_000 or len(json.dumps(method).encode()) > 2_000_000:
        raise ValueError("Upgraded policy exceeds method/guide size bound")
    upgraded = {**manifest, "method_version": METHOD_VERSION}
    contents = {
        manifest["method_file"]: json.dumps(method, ensure_ascii=False, indent=2) + "\n",
        manifest["guide_file"]: merged_guide,
        MANIFEST: json.dumps(upgraded, ensure_ascii=False, indent=2) + "\n",
    }
    result["changes"] = {
        name: {"before": safe_path(project, name).read_bytes().decode(), "after": after}
        for name, after in contents.items()
    }
    result["ready"] = True
    return result


def preview_upgrade(project: Path) -> dict:
    project = project.expanduser().resolve(strict=True)
    with project_lock(project, write=False):
        return _preview(project)


def _rollback(project: Path, journal: dict) -> None:
    if journal.get("schema") != "counterfoil-method-upgrade-journal-v1":
        raise ValueError("Unknown upgrade recovery journal")
    changes = journal.get("changes")
    if not isinstance(changes, dict) or len(changes) != 3 or MANIFEST not in changes:
        raise ValueError("Invalid upgrade recovery files")
    original = json.loads(changes[MANIFEST]["before"])
    validate_manifest(project, original)
    if set(changes) != {MANIFEST, original["method_file"], original["guide_file"]} or set(
        changes
    ) & set(ENTRY_FILES):
        raise ValueError("Invalid upgrade recovery paths")
    for name, change in changes.items():
        if set(change) != {"before", "after"} or not all(
            isinstance(value, str) for value in change.values()
        ):
            raise ValueError("Invalid upgrade recovery bytes")
        if safe_path(project, name).read_bytes().decode() not in change.values():
            raise RevisionConflict(
                f"{name} changed outside Counterfoil; preserve journal and reconcile manually"
            )
    for name, change in changes.items():
        if safe_path(project, name).read_bytes().decode() != change["before"]:
            _write_text(safe_path(project, name), change["before"])
            _sync_directory(safe_path(project, name).parent)
    safe_path(project, UPGRADE_PENDING).unlink()
    _sync_directory(safe_path(project, UPGRADE_PENDING).parent)


def apply_upgrade(project: Path, expected_revision: int, expected_digest: str) -> dict:
    if (
        type(expected_revision) is not int
        or expected_revision < 1
        or not isinstance(expected_digest, str)
        or len(expected_digest) != 64
    ):
        raise ValueError("Supply the preview's exact expected revision and digest")
    project = project.expanduser().resolve(strict=True)
    with project_lock(project):
        pending = safe_path(project, UPGRADE_PENDING)
        if pending.exists():
            journal = read_json(pending, 10_000_000)
            if (journal.get("expected_revision"), journal.get("expected_digest")) != (
                expected_revision,
                expected_digest,
            ):
                raise RevisionConflict(
                    "Recovery requires the interrupted upgrade's original expected "
                    "revision and digest"
                )
            _rollback(project, journal)
        preview = _preview(project)
        if (preview["expected_revision"], preview["expected_digest"]) != (
            expected_revision,
            expected_digest,
        ):
            raise RevisionConflict("Project changed since upgrade preview; reload")
        if not preview["ready"]:
            raise RevisionConflict("; ".join(preview["conflicts"]))
        if preview.get("already_current"):
            return {**preview, "applied": False}
        journal = {
            "schema": "counterfoil-method-upgrade-journal-v1",
            "expected_revision": expected_revision,
            "expected_digest": expected_digest,
            "changes": preview["changes"],
        }
        if len(json.dumps(journal, ensure_ascii=False).encode()) > 10_000_000:
            raise ValueError("Upgrade recovery journal exceeds 10 MB bound")
        atomic_json(pending, journal)
        _sync_directory(pending.parent)
        try:
            for name, change in preview["changes"].items():
                path = safe_path(project, name)
                if path.read_bytes().decode() != change["before"]:
                    raise RevisionConflict(f"{name} changed during upgrade")
                _write_text(path, change["after"])
                _sync_directory(path.parent)
        except BaseException:
            _rollback(project, journal)
            raise
        # All policy files are coherent before removing the read-blocking marker.
        # A directory-sync error after removal must not start an unjournaled rollback.
        pending.unlink()
        _sync_directory(pending.parent)
        return {
            "schema": preview["schema"],
            "applied": True,
            "method_version": METHOD_VERSION,
            **project_context(project),
        }
