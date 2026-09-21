"""Strict immutable values shared by Evergreen runtime services."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Self

from .primitives import IDENTIFIER

_DIGEST = re.compile(r"[a-f0-9]{64}")


class RecordScope(StrEnum):
    PROJECT_COMMON = "project-common"
    ENTITY_SPECIFIC = "entity-specific"
    AGENT_SPECIFIC = "agent-specific"
    INVOCATION_SPECIFIC = "invocation-specific"


class SemanticClass(StrEnum):
    INFORMATION = "information"
    KNOWLEDGE = "knowledge"
    EXPERIENCE = "experience"


class MessageKind(StrEnum):
    EVENT = "event"
    QUERY = "query"
    COMMAND = "command"
    EDIT_REQUEST = "edit-request"
    RESPONSE = "response"


class MessageState(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    RESOLVED = "resolved"
    REFUSED = "refused"
    FAILED = "failed"


class RegistrationState(StrEnum):
    PREPARED = "prepared"
    OWNER_UNCERTAIN = "owner-uncertain"
    OWNER_CONFIRMED = "owner-confirmed"
    RUNTIME_REGISTERED = "runtime-registered"


class RequirementBoundary(StrEnum):
    LAUNCH_REQUIRED = "launch-required"
    USE_REQUIRED = "use-required"
    OPTIONAL = "optional"


def _object(value: object, fields: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        names = ", ".join(sorted(fields))
        raise ValueError(f"{label} requires exactly: {names}")
    return value


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must use 1-160 identifier characters")
    return value


def _optional_identifier(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _identifier(value, label)


def _reference(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 4_000 or value != value.strip():
        raise ValueError(f"{label} must be a bounded nonempty reference")
    return value


def _nonnegative_integer(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def _sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _enum(value: object, enum_type: type[StrEnum], label: str) -> StrEnum:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    try:
        return enum_type(value)
    except ValueError as exc:
        raise ValueError(f"Unknown {label}: {value}") from exc


def _canonical_json_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not _is_json_value(value):
        raise ValueError(f"{label} must be a JSON object")
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        decoded = json.loads(encoded)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc
    if not isinstance(decoded, dict):  # Defensive: the input check already establishes this.
        raise ValueError(f"{label} must be a JSON object")
    return decoded


def _is_json_value(value: object) -> bool:
    if value is None or type(value) in {str, bool, int}:
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_is_json_value(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _is_json_value(item) for key, item in value.items())
    return False


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _reference_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise ValueError(f"{label} must be a tuple")
    return tuple(_reference(item, label) for item in value)


@dataclass(frozen=True)
class RuntimeAddress:
    project_id: str
    replica_id: str
    runtime_id: str

    def __post_init__(self) -> None:
        _identifier(self.project_id, "project_id")
        _identifier(self.replica_id, "replica_id")
        _identifier(self.runtime_id, "runtime_id")

    def as_dict(self) -> dict[str, str]:
        return {
            "project_id": self.project_id,
            "replica_id": self.replica_id,
            "runtime_id": self.runtime_id,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"project_id", "replica_id", "runtime_id"}),
            "RuntimeAddress",
        )
        return cls(
            project_id=_identifier(data["project_id"], "project_id"),
            replica_id=_identifier(data["replica_id"], "replica_id"),
            runtime_id=_identifier(data["runtime_id"], "runtime_id"),
        )


@dataclass(frozen=True)
class InvocationPrincipal:
    agent_id: str | None
    invocation_id: str
    permitted_scopes: frozenset[RecordScope]
    owner_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        _optional_identifier(self.agent_id, "agent_id")
        _identifier(self.invocation_id, "invocation_id")
        if not isinstance(self.permitted_scopes, frozenset) or any(
            not isinstance(scope, RecordScope) for scope in self.permitted_scopes
        ):
            raise ValueError("permitted_scopes must contain RecordScope values")
        _reference_tuple(self.owner_refs, "owner_refs")

    def as_dict(self) -> dict[str, object]:
        return {
            "agent_id": self.agent_id,
            "invocation_id": self.invocation_id,
            "permitted_scopes": sorted(scope.value for scope in self.permitted_scopes),
            "owner_refs": list(self.owner_refs),
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"agent_id", "invocation_id", "permitted_scopes", "owner_refs"}),
            "InvocationPrincipal",
        )
        scopes = data["permitted_scopes"]
        owner_refs = data["owner_refs"]
        if not isinstance(scopes, list) or not isinstance(owner_refs, list):
            raise ValueError("InvocationPrincipal collections must be JSON arrays")
        parsed_scopes = frozenset(_enum(scope, RecordScope, "record scope") for scope in scopes)
        if len(parsed_scopes) != len(scopes):
            raise ValueError("permitted_scopes cannot contain duplicates")
        return cls(
            agent_id=_optional_identifier(data["agent_id"], "agent_id"),
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            permitted_scopes=parsed_scopes,  # type: ignore[arg-type]
            owner_refs=tuple(_reference(item, "owner_ref") for item in owner_refs),
        )


@dataclass(frozen=True)
class EntityRegistration:
    entity_id: str
    runtime: RuntimeAddress
    parent_runtime: RuntimeAddress | None
    owner_ref: str
    retry_key: str
    state: RegistrationState

    def __post_init__(self) -> None:
        _identifier(self.entity_id, "entity_id")
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        if self.parent_runtime is not None and not isinstance(
            self.parent_runtime, RuntimeAddress
        ):
            raise ValueError("parent_runtime must be a complete RuntimeAddress or null")
        _reference(self.owner_ref, "owner_ref")
        _identifier(self.retry_key, "retry_key")
        if not isinstance(self.state, RegistrationState):
            raise ValueError("state must be a RegistrationState")

    def as_dict(self) -> dict[str, object]:
        return {
            "entity_id": self.entity_id,
            "runtime": self.runtime.as_dict(),
            "parent_runtime": (
                self.parent_runtime.as_dict() if self.parent_runtime is not None else None
            ),
            "owner_ref": self.owner_ref,
            "retry_key": self.retry_key,
            "state": self.state.value,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset(
                {
                    "entity_id",
                    "runtime",
                    "parent_runtime",
                    "owner_ref",
                    "retry_key",
                    "state",
                }
            ),
            "EntityRegistration",
        )
        parent = data["parent_runtime"]
        return cls(
            entity_id=_identifier(data["entity_id"], "entity_id"),
            runtime=RuntimeAddress.from_dict(data["runtime"]),
            parent_runtime=None if parent is None else RuntimeAddress.from_dict(parent),
            owner_ref=_reference(data["owner_ref"], "owner_ref"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            state=_enum(data["state"], RegistrationState, "registration state"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class MessageEnvelope:
    message_id: str
    retry_key: str
    source: RuntimeAddress
    target: RuntimeAddress
    kind: MessageKind
    payload: Mapping[str, Any] = field(compare=True, repr=True)
    state: MessageState = MessageState.PENDING

    def __post_init__(self) -> None:
        _identifier(self.message_id, "message_id")
        _identifier(self.retry_key, "retry_key")
        if not isinstance(self.source, RuntimeAddress) or not isinstance(
            self.target, RuntimeAddress
        ):
            raise ValueError("source and target must be complete RuntimeAddress values")
        if not isinstance(self.kind, MessageKind):
            raise ValueError("kind must be a MessageKind")
        if not isinstance(self.state, MessageState):
            raise ValueError("state must be a MessageState")
        copied = _canonical_json_object(self.payload, "payload")
        object.__setattr__(self, "payload", _freeze_json(copied))

    @classmethod
    def new(
        cls,
        *,
        message_id: str,
        retry_key: str,
        source: RuntimeAddress,
        target: RuntimeAddress,
        kind: MessageKind,
        payload: dict[str, Any],
    ) -> Self:
        return cls(
            message_id=message_id,
            retry_key=retry_key,
            source=source,
            target=target,
            kind=kind,
            payload=payload,
            state=MessageState.PENDING,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "message_id": self.message_id,
            "retry_key": self.retry_key,
            "source": self.source.as_dict(),
            "target": self.target.as_dict(),
            "kind": self.kind.value,
            "payload": _thaw_json(self.payload),
            "state": self.state.value,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset(
                {
                    "message_id",
                    "retry_key",
                    "source",
                    "target",
                    "kind",
                    "payload",
                    "state",
                }
            ),
            "MessageEnvelope",
        )
        return cls(
            message_id=_identifier(data["message_id"], "message_id"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            source=RuntimeAddress.from_dict(data["source"]),
            target=RuntimeAddress.from_dict(data["target"]),
            kind=_enum(data["kind"], MessageKind, "message kind"),  # type: ignore[arg-type]
            payload=_canonical_json_object(data["payload"], "payload"),
            state=_enum(data["state"], MessageState, "message state"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class RecordPin:
    record_id: str
    revision: int
    digest: str

    def __post_init__(self) -> None:
        _identifier(self.record_id, "record_id")
        _nonnegative_integer(self.revision, "revision")
        _sha256(self.digest, "digest")

    def as_dict(self) -> dict[str, object]:
        return {
            "record_id": self.record_id,
            "revision": self.revision,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"record_id", "revision", "digest"}),
            "RecordPin",
        )
        return cls(
            record_id=_identifier(data["record_id"], "record_id"),
            revision=_nonnegative_integer(data["revision"], "revision"),
            digest=_sha256(data["digest"], "digest"),
        )


def _record_pins(value: object, label: str) -> tuple[RecordPin, ...]:
    if not isinstance(value, tuple) or any(not isinstance(pin, RecordPin) for pin in value):
        raise ValueError(f"{label} must be a tuple of RecordPin values")
    return value


@dataclass(frozen=True)
class ProjectionReceipt:
    projection_id: str
    runtime: RuntimeAddress
    purpose: str
    boundary: RequirementBoundary
    record_pins: tuple[RecordPin, ...]
    byte_count: int
    digest: str

    def __post_init__(self) -> None:
        _identifier(self.projection_id, "projection_id")
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        _reference(self.purpose, "purpose")
        if not isinstance(self.boundary, RequirementBoundary):
            raise ValueError("boundary must be a RequirementBoundary")
        _record_pins(self.record_pins, "record_pins")
        _nonnegative_integer(self.byte_count, "byte_count")
        _sha256(self.digest, "digest")

    def as_dict(self) -> dict[str, object]:
        return {
            "projection_id": self.projection_id,
            "runtime": self.runtime.as_dict(),
            "purpose": self.purpose,
            "boundary": self.boundary.value,
            "record_pins": [pin.as_dict() for pin in self.record_pins],
            "byte_count": self.byte_count,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset(
                {
                    "projection_id",
                    "runtime",
                    "purpose",
                    "boundary",
                    "record_pins",
                    "byte_count",
                    "digest",
                }
            ),
            "ProjectionReceipt",
        )
        pins = data["record_pins"]
        if not isinstance(pins, list):
            raise ValueError("record_pins must be a JSON array")
        return cls(
            projection_id=_identifier(data["projection_id"], "projection_id"),
            runtime=RuntimeAddress.from_dict(data["runtime"]),
            purpose=_reference(data["purpose"], "purpose"),
            boundary=_enum(  # type: ignore[arg-type]
                data["boundary"], RequirementBoundary, "requirement boundary"
            ),
            record_pins=tuple(RecordPin.from_dict(pin) for pin in pins),
            byte_count=_nonnegative_integer(data["byte_count"], "byte_count"),
            digest=_sha256(data["digest"], "digest"),
        )


@dataclass(frozen=True)
class InvocationBinding:
    invocation_id: str
    runtime: RuntimeAddress
    projection_id: str
    provider: str
    provider_session_id: str | None

    def __post_init__(self) -> None:
        _identifier(self.invocation_id, "invocation_id")
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        _identifier(self.projection_id, "projection_id")
        _identifier(self.provider, "provider")
        _optional_identifier(self.provider_session_id, "provider_session_id")

    def as_dict(self) -> dict[str, object]:
        return {
            "invocation_id": self.invocation_id,
            "runtime": self.runtime.as_dict(),
            "projection_id": self.projection_id,
            "provider": self.provider,
            "provider_session_id": self.provider_session_id,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset(
                {
                    "invocation_id",
                    "runtime",
                    "projection_id",
                    "provider",
                    "provider_session_id",
                }
            ),
            "InvocationBinding",
        )
        return cls(
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            runtime=RuntimeAddress.from_dict(data["runtime"]),
            projection_id=_identifier(data["projection_id"], "projection_id"),
            provider=_identifier(data["provider"], "provider"),
            provider_session_id=_optional_identifier(
                data["provider_session_id"], "provider_session_id"
            ),
        )


@dataclass(frozen=True)
class CrossReplicaEnvelope:
    source: RuntimeAddress
    target: RuntimeAddress
    exported_record_pins: tuple[RecordPin, ...]
    authority_refs: tuple[str, ...]
    digest: str
    expiry: str
    reviewed_handoff_ref: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, RuntimeAddress) or not isinstance(
            self.target, RuntimeAddress
        ):
            raise ValueError("source and target must be complete RuntimeAddress values")
        _record_pins(self.exported_record_pins, "exported_record_pins")
        _reference_tuple(self.authority_refs, "authority_refs")
        _sha256(self.digest, "digest")
        _reference(self.expiry, "expiry")
        _reference(self.reviewed_handoff_ref, "reviewed_handoff_ref")

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source.as_dict(),
            "target": self.target.as_dict(),
            "exported_record_pins": [pin.as_dict() for pin in self.exported_record_pins],
            "authority_refs": list(self.authority_refs),
            "digest": self.digest,
            "expiry": self.expiry,
            "reviewed_handoff_ref": self.reviewed_handoff_ref,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset(
                {
                    "source",
                    "target",
                    "exported_record_pins",
                    "authority_refs",
                    "digest",
                    "expiry",
                    "reviewed_handoff_ref",
                }
            ),
            "CrossReplicaEnvelope",
        )
        pins = data["exported_record_pins"]
        refs = data["authority_refs"]
        if not isinstance(pins, list) or not isinstance(refs, list):
            raise ValueError("CrossReplicaEnvelope collections must be JSON arrays")
        return cls(
            source=RuntimeAddress.from_dict(data["source"]),
            target=RuntimeAddress.from_dict(data["target"]),
            exported_record_pins=tuple(RecordPin.from_dict(pin) for pin in pins),
            authority_refs=tuple(_reference(ref, "authority_ref") for ref in refs),
            digest=_sha256(data["digest"], "digest"),
            expiry=_reference(data["expiry"], "expiry"),
            reviewed_handoff_ref=_reference(
                data["reviewed_handoff_ref"], "reviewed_handoff_ref"
            ),
        )


def encode_cursor(sequence: int) -> str:
    """Encode one nonnegative sequence as canonical padded URL-safe Base64."""
    sequence = _nonnegative_integer(sequence, "sequence")
    raw = json.dumps({"sequence": sequence}, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str | None) -> int:
    """Decode a canonical cursor; a missing cursor starts at sequence zero."""
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("cursor must be a nonempty padded URL-safe Base64 string")
    try:
        raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
        decoded = json.loads(raw)
    except (binascii.Error, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("cursor must contain canonical Base64 JSON") from exc
    data = _object(decoded, frozenset({"sequence"}), "cursor")
    sequence = _nonnegative_integer(data["sequence"], "sequence")
    canonical = json.dumps(
        {"sequence": sequence}, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    if raw != canonical or base64.urlsafe_b64encode(raw).decode("ascii") != cursor:
        raise ValueError("cursor must use canonical padded encoding")
    return sequence


__all__ = [
    "CrossReplicaEnvelope",
    "EntityRegistration",
    "InvocationBinding",
    "InvocationPrincipal",
    "MessageEnvelope",
    "MessageKind",
    "MessageState",
    "ProjectionReceipt",
    "RecordPin",
    "RecordScope",
    "RegistrationState",
    "RequirementBoundary",
    "RuntimeAddress",
    "SemanticClass",
    "decode_cursor",
    "encode_cursor",
]
