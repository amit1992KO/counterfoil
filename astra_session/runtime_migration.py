"""Explicit, digest-bound migration from legacy project records to runtime v2."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from . import project as project_module
from .primitives import PrimitiveStore
from .project import (
    MANIFEST,
    RUNTIME_MIGRATION_PENDING,
    _write_text,
    project_lock,
    read_json,
    safe_path,
    state_directory_lock,
    validate_manifest,
    validate_method_document,
)
from .replica import load_replica
from .runtime_records import validate_v2_record
from .runtime_store import RuntimeStore
from .store import (
    DEFAULT_METHOD,
    RevisionConflict,
    atomic_json,
    now,
    session_root_generation,
    session_root_lock,
    state_root,
)

_SCHEMA = "astra-runtime-migration-v2"
_RUNTIME_DATABASE = ".astra/state/runtime-v2.db"
_METHOD_VERSION = "3.0.0"
_MAX_JOURNAL_BYTES = 20_000_000
_MAX_SESSION_BYTES = 20_000_000
_LEGACY_UNCERTAINTY = "Legacy status did not establish current truth or authority"
_CUTOVER_META_KEY = "legacy_writer"
_CUTOVER_META_VALUE = "disabled-by-runtime-v2-cutover"
_CUTOVER_RECEIPT_KEY = "migration_receipt"
_CUTOVER_RECEIPT_SCHEMA = "astra-runtime-v2-cutover-receipt"

_V2_WS05 = (
    "Record learning as classified, revisioned knowledge or experience with explicit "
    "provenance, applicability, uncertainty and corrections. Assess current evidence and "
    "structural fit for each requested use; classification never grants truth, ownership, "
    "authorization or permission. Preserve observed use and outcomes independently."
)

_OLD_CONTINUITY = (
    "Route a correction to the document or registry that owns it. A wiki entry alone is not a\n"
    "completed learning loop: identify the owning update, its review and a subsequent "
    "use that\n"
    "tests structural fit. Candidate, promoted, reused and validated are separate "
    "states. Project\n"
    "learning stays in this project unless the operator explicitly chooses to generalize it."
)
_NEW_CONTINUITY = (
    "Route a correction to the document or registry that owns it. A wiki entry alone is not a\n"
    "completed learning loop: identify the owning update, its review and a subsequent "
    "use that\n"
    "tests structural fit. Keep classification, provenance, applicability, uncertainty,\n"
    "corrections, observed use and outcomes separate. Project learning stays in this project\n"
    "unless the operator explicitly chooses to generalize it."
)
_OLD_GUIDE_TAIL = (
    "Citing or discussing an unpromoted candidate is not application, proven reuse or a "
    "promotion\n"
    "violation. Applying a candidate invokes its owner's promotion and structural-fit "
    "requirements.\n"
    "Checks happen on explicit requests, not automatically on every native tool use. Use\n"
    "`astra method upgrade` to preview changed defaults; adoption never upgrades existing "
    "policy."
)
_NEW_GUIDE_TAIL = (
    "Classification is descriptive and never grants authority. For each requested use, "
    "check the\n"
    "current evidence, applicability, uncertainty, corrections and governing owner "
    "independently.\n"
    "Checks happen on explicit requests, not automatically on every native tool use. Runtime\n"
    "contract migration remains an explicit digest-bound preview and apply operation."
)


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _digest(value: object) -> str:
    return _digest_bytes(_canonical(value))


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publication_checkpoint(_boundary: str) -> None:
    """Failure-injection seam; production execution intentionally does nothing."""


def _legacy_rows(database: Path, project_id: str) -> list[dict[str, Any]]:
    PrimitiveStore(database, project_id).validate()
    uri = database.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        exact_records: dict[tuple[str, int], str] = {}
        for write in connection.execute("SELECT result FROM writes ORDER BY rowid"):
            try:
                decoded = json.loads(write["result"])
                key = (decoded["id"], decoded["revision"])
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                raise ValueError("Legacy write receipt is invalid") from exc
            prior = exact_records.get(key)
            if prior is not None and prior != write["result"]:
                raise ValueError("Legacy write receipts disagree for one revision")
            exact_records[key] = write["result"]
        result: list[dict[str, Any]] = []
        for row in connection.execute(
            "SELECT id, revision, kind, body, links, created_at FROM records ORDER BY rowid"
        ):
            key = (row["id"], row["revision"])
            record_json = exact_records.get(key)
            if record_json is None:
                raise ValueError("Legacy revision lacks its exact write receipt")
            result.append(
                {
                    "id": row["id"],
                    "revision": row["revision"],
                    "kind": row["kind"],
                    "body_json": row["body"],
                    "body_digest": _digest_bytes(row["body"].encode("utf-8")),
                    "links_json": row["links"],
                    "links_digest": _digest_bytes(row["links"].encode("utf-8")),
                    "record_json": record_json,
                    "record_digest": _digest_bytes(record_json.encode("utf-8")),
                    "created_at": row["created_at"],
                }
            )
        return result
    finally:
        connection.close()


def _record_heads(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    heads: dict[str, dict[str, Any]] = {}
    for row in rows:
        prior = heads.get(row["id"])
        if prior is None or row["revision"] > prior["revision"]:
            heads[row["id"]] = {
                key: row[key]
                for key in (
                    "id",
                    "revision",
                    "kind",
                    "body_digest",
                    "links_digest",
                )
            }
    return [heads[key] for key in sorted(heads)]


def _assessment_inventory(database: Path) -> dict[str, Any]:
    uri = database.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        result: dict[str, Any] = {"assessments": [], "reviews": []}
        if "astra_assessments" in tables:
            result["assessments"] = [
                {"id": row[0], "digest": row[1]}
                for row in connection.execute(
                    "SELECT id, digest FROM astra_assessments ORDER BY id"
                )
            ]
        if "astra_assessment_reviews" in tables:
            result["reviews"] = [
                {"assessment_id": row[0], "digest": row[1]}
                for row in connection.execute(
                    "SELECT assessment_id, digest FROM astra_assessment_reviews "
                    "ORDER BY assessment_id"
                )
            ]
        return result
    finally:
        connection.close()


def _session_inventory(
    project: Path, session_root: Path | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    root = state_root(session_root)
    result: list[dict[str, Any]] = []
    omissions: list[dict[str, str]] = []
    sessions = root / "sessions"
    if not sessions.exists() and not sessions.is_symlink():
        return result, omissions
    if sessions.is_symlink() or not sessions.is_dir():
        return result, [{"surface": "saved-session", "path": "sessions", "reason": "unsafe"}]
    try:
        folders = sorted(sessions.iterdir(), key=lambda item: item.name)
    except OSError:
        return result, [
            {"surface": "saved-session", "path": "sessions", "reason": "unreadable"}
        ]
    for folder in folders:
        path = folder / "session.json"
        relative = f"sessions/{folder.name}/session.json"
        if folder.is_symlink() or not folder.is_dir():
            omissions.append({"surface": "saved-session", "path": relative, "reason": "unsafe"})
            continue
        if not path.exists() and not path.is_symlink():
            omissions.append(
                {"surface": "saved-session", "path": relative, "reason": "incomplete"}
            )
            continue
        if path.is_symlink() or not path.is_file():
            omissions.append({"surface": "saved-session", "path": relative, "reason": "unsafe"})
            continue
        try:
            if path.stat().st_size > _MAX_SESSION_BYTES:
                raise ValueError("oversized")
            raw = path.read_bytes()
            value = json.loads(raw)
            if (
                not isinstance(value, dict)
                or value.get("id") != folder.name
                or not isinstance(value.get("project"), str)
                or type(value.get("method_revision")) is not int
            ):
                raise ValueError("shape")
        except OSError:
            omissions.append(
                {"surface": "saved-session", "path": relative, "reason": "unreadable"}
            )
            continue
        except (UnicodeError, json.JSONDecodeError, ValueError):
            omissions.append(
                {"surface": "saved-session", "path": relative, "reason": "malformed"}
            )
            continue
        try:
            saved_project = Path(value["project"]).expanduser().resolve(strict=True)
        except (OSError, ValueError):
            omissions.append(
                {
                    "surface": "saved-session",
                    "path": relative,
                    "reason": "unresolved-project",
                }
            )
            continue
        if not saved_project.is_dir():
            omissions.append(
                {
                    "surface": "saved-session",
                    "path": relative,
                    "reason": "unresolved-project",
                }
            )
            continue
        if saved_project != project:
            continue
        result.append(
            {
                "id": value["id"],
                "binding": (
                    "project" if value.get("method_source") == "project" else "legacy-session"
                ),
                "project_id": value.get("project_id"),
                "method_revision": value.get("method_revision"),
                "method_digest": value.get("method_digest"),
                "bytes": len(raw),
                "digest": _digest_bytes(raw),
            }
        )
    return sorted(result, key=lambda item: item["id"]), omissions


def _owner_inventory(project: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for kind, binding in sorted(manifest["bindings"].items()):
        entry = {"primitive": kind, **binding}
        if binding["kind"] == "files":
            path = safe_path(project, binding["path"])
            if path.is_file() and not path.is_symlink():
                raw = path.read_bytes()
                entry.update(
                    compatibility="unsupported-v2-owner-mapping",
                    digest=_digest_bytes(raw),
                    bytes=len(raw),
                )
            else:
                entry["compatibility"] = "unavailable"
        else:
            entry["compatibility"] = "migrate-local-fallback"
        result.append(entry)
    return result


def _target_policy(
    project: Path, manifest: dict[str, Any], replica_id: str, runtime_id: str
) -> tuple[dict[str, str], list[str]]:
    method_path = safe_path(project, manifest["method_file"])
    guide_path = safe_path(project, manifest["guide_file"])
    method_raw = method_path.read_bytes()
    guide_raw = guide_path.read_bytes()
    method = json.loads(method_raw)
    validate_method_document(method)
    guide = guide_raw.decode("utf-8")
    conflicts: list[str] = []
    if method["method"] != DEFAULT_METHOD:
        conflicts.append("Customized method clauses require an exact operator-reviewed v2 diff")
    if _OLD_CONTINUITY not in guide or _OLD_GUIDE_TAIL not in guide:
        conflicts.append("Customized method guide requires an exact operator-reviewed v2 diff")
    if conflicts:
        return {}, conflicts
    revised_method = dict(method["method"])
    revised_method["WS05"] = _V2_WS05
    revision = method["revision"] + 1
    method["revision"] = revision
    method["method"] = revised_method
    method["history"].append(
        {
            "revision": revision,
            "method": revised_method,
            "reason": "Explicit migration to runtime record contract v2",
            "at": manifest["created_at"],
        }
    )
    validate_method_document(method)
    revised_guide = guide.replace(_OLD_CONTINUITY, _NEW_CONTINUITY, 1).replace(
        _OLD_GUIDE_TAIL, _NEW_GUIDE_TAIL, 1
    )
    revised_manifest = {
        **manifest,
        "method_version": _METHOD_VERSION,
        "runtime_contract": {
            "schema": "astra-runtime-v2",
            "record_schema": 2,
            "replica_id": replica_id,
            "runtime_id": runtime_id,
            "database": _RUNTIME_DATABASE,
            "legacy_database": manifest["database"],
        },
    }
    validate_manifest(project, revised_manifest)
    return (
        {
            manifest["method_file"]: json.dumps(method, ensure_ascii=False, indent=2) + "\n",
            manifest["guide_file"]: revised_guide,
            MANIFEST: json.dumps(revised_manifest, ensure_ascii=False, indent=2) + "\n",
        },
        conflicts,
    )


def _file_change(before: bytes, after: bytes) -> dict[str, object]:
    return {
        "before": before.decode("utf-8"),
        "before_digest": _digest_bytes(before),
        "after": after.decode("utf-8"),
        "after_digest": _digest_bytes(after),
    }


def _preview(project: Path, session_root: Path | None = None) -> dict[str, Any]:
    manifest = project_module.load_project(project)
    if manifest.get("runtime_contract", {}).get("schema") == "astra-runtime-v2":
        value = {
            "schema": _SCHEMA,
            "ready": True,
            "already_current": True,
            "project_id": manifest["project_id"],
            "replica_id": manifest["runtime_contract"]["replica_id"],
        }
        return {**value, "expected_digest": _digest(value)}
    conflicts: list[str] = []
    identity_path = safe_path(project, ".astra/state/replica.json")
    if not identity_path.exists() and not identity_path.is_symlink():
        conflicts.append(
            "Replica identity is absent; initialize the checkout replica before "
            "migration preview"
        )
        replica_id = None
        replica_raw = None
    else:
        identity = load_replica(project, expected_project_id=manifest["project_id"])
        replica_id = identity.replica_id
        replica_raw = identity_path.read_bytes()
    runtime_database = safe_path(project, _RUNTIME_DATABASE)
    if runtime_database.exists() or runtime_database.is_symlink():
        conflicts.append(
            "Unjournaled runtime-v2.db exists; preserve it and reconcile explicitly"
        )
    legacy_database = safe_path(project, manifest["database"])
    legacy_raw = legacy_database.read_bytes()
    rows = _legacy_rows(legacy_database, manifest["project_id"])
    heads = _record_heads(rows)
    owners = _owner_inventory(project, manifest)
    unsupported = [item for item in owners if item["compatibility"] != "migrate-local-fallback"]
    omissions: list[dict[str, str]] = [
        {
            "surface": "external-owner",
            "owner": item["primitive"],
            "reason": item["compatibility"],
        }
        for item in unsupported
    ]
    if unsupported:
        conflicts.append(
            "External owner mappings require an explicit compatible v2 adapter: "
            + ", ".join(item["primitive"] for item in unsupported)
        )
    sessions, session_omissions = _session_inventory(project, session_root)
    omissions.extend(session_omissions)
    if session_omissions:
        conflicts.append(
            "Incomplete, malformed, unreadable, unsafe, or unresolved saved session files "
            "require explicit recovery before cutover"
        )
    runtime_id = f"runtime:{replica_id}" if replica_id is not None else None
    planned_records = (
        [_mapped_record(row, runtime_id) for row in rows] if runtime_id is not None else []
    )
    planned_edges = _planned_edges(rows, runtime_id) if runtime_id is not None else []
    targets: dict[str, str] = {}
    if replica_id is not None:
        targets, policy_conflicts = _target_policy(project, manifest, replica_id, runtime_id)
        conflicts.extend(policy_conflicts)
    files = {
        name: _file_change(safe_path(project, name).read_bytes(), after.encode("utf-8"))
        for name, after in targets.items()
    }
    plan: dict[str, Any] = {
        "schema": _SCHEMA,
        "project_id": manifest["project_id"],
        "replica_id": replica_id,
        "runtime_id": runtime_id,
        "replica": (
            None
            if replica_raw is None
            else {
                "bytes": replica_raw.decode("utf-8"),
                "size": len(replica_raw),
                "digest": _digest_bytes(replica_raw),
            }
        ),
        "source_versions": {
            "primitive_schema": 1,
            "record_contract": 1,
            "method_version": manifest["method_version"],
            "method_revision": read_json(
                safe_path(project, manifest["method_file"]), 2_000_000
            )["revision"],
            "legacy_database_digest": _digest_bytes(legacy_raw),
            "legacy_database_bytes": len(legacy_raw),
            "manifest_digest": _digest_bytes(safe_path(project, MANIFEST).read_bytes()),
        },
        "record_heads": heads,
        "record_revisions": len(rows),
        "planned_records": planned_records,
        "planned_edges": planned_edges,
        "session_root": str(state_root(session_root)),
        "session_generation": session_root_generation(state_root(session_root)),
        "sessions": sessions,
        "assessments": _assessment_inventory(legacy_database),
        "owners": owners,
        "omissions": omissions,
        "identity_map": {row["id"]: row["id"] for row in heads},
        "files": files,
        "publication_order": [
            _RUNTIME_DATABASE,
            *[
                f"record:{record['id']}@{record['expected_revision'] + 1}"
                for record in planned_records
            ],
            *[
                f"edge:{edge['source_ref']}:{edge['kind']}:{edge['target_ref']}"
                for edge in planned_edges
            ],
            "cutover-receipt",
            manifest["method_file"],
            manifest["guide_file"],
            MANIFEST,
        ],
        "conflicts": conflicts,
        "ready": not conflicts,
    }
    return {**plan, "expected_digest": _digest(plan)}


def preview_runtime_migration(project: Path, session_root: Path | None = None) -> dict:
    selected = project.expanduser().resolve(strict=True)
    sessions = state_root(session_root)
    with project_lock(selected, write=False):
        with state_directory_lock(safe_path(selected, ".astra/state"), write=False):
            with session_root_lock(sessions, write=False):
                return _preview(selected, sessions)


def _journal_from_preview(preview: dict[str, Any]) -> dict[str, Any]:
    return {
        **preview,
        "cursor": {
            "phase": "journaled",
            "database": False,
            "record_index": 0,
            "edge_index": 0,
            "cutover": False,
            "method": False,
            "guide": False,
            "manifest": False,
        },
        "journaled_at": now(),
    }


def _save_journal(path: Path, journal: dict[str, Any]) -> None:
    journal["cursor_digest"] = _digest(
        {"expected_digest": journal["expected_digest"], "cursor": journal["cursor"]}
    )
    if len(_canonical(journal)) > _MAX_JOURNAL_BYTES:
        raise ValueError("Runtime migration journal exceeds the 20 MB bound")
    atomic_json(path, journal)
    _sync_directory(path.parent)


def _cutover_receipt(journal: dict[str, Any]) -> dict[str, Any]:
    manifest = json.loads(journal["files"][MANIFEST]["before"])
    return {
        "schema": _CUTOVER_RECEIPT_SCHEMA,
        "status": "complete",
        "plan_digest": journal["expected_digest"],
        "project_id": journal["project_id"],
        "replica_id": journal["replica_id"],
        "runtime_id": journal["runtime_id"],
        "entity_created_at": manifest["created_at"],
        "record_revisions": len(journal["planned_records"]),
        "edge_count": len(journal["planned_edges"]),
    }


def _verify_replica(project: Path, journal: dict[str, Any]) -> None:
    pinned = journal.get("replica")
    if not isinstance(pinned, dict) or set(pinned) != {"bytes", "size", "digest"}:
        raise ValueError("Runtime migration journal lacks exact replica identity bytes")
    identity = load_replica(project, expected_project_id=journal["project_id"])
    if identity.replica_id != journal.get("replica_id"):
        raise RevisionConflict("Replica identity changed during runtime migration")
    raw = safe_path(project, ".astra/state/replica.json").read_bytes()
    if (
        raw != pinned["bytes"].encode("utf-8")
        or len(raw) != pinned["size"]
        or _digest_bytes(raw) != pinned["digest"]
    ):
        raise RevisionConflict("Replica identity bytes changed during runtime migration")


def _verify_journal(project: Path, journal: dict[str, Any], expected_digest: str) -> None:
    if journal.get("schema") != _SCHEMA:
        raise ValueError("Unknown runtime migration recovery journal")
    if journal.get("expected_digest") != expected_digest:
        raise RevisionConflict(
            "Recovery requires the interrupted migration's original expected digest"
        )
    pinned_plan = {
        key: value
        for key, value in journal.items()
        if key not in {"cursor", "cursor_digest", "expected_digest", "journaled_at"}
    }
    if _digest(pinned_plan) != expected_digest:
        raise ValueError(
            "Runtime migration journal integrity mismatch; preserve it and reconcile"
        )
    if journal.get("cursor_digest") != _digest(
        {"expected_digest": expected_digest, "cursor": journal.get("cursor")}
    ):
        raise ValueError("Runtime migration cursor integrity mismatch; preserve the journal")
    _verify_replica(project, journal)
    manifest_change = journal.get("files", {}).get(MANIFEST)
    if not isinstance(manifest_change, dict):
        raise ValueError("Runtime migration journal lacks exact manifest bytes")
    before_manifest = json.loads(manifest_change["before"])
    if before_manifest.get("project_id") != journal.get("project_id"):
        raise ValueError("Runtime migration journal project identity mismatch")
    expected_files = {
        before_manifest.get("method_file"),
        before_manifest.get("guide_file"),
        MANIFEST,
    }
    if set(journal["files"]) != expected_files or None in expected_files:
        raise ValueError("Runtime migration journal file inventory is invalid")
    legacy_path = safe_path(project, before_manifest["database"])
    raw = legacy_path.read_bytes()
    source_versions = journal.get("source_versions", {})
    if _digest_bytes(raw) != source_versions.get("legacy_database_digest") or len(
        raw
    ) != source_versions.get("legacy_database_bytes"):
        raise RevisionConflict(
            "Legacy records changed after migration preview; preserve the journal and reconcile"
        )
    rows = _legacy_rows(legacy_path, journal["project_id"])
    if _record_heads(rows) != journal.get("record_heads"):
        raise RevisionConflict("Legacy record heads changed after migration preview")
    for name, change in journal["files"].items():
        if not isinstance(change, dict):
            raise ValueError("Invalid runtime migration file pin")
        actual = safe_path(project, name).read_bytes()
        allowed = {
            change["before_digest"]: change["before"].encode("utf-8"),
            change["after_digest"]: change["after"].encode("utf-8"),
        }
        digest = _digest_bytes(actual)
        if digest not in allowed or actual != allowed[digest]:
            raise RevisionConflict(
                f"{name} changed outside migration; preserve the journal and reconcile"
            )
    session_root = journal.get("session_root")
    if not isinstance(session_root, str):
        raise ValueError("Runtime migration journal lacks the pinned session root")
    sessions, omissions = _session_inventory(project, Path(session_root))
    if omissions:
        raise RevisionConflict(
            "Saved-session files became incomplete, malformed, unreadable, unsafe, or "
            "unresolved; preserve the journal"
        )
    if sessions != journal.get("sessions") or session_root_generation(
        Path(session_root)
    ) != journal.get("session_generation"):
        raise RevisionConflict(
            "Saved-session inventory changed after migration preview; preserve the journal"
        )


def _mapped_record(row: dict[str, Any], runtime_id: str) -> dict[str, Any]:
    body = json.loads(row["body_json"])
    evidence = body.get("evidence", [])
    provenance = (
        list(dict.fromkeys(evidence))
        if isinstance(evidence, list) and all(isinstance(item, str) for item in evidence)
        else []
    )
    return {
        "id": row["id"],
        "runtime_id": runtime_id,
        "expected_revision": row["revision"] - 1,
        "retry_key": "migration:" + _digest({"id": row["id"], "revision": row["revision"]}),
        "scope": "project-common",
        "semantic_class": "knowledge" if row["kind"] == "learning" else "information",
        "provenance": provenance,
        "applicability": {},
        "uncertainty": [_LEGACY_UNCERTAINTY],
        "corrections": [],
        "legacy": {
            "schema": "v1",
            "status": body.get("status"),
            "body": body,
            "source_body_bytes": row["body_json"],
            "source_body_digest": row["body_digest"],
            "source_record_bytes": row["record_json"],
            "source_record_digest": row["record_digest"],
        },
        "body": {
            "kind": row["kind"],
            "source_record": f"{row['id']}@{row['revision']}",
        },
    }


def _planned_edges(rows: list[dict[str, Any]], runtime_id: str) -> list[dict[str, Any]]:
    return [
        {
            "runtime_id": runtime_id,
            "source_ref": f"{row['id']}@{row['revision']}",
            "target_ref": link["target"],
            "kind": link["relation"],
            "body": {"legacy_schema": "v1"},
        }
        for row in rows
        for link in json.loads(row["links_json"])
    ]


def _publish_file(project: Path, name: str, change: dict[str, Any]) -> None:
    path = safe_path(project, name)
    actual = path.read_bytes()
    before = change["before"].encode("utf-8")
    after = change["after"].encode("utf-8")
    if actual == after:
        return
    if actual != before:
        raise RevisionConflict(f"{name} changed during runtime migration")
    _write_text(path, change["after"])
    _sync_directory(path.parent)


def _planned_record_projection(record: dict[str, Any]) -> dict[str, Any]:
    value = validate_v2_record(record)
    return {
        "id": value["id"],
        "revision": value["expected_revision"] + 1,
        "runtime_id": value["runtime_id"],
        "scope": value["scope"],
        "semantic_class": value["semantic_class"],
        "provenance": value["provenance"],
        "applicability": value["applicability"],
        "uncertainty": value["uncertainty"],
        "corrections": value["corrections"],
        "legacy": value.get("legacy"),
        "body": value["body"],
    }


def _stored_record_projection(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "revision": row["revision"],
        "runtime_id": row["runtime_id"],
        "scope": row["scope"],
        "semantic_class": row["semantic_class"],
        "provenance": json.loads(row["provenance"]),
        "applicability": json.loads(row["applicability"]),
        "uncertainty": json.loads(row["uncertainty"]),
        "corrections": json.loads(row["corrections"]),
        "legacy": None if row["legacy"] is None else json.loads(row["legacy"]),
        "body": json.loads(row["body"]),
    }


def _expected_retry_result(
    planned: dict[str, Any], stored: sqlite3.Row, authority: tuple[Any, ...]
) -> str:
    projected = _planned_record_projection(planned)
    result = {
        key: projected[key]
        for key in (
            "id",
            "revision",
            "runtime_id",
            "scope",
            "semantic_class",
            "provenance",
            "applicability",
            "uncertainty",
            "corrections",
            "body",
        )
    }
    result["recorded_at"] = stored["recorded_at"]
    for key, value in zip(
        ("agent_id", "invocation_id", "owner_ref"), authority[2:], strict=True
    ):
        if value is not None:
            result[key] = value
    if projected["legacy"] is not None:
        result["legacy"] = projected["legacy"]
    return _canonical(result).decode("utf-8")


def _verify_runtime_prefix(
    store: RuntimeStore,
    journal_path: Path,
    journal: dict[str, Any],
    *,
    require_complete: bool = False,
) -> None:
    planned_records = journal.get("planned_records")
    planned_edges = journal.get("planned_edges")
    cursor = journal.get("cursor")
    if (
        not isinstance(planned_records, list)
        or not isinstance(planned_edges, list)
        or not isinstance(cursor, dict)
    ):
        raise ValueError("Runtime migration journal lacks its canonical logical target")
    record_index = cursor.get("record_index")
    edge_index = cursor.get("edge_index")
    if (
        type(record_index) is not int
        or not 0 <= record_index <= len(planned_records)
        or type(edge_index) is not int
        or not 0 <= edge_index <= len(planned_edges)
    ):
        raise ValueError("Invalid runtime migration publication cursor")
    expected_records = [_planned_record_projection(record) for record in planned_records]
    expected_edges = [
        {
            "runtime_id": edge["runtime_id"],
            "source_ref": edge["source_ref"],
            "target_ref": edge["target_ref"],
            "kind": edge["kind"],
            "body": edge["body"],
        }
        for edge in planned_edges
    ]
    changed = False
    with store.transaction() as db:
        metadata = dict(db.execute("SELECT key, value FROM runtime_meta"))
        entity_rows = db.execute(
            "SELECT runtime_id, entity_id, kind, owner_json, state, created_at "
            "FROM runtime_entities "
            "ORDER BY runtime_id"
        ).fetchall()
        receipt = _cutover_receipt(journal)
        expected_entity = (
            journal["runtime_id"],
            journal["project_id"],
            "project",
            _canonical({"manifest": MANIFEST}).decode("utf-8"),
            "active",
            receipt["entity_created_at"],
        )
        database_published = [tuple(row) for row in entity_rows] == [expected_entity]
        if cursor.get("database"):
            if not database_published:
                raise RevisionConflict("Published runtime database identity changed")
        elif database_published:
            cursor.update(phase="database", database=True)
            changed = True
        elif entity_rows:
            raise RevisionConflict("Published runtime database identity is incomplete")

        expected_receipt = _canonical(receipt).decode("utf-8")
        cutover_published = (
            metadata.get(_CUTOVER_META_KEY) == _CUTOVER_META_VALUE
            and metadata.get(_CUTOVER_RECEIPT_KEY) == expected_receipt
        )
        if cursor.get("cutover"):
            if not cutover_published:
                raise RevisionConflict("Published runtime cutover receipt changed")
        elif cutover_published:
            cursor.update(phase="cutover", cutover=True)
            changed = True
        elif (
            metadata.get(_CUTOVER_META_KEY) is not None
            or metadata.get(_CUTOVER_RECEIPT_KEY) is not None
        ):
            raise RevisionConflict("Published runtime cutover receipt is incomplete")

        stored_rows = db.execute(
            "SELECT id, revision, runtime_id, scope, semantic_class, provenance, "
            "applicability, uncertainty, corrections, legacy, body, sequence, recorded_at "
            "FROM runtime_records ORDER BY sequence"
        ).fetchall()
        actual_records = [_stored_record_projection(row) for row in stored_rows]
        if actual_records == expected_records[: record_index + 1] and len(
            actual_records
        ) == record_index + 1 <= len(expected_records):
            record_index += 1
            cursor.update(phase="records", record_index=record_index)
            changed = True
        elif actual_records != expected_records[:record_index]:
            raise RevisionConflict("Published runtime record prefix changed")

        authority = [
            tuple(row)
            for row in db.execute(
                "SELECT id, revision, agent_id, invocation_id, owner_ref "
                "FROM runtime_record_authority ORDER BY id, revision"
            )
        ]
        expected_authority = sorted(
            (record["id"], record["revision"], None, None, None) for record in actual_records
        )
        if authority != expected_authority:
            raise RevisionConflict("Published runtime record authority changed")
        expected_heads: dict[str, tuple[Any, ...]] = {}
        for row, projected in zip(stored_rows, actual_records, strict=True):
            sequence = (
                expected_heads[projected["id"]][-1]
                if projected["id"] in expected_heads
                else row["sequence"]
            )
            expected_heads[projected["id"]] = (
                projected["id"],
                projected["revision"],
                projected["runtime_id"],
                projected["scope"],
                projected["semantic_class"],
                sequence,
            )
        heads = [
            tuple(row)
            for row in db.execute(
                "SELECT id, revision, runtime_id, scope, semantic_class, sequence "
                "FROM runtime_heads ORDER BY id"
            )
        ]
        if heads != [expected_heads[key] for key in sorted(expected_heads)]:
            raise RevisionConflict("Published runtime heads changed")
        retry_rows = [
            tuple(row)
            for row in db.execute(
                "SELECT retry_key, digest, result_json FROM runtime_retries ORDER BY retry_key"
            )
        ]
        authority_by_record = {(row[0], row[1]): row for row in authority}
        expected_retries = sorted(
            (
                record["retry_key"],
                _digest(validate_v2_record(record)),
                _expected_retry_result(
                    record,
                    stored,
                    authority_by_record[(stored["id"], stored["revision"])],
                ),
            )
            for record, stored in zip(planned_records[:record_index], stored_rows, strict=True)
        )
        if retry_rows != expected_retries:
            raise RevisionConflict("Published runtime retry receipts changed")

        edge_rows = db.execute(
            "SELECT runtime_id, source_ref, target_ref, kind, body "
            "FROM runtime_edges ORDER BY sequence"
        ).fetchall()
        actual_edges = [
            {
                "runtime_id": row["runtime_id"],
                "source_ref": row["source_ref"],
                "target_ref": row["target_ref"],
                "kind": row["kind"],
                "body": json.loads(row["body"]),
            }
            for row in edge_rows
        ]
        if actual_edges == expected_edges[: edge_index + 1] and len(
            actual_edges
        ) == edge_index + 1 <= len(expected_edges):
            edge_index += 1
            cursor.update(phase="edges", edge_index=edge_index)
            changed = True
        elif actual_edges != expected_edges[:edge_index]:
            raise RevisionConflict("Published runtime edge prefix changed")
        for table in ("runtime_structure", "runtime_invocations", "runtime_messages"):
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
                raise RevisionConflict("Runtime migration logical target has unexpected state")
    if require_complete and (
        not cursor.get("database")
        or record_index != len(planned_records)
        or edge_index != len(planned_edges)
    ):
        raise RevisionConflict("Runtime migration logical target is incomplete")
    if changed:
        _save_journal(journal_path, journal)


def _resume(project: Path, journal_path: Path, journal: dict[str, Any]) -> dict:
    manifest = json.loads(journal["files"][MANIFEST]["before"])
    runtime_database = safe_path(project, _RUNTIME_DATABASE)
    store = RuntimeStore(
        runtime_database,
        journal["project_id"],
        journal["replica_id"],
        migration_owner=True,
    )
    if not runtime_database.exists():
        store.initialize_empty_for_migration()
    else:
        with store.transaction():
            pass
    _verify_runtime_prefix(store, journal_path, journal)
    if not journal["cursor"].get("database"):
        with store.transaction(write=True) as db:
            db.execute(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    journal["runtime_id"],
                    journal["project_id"],
                    "project",
                    _canonical({"manifest": MANIFEST}).decode("utf-8"),
                    "active",
                    manifest["created_at"],
                ),
            )
        journal["cursor"].update(phase="database", database=True)
        _save_journal(journal_path, journal)
        _publication_checkpoint("after-runtime-database")

    planned_records = journal["planned_records"]
    start = journal["cursor"]["record_index"]
    for index, record in enumerate(planned_records[start:], start=start):
        with store.transaction(write=True) as db:
            store.put_record_in_transaction(db, record)
        journal["cursor"].update(phase="records", record_index=index + 1)
        _save_journal(journal_path, journal)
        _publication_checkpoint(
            f"after-mapped-head:{record['id']}@{record['expected_revision'] + 1}"
        )

    planned_edges = journal["planned_edges"]
    edge_start = journal["cursor"]["edge_index"]
    for index, edge in enumerate(planned_edges[edge_start:], start=edge_start):
        with store.transaction(write=True) as db:
            store.append_edge_in_transaction(db, **edge)
        journal["cursor"].update(phase="edges", edge_index=index + 1)
        _save_journal(journal_path, journal)
        _publication_checkpoint(
            f"after-mapped-edge:{edge['source_ref']}:{edge['kind']}:{edge['target_ref']}"
        )

    _verify_runtime_prefix(store, journal_path, journal, require_complete=True)
    if not journal["cursor"].get("cutover"):
        with store.transaction(write=True) as db:
            db.executemany(
                "INSERT INTO runtime_meta(key, value) VALUES (?, ?)",
                (
                    (_CUTOVER_META_KEY, _CUTOVER_META_VALUE),
                    (
                        _CUTOVER_RECEIPT_KEY,
                        _canonical(_cutover_receipt(journal)).decode("utf-8"),
                    ),
                ),
            )
        journal["cursor"].update(phase="cutover", cutover=True)
        _save_journal(journal_path, journal)
        _publication_checkpoint("after-cutover-receipt")

    method_name = manifest["method_file"]
    guide_name = manifest["guide_file"]
    if not journal["cursor"].get("method"):
        _publish_file(project, method_name, journal["files"][method_name])
        journal["cursor"].update(phase="method", method=True)
        _save_journal(journal_path, journal)
        _publication_checkpoint("after-method")
    if not journal["cursor"].get("guide"):
        _publish_file(project, guide_name, journal["files"][guide_name])
        journal["cursor"].update(phase="guide", guide=True)
        _save_journal(journal_path, journal)
        _publication_checkpoint("after-guide")
    if not journal["cursor"].get("manifest"):
        _verify_replica(project, journal)
        _verify_runtime_prefix(store, journal_path, journal, require_complete=True)
        if not journal["cursor"].get("cutover"):
            raise RevisionConflict("Runtime migration cutover receipt is incomplete")
        if not journal["cursor"].get("method") or not journal["cursor"].get("guide"):
            raise RevisionConflict("Runtime migration policy target is incomplete")
        _publish_file(project, MANIFEST, journal["files"][MANIFEST])
        journal["cursor"].update(phase="manifest", manifest=True)
        _save_journal(journal_path, journal)
        _publication_checkpoint("after-manifest")
    _publication_checkpoint("before-journal-removal")
    journal_path.unlink()
    _sync_directory(journal_path.parent)
    final_manifest = project_module.load_project(project)
    return {
        "schema": _SCHEMA,
        "applied": True,
        "project_id": final_manifest["project_id"],
        "replica_id": journal["replica_id"],
        "runtime_id": journal["runtime_id"],
        "record_revisions": len(planned_records),
        "runtime_database_digest": _digest_bytes(runtime_database.read_bytes()),
    }


def apply_runtime_migration(
    project: Path, expected_digest: str, session_root: Path | None = None
) -> dict:
    if (
        not isinstance(expected_digest, str)
        or len(expected_digest) != 64
        or any(character not in "0123456789abcdef" for character in expected_digest)
    ):
        raise ValueError("Apply requires the preview's exact expected digest")
    selected = project.expanduser().resolve(strict=True)
    sessions = state_root(session_root)
    with project_lock(selected):
        with state_directory_lock(safe_path(selected, ".astra/state")):
            journal_path = safe_path(selected, RUNTIME_MIGRATION_PENDING)
            if journal_path.exists() or journal_path.is_symlink():
                journal = read_json(journal_path, _MAX_JOURNAL_BYTES)
                pinned_value = journal.get("session_root")
                if not isinstance(pinned_value, str):
                    raise ValueError("Runtime migration journal lacks the pinned session root")
                pinned_sessions = Path(pinned_value).expanduser().absolute()
                if sessions != pinned_sessions:
                    raise RevisionConflict(
                        "Recovery requires the migration journal's pinned session root"
                    )
                with session_root_lock(pinned_sessions):
                    _verify_journal(selected, journal, expected_digest)
                    return _resume(selected, journal_path, journal)
            with session_root_lock(sessions):
                preview = _preview(selected, sessions)
                if preview["expected_digest"] != expected_digest:
                    raise RevisionConflict(
                        "Migration digest mismatch; project changed since preview, "
                        "reload the preview"
                    )
                if preview.get("already_current"):
                    return {**preview, "applied": False}
                if not preview["ready"]:
                    raise RevisionConflict("; ".join(preview["conflicts"]))
                _publication_checkpoint("before-journal")
                journal = _journal_from_preview(preview)
                _save_journal(journal_path, journal)
                _verify_journal(selected, journal, expected_digest)
                return _resume(selected, journal_path, journal)


__all__ = ["apply_runtime_migration", "preview_runtime_migration"]
