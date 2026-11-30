"""Canonical source/target evidence for explicit legacy-to-v2 cutover."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

CUTOVER_RECEIPT_SCHEMA = "counterfoil-runtime-v2-cutover-receipt"
CUTOVER_META_KEY = "legacy_writer"
CUTOVER_META_VALUE = "disabled-by-runtime-v2-cutover"
CUTOVER_RECEIPT_KEY = "migration_receipt"
LEGACY_UNCERTAINTY = "Legacy status did not establish current truth or authority"
TARGET_SURFACES = ("records", "heads", "authorities", "retries", "edges")


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def digest_value(value: object) -> str:
    return digest_bytes(canonical_json(value).encode("utf-8"))


def load_legacy_rows(database: sqlite3.Connection) -> list[dict[str, Any]]:
    database.row_factory = sqlite3.Row
    exact_records: dict[tuple[str, int], str] = {}
    for write in database.execute("SELECT result FROM writes ORDER BY rowid"):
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
    for row in database.execute(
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
                "body_digest": digest_bytes(row["body"].encode("utf-8")),
                "links_json": row["links"],
                "links_digest": digest_bytes(row["links"].encode("utf-8")),
                "record_json": record_json,
                "record_digest": digest_bytes(record_json.encode("utf-8")),
                "created_at": row["created_at"],
            }
        )
    return result


def mapped_record(row: dict[str, Any], runtime_id: str) -> dict[str, Any]:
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
        "retry_key": "migration:"
        + digest_value({"id": row["id"], "revision": row["revision"]}),
        "recorded_at": row["created_at"],
        "scope": "project-common",
        "semantic_class": "knowledge" if row["kind"] == "learning" else "information",
        "provenance": provenance,
        "applicability": {},
        "uncertainty": [LEGACY_UNCERTAINTY],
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


def planned_edges(rows: list[dict[str, Any]], runtime_id: str) -> list[dict[str, Any]]:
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


def _surface(rows: list[list[object]]) -> dict[str, object]:
    return {"count": len(rows), "digest": digest_value(rows)}


def target_evidence_from_plan(
    records: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> dict[str, dict[str, object]]:
    record_rows: list[list[object]] = []
    authority_rows: list[list[object]] = []
    retry_rows: list[list[object]] = []
    heads: dict[str, list[object]] = {}
    for sequence, record in enumerate(records, start=1):
        revision = record["expected_revision"] + 1
        record_rows.append(
            [
                sequence,
                record["id"],
                revision,
                record["runtime_id"],
                record["scope"],
                record["semantic_class"],
                canonical_json(record["provenance"]),
                canonical_json(record["applicability"]),
                canonical_json(record["uncertainty"]),
                canonical_json(record["corrections"]),
                canonical_json(record["legacy"]),
                canonical_json(record["body"]),
                record["recorded_at"],
            ]
        )
        authority_rows.append([record["id"], revision, None, None, None])
        head_sequence = heads.get(record["id"], [None] * 6)[-1] or sequence
        heads[record["id"]] = [
            record["id"],
            revision,
            record["runtime_id"],
            record["scope"],
            record["semantic_class"],
            head_sequence,
        ]
        result = {
            key: record[key]
            for key in (
                "id",
                "runtime_id",
                "scope",
                "semantic_class",
                "provenance",
                "applicability",
                "uncertainty",
                "corrections",
                "body",
                "recorded_at",
            )
        }
        result["revision"] = revision
        result["legacy"] = record["legacy"]
        retry_rows.append([record["retry_key"], digest_value(record), canonical_json(result)])
    edge_rows = [
        [
            sequence,
            edge["runtime_id"],
            edge["source_ref"],
            edge["target_ref"],
            edge["kind"],
            canonical_json(edge["body"]),
        ]
        for sequence, edge in enumerate(edges, start=1)
    ]
    return {
        "records": _surface(record_rows),
        "heads": _surface([heads[key] for key in sorted(heads)]),
        "authorities": _surface(sorted(authority_rows)),
        "retries": _surface(sorted(retry_rows)),
        "edges": _surface(edge_rows),
    }


def target_evidence_from_legacy(
    database: sqlite3.Connection, runtime_id: str
) -> dict[str, dict[str, object]]:
    records, edges = planned_target_from_legacy(database, runtime_id)
    return target_evidence_from_plan(records, edges)


def planned_target_from_legacy(
    database: sqlite3.Connection, runtime_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = load_legacy_rows(database)
    return [mapped_record(row, runtime_id) for row in rows], planned_edges(rows, runtime_id)


def target_evidence_from_runtime(
    database: sqlite3.Connection,
    *,
    record_count: int,
    edge_count: int,
    retry_keys: tuple[str, ...],
) -> dict[str, dict[str, object]]:
    """Reconstruct the immutable migration prefix, excluding later v2 appends."""
    records = [
        list(row)
        for row in database.execute(
            "SELECT sequence, id, revision, runtime_id, scope, semantic_class, provenance, "
            "applicability, uncertainty, corrections, legacy, body, recorded_at "
            "FROM runtime_records WHERE sequence <= ? ORDER BY sequence",
            (record_count,),
        )
    ]
    heads: dict[str, list[object]] = {}
    for row in records:
        sequence, record_id, revision, runtime_id, scope, semantic_class = row[:6]
        first_sequence = heads.get(record_id, [None] * 6)[-1] or sequence
        heads[str(record_id)] = [
            record_id,
            revision,
            runtime_id,
            scope,
            semantic_class,
            first_sequence,
        ]
    authorities = [
        list(row)
        for row in database.execute(
            "SELECT a.id, a.revision, a.agent_id, a.invocation_id, a.owner_ref "
            "FROM runtime_record_authority a JOIN runtime_records r "
            "ON r.id=a.id AND r.revision=a.revision "
            "WHERE r.sequence <= ? ORDER BY a.id, a.revision",
            (record_count,),
        )
    ]
    retries: list[list[object]] = []
    if retry_keys:
        placeholders = ",".join("?" for _ in retry_keys)
        retries = [
            list(row)
            for row in database.execute(
                "SELECT retry_key, digest, result_json FROM runtime_retries "
                f"WHERE retry_key IN ({placeholders}) ORDER BY retry_key",
                retry_keys,
            )
        ]
    edges = [
        list(row)
        for row in database.execute(
            "SELECT sequence, runtime_id, source_ref, target_ref, kind, body "
            "FROM runtime_edges WHERE sequence <= ? ORDER BY sequence",
            (edge_count,),
        )
    ]
    return {
        "records": _surface(records),
        "heads": _surface([heads[key] for key in sorted(heads)]),
        "authorities": _surface(authorities),
        "retries": _surface(retries),
        "edges": _surface(edges),
    }


def valid_target_evidence(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == set(TARGET_SURFACES)
        and all(
            isinstance(surface, dict)
            and set(surface) == {"count", "digest"}
            and type(surface["count"]) is int
            and surface["count"] >= 0
            and isinstance(surface["digest"], str)
            and len(surface["digest"]) == 64
            and all(character in "0123456789abcdef" for character in surface["digest"])
            for surface in value.values()
        )
    )


__all__ = [
    "CUTOVER_META_KEY",
    "CUTOVER_META_VALUE",
    "CUTOVER_RECEIPT_KEY",
    "CUTOVER_RECEIPT_SCHEMA",
    "LEGACY_UNCERTAINTY",
    "canonical_json",
    "digest_bytes",
    "digest_value",
    "load_legacy_rows",
    "mapped_record",
    "planned_target_from_legacy",
    "planned_edges",
    "target_evidence_from_legacy",
    "target_evidence_from_plan",
    "target_evidence_from_runtime",
    "valid_target_evidence",
]
