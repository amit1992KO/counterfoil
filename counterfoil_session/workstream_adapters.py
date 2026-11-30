"""Explicit, read-only schemas for file and fallback primitive projection."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from .assessment_sources import encoded
from .observer import _safe_text
from .owner_config import work_entries
from .primitives import FIELDS, IDENTIFIER, validate_record

HANDOFF_ENVELOPE_SCHEMA = "counterfoil-handoff-v1"
HANDOFF_RECORD_SCHEMA = "counterfoil-handoff-record-v1"
SCHEMA_KIND = {f"counterfoil-{kind}-v1": kind for kind in FIELDS if kind != "handoff"}
SCHEMA_KIND[HANDOFF_ENVELOPE_SCHEMA] = "handoff"
SCHEMA_KIND[HANDOFF_RECORD_SCHEMA] = "handoff"
KIND_WS = {
    "work": "WS01",
    "evidence": "WS00",
    "claim": "WS00",
    "inquiry": "WS02",
    "change": "WS03",
    "handoff": "WS04",
    "learning": "WS05",
    "review": "WS01",
    "reuse": "WS05",
    "resource": "WS03",
}
_LABEL_FIELDS = {
    "work": ("title", "outcome", "work_id"),
    "evidence": ("title", "source"),
    "claim": ("title", "statement", "text"),
    "inquiry": ("title", "question"),
    "change": ("title", "current", "classification"),
    "handoff": ("title", "next_action", "assessment_id"),
    "learning": ("title", "lesson"),
    "review": ("title", "verdict"),
    "reuse": ("title", "result"),
    "resource": ("title", "operation"),
}


@dataclass(frozen=True)
class AdaptedOwner:
    kind: str
    owner_ref: str
    body: dict[str, Any]
    source_pin: dict[str, Any]
    label: str
    summary: str

    @property
    def workstream(self) -> str:
        return KIND_WS[self.kind]


def _label(kind: str, body: dict[str, Any], owner_ref: str) -> tuple[str, str]:
    value = next(
        (
            body[field]
            for field in _LABEL_FIELDS[kind]
            if isinstance(body.get(field), str) and body[field].strip()
        ),
        owner_ref,
    )
    summary = _safe_text(value, 500)
    return f"{kind.title()}: {summary}", summary


_PACKET_FIELDS = frozenset(
    {
        "schema",
        "budget",
        "declared_bytes",
        "digest",
        "project_id",
        "work_ref",
        "assessment_id",
        "assessment_digest",
        "method_digest",
        "method_revision",
        "source_versions",
        "review",
        "limits",
        "metadata",
        "assessment",
        "evidence",
        "omissions",
    }
)


def _handoff_source_copies_match(value: dict[str, Any]) -> bool:
    """Match admitted and omitted evidence to the packet's captured pins."""
    pins_by_ref: dict[str, dict[str, Any]] = {}
    for pin in value["source_versions"]:
        if not isinstance(pin, dict):
            return False
        kind = pin.get("kind")
        if kind == "log":
            continue  # Native log pins have events, not evidence entries.
        if kind == "file":
            ref = pin.get("path")
        elif kind == "record" or kind == "legacy":
            identifier = pin.get("id")
            ref = f"{kind}:{identifier}" if isinstance(identifier, str) else None
        else:
            return False
        if not isinstance(ref, str) or not ref or ref in pins_by_ref:
            return False
        pins_by_ref[ref] = pin

    accounted: set[str] = set()
    for item in value["evidence"]:
        ref = item.get("ref")
        if (
            not isinstance(ref, str)
            or ref in accounted
            or ref not in pins_by_ref
            or item.get("source_version") != pins_by_ref[ref]
        ):
            return False
        accounted.add(ref)
    for item in value["omissions"]:
        ref = item.get("path")
        if (
            not isinstance(ref, str)
            or ref in accounted
            or ref not in pins_by_ref
            or pins_by_ref[ref].get("kind") != "file"
            or item.get("sha256") != pins_by_ref[ref].get("sha256")
            or item.get("mandatory") is not False
        ):
            return False
        accounted.add(ref)
    return accounted == set(pins_by_ref)


def _valid_handoff_envelope(value: dict[str, Any]) -> bool:
    """Recognize a review-bound packet shape without claiming review freshness."""
    if set(value) != _PACKET_FIELDS:
        return False
    budget, size = value["budget"], value["declared_bytes"]
    if (
        type(budget) is not int
        or not 1 <= budget <= 32_000_000
        or type(size) is not int
        or not 1 <= size <= budget
        or not isinstance(value["project_id"], str)
        or not value["project_id"]
        or not isinstance(value["work_ref"], str)
        or not value["work_ref"].startswith(("file:", "record:"))
        or len(value["work_ref"]) > 700
        or not isinstance(value["assessment_id"], str)
        or re.fullmatch(r"assessment:[a-f0-9]{32}", value["assessment_id"]) is None
        or any(
            not isinstance(value[key], str) or re.fullmatch(r"[a-f0-9]{64}", value[key]) is None
            for key in ("digest", "assessment_digest", "method_digest")
        )
        or type(value["method_revision"]) is not int
        or value["method_revision"] < 1
        or not isinstance(value["source_versions"], list)
        or not isinstance(value["limits"], list)
        or any(not isinstance(limit, str) for limit in value["limits"])
        or not isinstance(value["evidence"], list)
        or not isinstance(value["omissions"], list)
    ):
        return False
    review, metadata, assessment = value["review"], value["metadata"], value["assessment"]
    if (
        not isinstance(review, dict)
        or not isinstance(metadata, dict)
        or not isinstance(assessment, dict)
    ):
        return False
    if (
        review.get("schema") != "counterfoil-assessment-review-v1"
        or review.get("assessment_id") != value["assessment_id"]
        or review.get("assessment_digest") != value["assessment_digest"]
        or review.get("project_id") != value["project_id"]
        or review.get("work_ref") != value["work_ref"]
        or review.get("method_digest") != value["method_digest"]
        or type(review.get("method_revision")) is not int
        or review["method_revision"] != value["method_revision"]
        or review.get("source_versions") != value["source_versions"]
        or review.get("verdict") not in {"accepted", "accepted-with-gaps"}
        or metadata.get("schema") != "counterfoil-work-snapshot-v1"
        or metadata.get("project_id") != value["project_id"]
        or metadata.get("work_ref") != value["work_ref"]
        or metadata.get("method_digest") != value["method_digest"]
        or type(metadata.get("method_revision")) is not int
        or metadata["method_revision"] != value["method_revision"]
        or metadata.get("source_versions") != value["source_versions"]
        or not isinstance(metadata.get("work"), dict)
        or metadata["work"].get("work_ref") != value["work_ref"]
        or not isinstance(metadata["work"].get("body"), dict)
        or metadata["work"]["body"].get("work_ref", value["work_ref"]) != value["work_ref"]
        or not {
            "findings",
            "states",
            "distinctions",
            "workstreams",
            "accounting_partitions",
            "learning_lineage",
        }
        <= set(assessment)
        or any(not isinstance(item, dict) for item in value["evidence"])
        or any(not isinstance(item, dict) for item in value["omissions"])
        or not _handoff_source_copies_match(value)
    ):
        return False
    unsigned = {key: item for key, item in value.items() if key != "digest"}
    return (
        value["declared_bytes"] == len(encoded(value))
        and value["digest"] == hashlib.sha256(encoded(unsigned)).hexdigest()
    )


def _valid_typed_body(kind: str, value: dict[str, Any]) -> bool:
    """Apply the primitive's required fields and bounded optional projection fields."""
    if value.get("schema") == HANDOFF_ENVELOPE_SCHEMA:
        return kind == "handoff" and _valid_handoff_envelope(value)
    try:
        validate_record(
            {
                "id": "file-projection",
                "kind": kind,
                "expected_revision": 0,
                "write_key": "file-projection",
                "body": value,
                "links": [],
            }
        )
    except (TypeError, ValueError):
        return False
    work_ref = value.get("work_ref")
    if work_ref is not None and (
        not isinstance(work_ref, str)
        or not work_ref.startswith(("file:", "record:"))
        or len(work_ref) > 700
    ):
        return False
    versions = value.get("read_versions")
    if versions is not None and (
        not isinstance(versions, dict)
        or len(versions) > 100
        or any(
            not isinstance(key, str)
            or not key
            or len(key) > 700
            or not isinstance(version, str)
            or not version
            or len(version) > 700
            for key, version in versions.items()
        )
    ):
        return False
    return True


def adapt_file(
    relative: str,
    raw: bytes,
    pin: dict[str, Any],
    *,
    selected_root: str | None,
    allowed_kinds: frozenset[str],
    project_id: str,
) -> tuple[list[AdaptedOwner], list[str]]:
    """Dispatch each row by declared schema, never by directory or prose."""
    if not relative.endswith((".json", ".jsonl")):
        return [], ["unsupported-owner-format"]
    try:
        text = raw.decode("utf-8")
        if relative.endswith(".jsonl"):
            lines = text.splitlines()
            if len(lines) > 1000:
                return [], ["owner-row-cap"]
            values = [
                (f"#row-{number}", json.loads(line))
                for number, line in enumerate(lines, 1)
                if line
            ]
        else:
            values = [("", json.loads(text))]
    except (UnicodeError, ValueError, RecursionError):
        return [], ["unsupported-owner-format"]

    adapted: list[AdaptedOwner] = []
    omissions: list[str] = []
    if (
        relative.endswith(".json")
        and selected_root is not None
        and selected_root.startswith("file:" + relative + "#")
        and len(values) == 1
        and isinstance(values[0][1], dict)
        and values[0][1].get("schema") in {None, "example-work-v1"}
    ):
        try:
            entries = dict(work_entries(values[0][1]))
        except ValueError:
            entries = {}
        selected_fragment = selected_root.removeprefix("file:" + relative)
        if selected_fragment not in entries:
            return [], ["owner-identity-mismatch"]
        values = [(selected_fragment, entries[selected_fragment])]
    for fragment, value in values:
        if not isinstance(value, dict):
            omissions.append("unsupported-owner-format")
            continue
        owner_ref = "file:" + relative + fragment
        schema = value.get("schema")
        if schema == HANDOFF_ENVELOPE_SCHEMA:
            try:
                canonical = encoded(value)
            except (TypeError, ValueError):
                canonical = b""
            if fragment or raw != canonical:
                omissions.append("unsupported-owner-format")
                continue
        kind = SCHEMA_KIND.get(schema) if isinstance(schema, str) else None
        typed = kind is not None
        if kind is None and owner_ref == selected_root and schema in {None, "example-work-v1"}:
            try:
                entries = work_entries(value)
            except ValueError:
                omissions.append("unsupported-owner-format")
                continue
            if len(entries) != 1 or entries[0][0]:
                omissions.append("unsupported-owner-format")
                continue
            kind = "work"
        if kind is None or kind not in allowed_kinds:
            omissions.append("unsupported-owner-format")
            continue
        if typed and not _valid_typed_body(kind, value):
            omissions.append("unsupported-owner-format")
            continue
        if schema == HANDOFF_ENVELOPE_SCHEMA and value.get("project_id") != project_id:
            omissions.append("owner-identity-mismatch")
            continue
        if kind == "work" and owner_ref == selected_root:
            stated = value.get("work_ref")
            if stated is not None and stated != selected_root:
                omissions.append("owner-identity-mismatch")
                continue
        elif isinstance(value.get("work_ref"), str) and len(value["work_ref"]) > 700:
            omissions.append("owner-identity-mismatch")
            continue
        if "id" in value and (
            not isinstance(value["id"], str) or not IDENTIFIER.fullmatch(value["id"])
        ):
            omissions.append("owner-identity-mismatch")
            continue
        label, summary = _label(kind, value, owner_ref)
        adapted.append(AdaptedOwner(kind, owner_ref, value, pin, label, summary))
    return adapted, omissions


def adapt_sqlite(row: dict[str, Any], pin: dict[str, Any]) -> AdaptedOwner | None:
    """Preserve the owning primitive and its exact ID/revision head."""
    kind = row.get("kind")
    body = row.get("body")
    if kind not in KIND_WS or not isinstance(body, dict):
        return None
    owner_ref = "record:" + row["id"]
    label, summary = _label(kind, body, owner_ref)
    return AdaptedOwner(kind, owner_ref, body, pin, label, summary)


def direct_references(work: AdaptedOwner) -> tuple[str, ...]:
    """Read only structurally declared direct file/record references."""
    if work.kind != "work":
        return ()
    result: list[str] = []
    for field in ("dependencies", "evidence", "claims"):
        value = work.body.get(field, [])
        if not isinstance(value, list):
            continue
        for item in value[:100]:
            candidate = item.get("path") if isinstance(item, dict) else item
            if isinstance(candidate, str) and candidate:
                if candidate.startswith(("file:", "record:")):
                    result.append(candidate)
                elif field == "evidence":
                    result.append("file:" + candidate)
    return tuple(dict.fromkeys(result))
