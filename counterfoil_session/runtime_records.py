"""Validation for runtime contract v2 record envelopes.

Classification describes a record. It never grants truth, ownership, authorization,
or permission to use the record. Those decisions remain independent gate inputs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .primitives import IDENTIFIER
from .runtime_contracts import (
    RecordScope,
    RequirementBoundary,
    SemanticClass,
    snapshot_json_object,
)

_MAX_JSON_BYTES = 256_000
_MAX_REFERENCE_BYTES = 4_000
_POLICY_FIELDS = frozenset(
    {
        "id",
        "runtime_id",
        "scope",
        "semantic_class",
        "provenance",
        "applicability",
        "uncertainty",
        "corrections",
        "body",
    }
)
_OPERATION_FIELDS = frozenset(
    {
        "expected_revision",
        "retry_key",
        "agent_id",
        "invocation_id",
        "owner_ref",
        "dependencies",
        "legacy",
        "revision",
        "recorded_at",
    }
)
_RETIRED_LIFECYCLE_FIELDS = frozenset({"candidate", "promoted", "retired"})
_PROJECTION_CATEGORIES = frozenset({"identity-contract", "work", "agent-state", "evidence"})
_PROJECTION_FIELDS = frozenset({"category", "boundary", "use_name", "relevance", "work_refs"})


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must use 1-160 identifier characters")
    return value


def _reference(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value.encode("utf-8")) > _MAX_REFERENCE_BYTES
    ):
        raise ValueError(f"{label} must be a bounded nonempty reference")
    return value


def _references(value: object, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a JSON array of references")
    result = [_reference(item, label) for item in value]
    if len(result) != len(set(result)):
        raise ValueError(f"{label} cannot contain duplicate references")
    return result


def _json_object(value: object, label: str) -> dict[str, Any]:
    try:
        decoded = snapshot_json_object(value, label)
        encoded = json.dumps(
            decoded,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(encoded) > _MAX_JSON_BYTES:
            raise ValueError(f"{label} exceeds the {_MAX_JSON_BYTES}-byte limit")
    except (RecursionError, TypeError, UnicodeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith(label):
            raise
        raise ValueError(f"{label} must contain finite JSON values") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"{label} must be a JSON object")
    return decoded


def _reject_retired_lifecycle(value: object) -> None:
    if isinstance(value, Mapping):
        retired = set(value) & _RETIRED_LIFECYCLE_FIELDS
        if retired:
            raise ValueError(f"v2 records reject lifecycle field {sorted(retired)[0]}")
        for item in value.values():
            _reject_retired_lifecycle(item)
    elif isinstance(value, list):
        for item in value:
            _reject_retired_lifecycle(item)


def _validate_projection_policy(applicability: dict[str, Any], owner_ref: object) -> None:
    policy = applicability.get("projection")
    if policy is None:
        return
    if owner_ref is None:
        raise ValueError("projection policy requires an explicit owner_ref")
    if not isinstance(policy, dict) or set(policy) != _PROJECTION_FIELDS:
        raise ValueError("projection policy has an invalid field set")
    if policy["category"] not in _PROJECTION_CATEGORIES:
        raise ValueError("projection policy has an invalid category")
    try:
        boundary = RequirementBoundary(policy["boundary"])
    except (TypeError, ValueError) as exc:
        raise ValueError("projection policy has an invalid boundary") from exc
    use_name = policy["use_name"]
    if boundary is RequirementBoundary.USE_REQUIRED:
        _identifier(use_name, "projection use_name")
    elif use_name is not None:
        raise ValueError("projection use_name is valid only for use-required policy")
    relevance = policy["relevance"]
    if type(relevance) is not int or not 0 <= relevance <= 1_000_000:
        raise ValueError("projection relevance must be an integer from 0 to 1000000")
    _references(policy["work_refs"], "projection work_refs")


def validate_v2_record(record: Mapping[str, object]) -> dict[str, Any]:
    """Return a detached canonical v2 envelope or reject it before persistence."""
    if not isinstance(record, Mapping):
        raise ValueError("record must be a mapping")
    fields = set(record)
    retired = fields & _RETIRED_LIFECYCLE_FIELDS
    if retired:
        raise ValueError(f"v2 records reject lifecycle field {sorted(retired)[0]}")
    if "authority" in fields:
        raise ValueError("authority is independent of semantic classification")
    missing = _POLICY_FIELDS - fields
    if missing:
        raise ValueError(f"v2 record requires explicit {sorted(missing)[0]}")
    extra = fields - _POLICY_FIELDS - _OPERATION_FIELDS
    if extra:
        raise ValueError(f"unknown v2 record field {sorted(extra)[0]}")

    result: dict[str, Any] = {
        "id": _identifier(record["id"], "id"),
        "runtime_id": _identifier(record["runtime_id"], "runtime_id"),
    }
    try:
        result["scope"] = RecordScope(record["scope"]).value  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("scope must be an explicit runtime record scope") from exc
    try:
        result["semantic_class"] = SemanticClass(record["semantic_class"]).value  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("semantic_class must be an explicit v2 classification") from exc
    result["provenance"] = _references(record["provenance"], "provenance")
    result["applicability"] = _json_object(record["applicability"], "applicability")
    _reject_retired_lifecycle(result["applicability"])
    _validate_projection_policy(result["applicability"], record.get("owner_ref"))
    result["uncertainty"] = _references(record["uncertainty"], "uncertainty")
    result["corrections"] = _references(record["corrections"], "corrections")
    result["body"] = _json_object(record["body"], "body")
    _reject_retired_lifecycle(result["body"])

    for field in fields - _POLICY_FIELDS:
        value = record[field]
        if field in {"expected_revision", "revision"}:
            if type(value) is not int or value < 0:
                raise ValueError(f"{field} must be a nonnegative integer")
            result[field] = value
        elif field in {"retry_key", "agent_id", "invocation_id"}:
            if value is None and field in {"agent_id", "invocation_id"}:
                result[field] = None
            else:
                result[field] = _identifier(value, field)
        elif field in {"owner_ref", "recorded_at"}:
            result[field] = None if value is None else _reference(value, field)
        elif field == "dependencies":
            result[field] = _references(value, field)
        elif field == "legacy":
            result[field] = _json_object(value, field)
    return result


__all__ = ["validate_v2_record"]
