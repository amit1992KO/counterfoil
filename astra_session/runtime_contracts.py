"""Strict immutable values shared by Evergreen runtime services."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Self

from .primitives import IDENTIFIER

_DIGEST = re.compile(r"[a-f0-9]{64}")


class _FrozenJsonMapping(Mapping[str, Any]):
    """Internal marker for canonical payloads whose tuples represent JSON arrays."""

    __slots__ = ("_data",)

    def __init__(self, value: dict[str, Any]) -> None:
        object.__setattr__(self, "_data", MappingProxyType(value))

    def __setattr__(self, name: str, value: object) -> None:
        raise TypeError("frozen JSON mappings cannot be mutated")

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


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


class ProjectionSourceKind(StrEnum):
    RECORD = "record"
    STRUCTURE = "structure"
    METHOD = "method"
    MANIFEST = "manifest"
    MESSAGE = "message"
    RELATIONSHIP = "relationship"
    SKILL = "skill"


class ProjectionFenceKind(StrEnum):
    RECORDS = "records"
    MESSAGES = "messages"
    CONTRACTS = "contracts"
    STRUCTURE = "structure"
    PARENT_CONTRACTS = "parent-contracts"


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


def _positive_integer(value: object, label: str, *, maximum: int | None = None) -> int:
    if type(value) is not int or value <= 0 or (maximum is not None and value > maximum):
        suffix = "" if maximum is None else f" no greater than {maximum}"
        raise ValueError(f"{label} must be a positive integer{suffix}")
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
    copied = snapshot_json_object(value, label)
    try:
        encoded = json.dumps(
            copied,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        decoded = json.loads(encoded)
    except (RecursionError, RuntimeError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc
    if not isinstance(decoded, dict):  # Defensive: the input check already establishes this.
        raise ValueError(f"{label} must be a JSON object")
    return decoded


def snapshot_json_object(value: object, label: str) -> dict[str, Any]:
    """Return a detached strict JSON object without coercing keys or containers."""
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    try:
        copied = _snapshot_json_value(
            value,
            active=set(),
            allow_frozen_sequences=isinstance(value, _FrozenJsonMapping),
        )
    except (RecursionError, RuntimeError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"{label} must contain strict JSON values: {exc}") from exc
    if not isinstance(copied, dict):  # Defensive: the input check already establishes this.
        raise ValueError(f"{label} must be a JSON object")
    return copied


def _snapshot_json_value(
    value: object,
    *,
    active: set[int],
    allow_frozen_sequences: bool,
) -> Any:
    if value is None or type(value) in {str, bool, int}:
        return value
    if type(value) is float:
        if math.isfinite(value):
            return value
        raise ValueError("non-finite number")
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in active:
            raise ValueError("cyclic mapping")
        active.add(identity)
        try:
            copied: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise ValueError("JSON object keys must be strings")
                copied[key] = _snapshot_json_value(
                    item,
                    active=active,
                    allow_frozen_sequences=allow_frozen_sequences,
                )
            return copied
        finally:
            active.remove(identity)
    if type(value) is list or (allow_frozen_sequences and type(value) is tuple):
        identity = id(value)
        if identity in active:
            raise ValueError("cyclic sequence")
        active.add(identity)
        try:
            return [
                _snapshot_json_value(
                    item,
                    active=active,
                    allow_frozen_sequences=allow_frozen_sequences,
                )
                for item in value
            ]
        finally:
            active.remove(identity)
    raise ValueError("unsupported JSON value")


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return _FrozenJsonMapping({key: _freeze_json(item) for key, item in value.items()})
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
class WorkReference:
    work_ref: str

    def __post_init__(self) -> None:
        _reference(self.work_ref, "work_ref")

    def as_dict(self) -> dict[str, str]:
        return {"work_ref": self.work_ref}

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(value, frozenset({"work_ref"}), "WorkReference")
        return cls(work_ref=_reference(data["work_ref"], "work_ref"))


@dataclass(frozen=True)
class RecordReference:
    record_ref: str

    def __post_init__(self) -> None:
        _reference(self.record_ref, "record_ref")

    def as_dict(self) -> dict[str, str]:
        return {"record_ref": self.record_ref}

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(value, frozenset({"record_ref"}), "RecordReference")
        return cls(record_ref=_reference(data["record_ref"], "record_ref"))


@dataclass(frozen=True)
class RevisionReference:
    subject_ref: str
    revision: int

    def __post_init__(self) -> None:
        _reference(self.subject_ref, "subject_ref")
        _nonnegative_integer(self.revision, "revision")

    def as_dict(self) -> dict[str, object]:
        return {"subject_ref": self.subject_ref, "revision": self.revision}

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"subject_ref", "revision"}),
            "RevisionReference",
        )
        return cls(
            subject_ref=_reference(data["subject_ref"], "subject_ref"),
            revision=_nonnegative_integer(data["revision"], "revision"),
        )


def _typed_reference_tuple(
    value: object,
    expected: type[WorkReference] | type[RecordReference],
    label: str,
) -> tuple[WorkReference, ...] | tuple[RecordReference, ...]:
    if not isinstance(value, tuple) or any(type(item) is not expected for item in value):
        raise ValueError(f"{label} must be a tuple of {expected.__name__} values")
    return value


@dataclass(frozen=True)
class MessageEnvelope:
    message_id: str
    retry_key: str
    source: RuntimeAddress
    target: RuntimeAddress
    kind: MessageKind
    payload: Mapping[str, Any] = field(compare=True, repr=True)
    state: MessageState = MessageState.PENDING
    source_entity_id: str | None = None
    target_entity_id: str | None = None
    related_work_refs: tuple[WorkReference, ...] = ()
    related_record_refs: tuple[RecordReference, ...] = ()
    source_revision: RevisionReference | None = None
    expected_target_revision: RevisionReference | None = None
    response_to_message_id: str | None = None
    resulting_revision: RevisionReference | None = None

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
        _optional_identifier(self.source_entity_id, "source_entity_id")
        _optional_identifier(self.target_entity_id, "target_entity_id")
        _typed_reference_tuple(self.related_work_refs, WorkReference, "related_work_refs")
        _typed_reference_tuple(self.related_record_refs, RecordReference, "related_record_refs")
        for label, revision in (
            ("source_revision", self.source_revision),
            ("expected_target_revision", self.expected_target_revision),
            ("resulting_revision", self.resulting_revision),
        ):
            if revision is not None and not isinstance(revision, RevisionReference):
                raise ValueError(f"{label} must be a RevisionReference or null")
        _optional_identifier(self.response_to_message_id, "response_to_message_id")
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
        payload: Mapping[str, Any],
        source_entity_id: str | None = None,
        target_entity_id: str | None = None,
        related_work_refs: tuple[WorkReference, ...] = (),
        related_record_refs: tuple[RecordReference, ...] = (),
        source_revision: RevisionReference | None = None,
        expected_target_revision: RevisionReference | None = None,
        response_to_message_id: str | None = None,
        resulting_revision: RevisionReference | None = None,
    ) -> Self:
        return cls(
            message_id=message_id,
            retry_key=retry_key,
            source=source,
            target=target,
            kind=kind,
            payload=payload,
            state=MessageState.PENDING,
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            related_work_refs=related_work_refs,
            related_record_refs=related_record_refs,
            source_revision=source_revision,
            expected_target_revision=expected_target_revision,
            response_to_message_id=response_to_message_id,
            resulting_revision=resulting_revision,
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
            "source_entity_id": self.source_entity_id,
            "target_entity_id": self.target_entity_id,
            "related_work_refs": [ref.as_dict() for ref in self.related_work_refs],
            "related_record_refs": [ref.as_dict() for ref in self.related_record_refs],
            "source_revision": (
                self.source_revision.as_dict() if self.source_revision is not None else None
            ),
            "expected_target_revision": (
                self.expected_target_revision.as_dict()
                if self.expected_target_revision is not None
                else None
            ),
            "response_to_message_id": self.response_to_message_id,
            "resulting_revision": (
                self.resulting_revision.as_dict()
                if self.resulting_revision is not None
                else None
            ),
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
                    "source_entity_id",
                    "target_entity_id",
                    "related_work_refs",
                    "related_record_refs",
                    "source_revision",
                    "expected_target_revision",
                    "response_to_message_id",
                    "resulting_revision",
                }
            ),
            "MessageEnvelope",
        )
        work_refs = data["related_work_refs"]
        record_refs = data["related_record_refs"]
        if not isinstance(work_refs, list) or not isinstance(record_refs, list):
            raise ValueError("MessageEnvelope reference collections must be JSON arrays")
        return cls(
            message_id=_identifier(data["message_id"], "message_id"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            source=RuntimeAddress.from_dict(data["source"]),
            target=RuntimeAddress.from_dict(data["target"]),
            kind=_enum(data["kind"], MessageKind, "message kind"),  # type: ignore[arg-type]
            payload=_canonical_json_object(data["payload"], "payload"),
            state=_enum(data["state"], MessageState, "message state"),  # type: ignore[arg-type]
            source_entity_id=_optional_identifier(data["source_entity_id"], "source_entity_id"),
            target_entity_id=_optional_identifier(data["target_entity_id"], "target_entity_id"),
            related_work_refs=tuple(WorkReference.from_dict(item) for item in work_refs),
            related_record_refs=tuple(RecordReference.from_dict(item) for item in record_refs),
            source_revision=(
                None
                if data["source_revision"] is None
                else RevisionReference.from_dict(data["source_revision"])
            ),
            expected_target_revision=(
                None
                if data["expected_target_revision"] is None
                else RevisionReference.from_dict(data["expected_target_revision"])
            ),
            response_to_message_id=_optional_identifier(
                data["response_to_message_id"], "response_to_message_id"
            ),
            resulting_revision=(
                None
                if data["resulting_revision"] is None
                else RevisionReference.from_dict(data["resulting_revision"])
            ),
        )


@dataclass(frozen=True)
class ProjectionRequest:
    runtime: RuntimeAddress
    agent_id: str | None
    work_ref: str | None
    purpose: str
    input_byte_budget: int

    def __post_init__(self) -> None:
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        _optional_identifier(self.agent_id, "agent_id")
        if self.work_ref is not None:
            _reference(self.work_ref, "work_ref")
        _reference(self.purpose, "purpose")
        _positive_integer(self.input_byte_budget, "input byte budget", maximum=2_000_000)

    def as_dict(self) -> dict[str, object]:
        return {
            "runtime": self.runtime.as_dict(),
            "agent_id": self.agent_id,
            "work_ref": self.work_ref,
            "purpose": self.purpose,
            "input_byte_budget": self.input_byte_budget,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"runtime", "agent_id", "work_ref", "purpose", "input_byte_budget"}),
            "ProjectionRequest",
        )
        work_ref = data["work_ref"]
        return cls(
            runtime=RuntimeAddress.from_dict(data["runtime"]),
            agent_id=_optional_identifier(data["agent_id"], "agent_id"),
            work_ref=None if work_ref is None else _reference(work_ref, "work_ref"),
            purpose=_reference(data["purpose"], "purpose"),
            input_byte_budget=_positive_integer(
                data["input_byte_budget"], "input byte budget", maximum=2_000_000
            ),
        )


@dataclass(frozen=True)
class AttributedInputPin:
    source_runtime: RuntimeAddress
    source_kind: ProjectionSourceKind
    source_id: str
    revision: int
    digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.source_runtime, RuntimeAddress):
            raise ValueError("source_runtime must be a complete RuntimeAddress")
        if not isinstance(self.source_kind, ProjectionSourceKind):
            raise ValueError("source_kind must be a ProjectionSourceKind")
        _identifier(self.source_id, "source_id")
        _nonnegative_integer(self.revision, "revision")
        _sha256(self.digest, "digest")

    def as_dict(self) -> dict[str, object]:
        return {
            "source_runtime": self.source_runtime.as_dict(),
            "source_kind": self.source_kind.value,
            "source_id": self.source_id,
            "revision": self.revision,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"source_runtime", "source_kind", "source_id", "revision", "digest"}),
            "AttributedInputPin",
        )
        return cls(
            source_runtime=RuntimeAddress.from_dict(data["source_runtime"]),
            source_kind=_enum(  # type: ignore[arg-type]
                data["source_kind"], ProjectionSourceKind, "projection source kind"
            ),
            source_id=_identifier(data["source_id"], "source_id"),
            revision=_nonnegative_integer(data["revision"], "revision"),
            digest=_sha256(data["digest"], "digest"),
        )


@dataclass(frozen=True)
class ProjectionSnapshotFence:
    kind: ProjectionFenceKind
    source_runtime: RuntimeAddress
    high_water: int
    digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ProjectionFenceKind):
            raise ValueError("kind must be a ProjectionFenceKind")
        if not isinstance(self.source_runtime, RuntimeAddress):
            raise ValueError("source_runtime must be a complete RuntimeAddress")
        _nonnegative_integer(self.high_water, "high_water")
        _sha256(self.digest, "digest")

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "source_runtime": self.source_runtime.as_dict(),
            "high_water": self.high_water,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset({"kind", "source_runtime", "high_water", "digest"}),
            "ProjectionSnapshotFence",
        )
        return cls(
            kind=_enum(data["kind"], ProjectionFenceKind, "projection fence kind"),  # type: ignore[arg-type]
            source_runtime=RuntimeAddress.from_dict(data["source_runtime"]),
            high_water=_nonnegative_integer(data["high_water"], "high_water"),
            digest=_sha256(data["digest"], "digest"),
        )


@dataclass(frozen=True)
class ProjectionInput:
    pin: AttributedInputPin
    boundary: RequirementBoundary
    use_name: str | None
    selected: bool
    reason_code: str
    reason_text: str
    relevance: int

    def __post_init__(self) -> None:
        if not isinstance(self.pin, AttributedInputPin):
            raise ValueError("pin must be an AttributedInputPin")
        if not isinstance(self.boundary, RequirementBoundary):
            raise ValueError("boundary must be a RequirementBoundary")
        if type(self.selected) is not bool:
            raise ValueError("selected must be a boolean")
        _identifier(self.reason_code, "reason_code")
        _reference(self.reason_text, "reason_text")
        _nonnegative_integer(self.relevance, "relevance")
        if self.relevance > 1_000_000:
            raise ValueError("relevance must be no greater than 1000000")
        if self.boundary is RequirementBoundary.USE_REQUIRED:
            _identifier(self.use_name, "use_name")
        elif self.use_name is not None:
            raise ValueError("use_name is valid only for use-required inputs")

    def as_dict(self) -> dict[str, object]:
        return {
            "pin": self.pin.as_dict(),
            "boundary": self.boundary.value,
            "use_name": self.use_name,
            "selected": self.selected,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "relevance": self.relevance,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(
            value,
            frozenset(
                {
                    "pin",
                    "boundary",
                    "use_name",
                    "selected",
                    "reason_code",
                    "reason_text",
                    "relevance",
                }
            ),
            "ProjectionInput",
        )
        selected = data["selected"]
        if type(selected) is not bool:
            raise ValueError("selected must be a boolean")
        use_name = data["use_name"]
        return cls(
            pin=AttributedInputPin.from_dict(data["pin"]),
            boundary=_enum(  # type: ignore[arg-type]
                data["boundary"], RequirementBoundary, "requirement boundary"
            ),
            use_name=None if use_name is None else _identifier(use_name, "use_name"),
            selected=selected,
            reason_code=_identifier(data["reason_code"], "reason_code"),
            reason_text=_reference(data["reason_text"], "reason_text"),
            relevance=_nonnegative_integer(data["relevance"], "relevance"),
        )


def _skill_observation(value: object, label: str) -> str:
    value = _reference(value, label)
    if value in {"unknown", "not-observed"} or value.startswith("evidence:"):
        return value
    raise ValueError(f"{label} must be unknown, not-observed, or an evidence reference")


@dataclass(frozen=True)
class SkillEvidence:
    skill_id: str
    declared: str = "not-observed"
    available: str = "unknown"
    loaded: str = "not-observed"
    called: str = "not-observed"
    applied: str = "not-observed"
    outcome_observed: str = "not-observed"

    def __post_init__(self) -> None:
        _identifier(self.skill_id, "skill_id")
        for field_name in (
            "declared",
            "available",
            "loaded",
            "called",
            "applied",
            "outcome_observed",
        ):
            _skill_observation(getattr(self, field_name), field_name)

    def as_dict(self) -> dict[str, str]:
        return {
            "skill_id": self.skill_id,
            "declared": self.declared,
            "available": self.available,
            "loaded": self.loaded,
            "called": self.called,
            "applied": self.applied,
            "outcome_observed": self.outcome_observed,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        fields = frozenset(
            {
                "skill_id",
                "declared",
                "available",
                "loaded",
                "called",
                "applied",
                "outcome_observed",
            }
        )
        data = _object(value, fields, "SkillEvidence")
        return cls(**{field_name: data[field_name] for field_name in fields})  # type: ignore[arg-type]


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
    invocation_id: str | None = None
    agent_id: str | None = None
    work_ref: str | None = None
    input_byte_budget: int | None = None
    structural_revision: int = 0
    status: str = "ready"
    request: ProjectionRequest | None = None
    inputs: tuple[ProjectionInput, ...] = ()
    snapshot_fences: tuple[ProjectionSnapshotFence, ...] = ()
    skill_evidence: tuple[SkillEvidence, ...] = ()
    unknown_surfaces: tuple[str, ...] = ()
    created_at: str = "legacy"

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
        if self.invocation_id is not None:
            _identifier(self.invocation_id, "invocation_id")
        _optional_identifier(self.agent_id, "agent_id")
        if self.work_ref is not None:
            _reference(self.work_ref, "work_ref")
        if self.input_byte_budget is not None:
            _positive_integer(self.input_byte_budget, "input byte budget", maximum=2_000_000)
        _nonnegative_integer(self.structural_revision, "structural_revision")
        if self.status not in {"ready", "blocked"}:
            raise ValueError("status must be ready or blocked")
        if self.request is not None and not isinstance(self.request, ProjectionRequest):
            raise ValueError("request must be a ProjectionRequest")
        if not isinstance(self.inputs, tuple) or any(
            not isinstance(item, ProjectionInput) for item in self.inputs
        ):
            raise ValueError("inputs must be a tuple of ProjectionInput values")
        if not isinstance(self.snapshot_fences, tuple) or any(
            not isinstance(item, ProjectionSnapshotFence) for item in self.snapshot_fences
        ):
            raise ValueError(
                "snapshot_fences must be a tuple of ProjectionSnapshotFence values"
            )
        fence_keys = {(item.kind, item.source_runtime) for item in self.snapshot_fences}
        if len(fence_keys) != len(self.snapshot_fences):
            raise ValueError("snapshot_fences cannot contain duplicate runtime/kind pairs")
        if not isinstance(self.skill_evidence, tuple) or any(
            not isinstance(item, SkillEvidence) for item in self.skill_evidence
        ):
            raise ValueError("skill_evidence must be a tuple of SkillEvidence values")
        _reference_tuple(self.unknown_surfaces, "unknown_surfaces")
        _reference(self.created_at, "created_at")

    def as_dict(self) -> dict[str, object]:
        return {
            "projection_id": self.projection_id,
            "runtime": self.runtime.as_dict(),
            "purpose": self.purpose,
            "boundary": self.boundary.value,
            "record_pins": [pin.as_dict() for pin in self.record_pins],
            "byte_count": self.byte_count,
            "digest": self.digest,
            "invocation_id": self.invocation_id,
            "agent_id": self.agent_id,
            "work_ref": self.work_ref,
            "input_byte_budget": self.input_byte_budget,
            "structural_revision": self.structural_revision,
            "status": self.status,
            "request": self.request.as_dict() if self.request is not None else None,
            "inputs": [item.as_dict() for item in self.inputs],
            "snapshot_fences": [item.as_dict() for item in self.snapshot_fences],
            "skill_evidence": [item.as_dict() for item in self.skill_evidence],
            "unknown_surfaces": list(self.unknown_surfaces),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        legacy_fields = frozenset(
            {
                "projection_id",
                "runtime",
                "purpose",
                "boundary",
                "record_pins",
                "byte_count",
                "digest",
            }
        )
        previous_detail_fields = legacy_fields | frozenset(
            {
                "invocation_id",
                "agent_id",
                "work_ref",
                "input_byte_budget",
                "structural_revision",
                "status",
                "request",
                "inputs",
                "skill_evidence",
                "unknown_surfaces",
                "created_at",
            }
        )
        detail_fields = previous_detail_fields | {"snapshot_fences"}
        if not isinstance(value, dict) or set(value) not in {
            legacy_fields,
            previous_detail_fields,
            detail_fields,
        }:
            raise ValueError("ProjectionReceipt has an invalid field set")
        data = value
        pins = data["record_pins"]
        if not isinstance(pins, list):
            raise ValueError("record_pins must be a JSON array")
        inputs = data.get("inputs", [])
        fences = data.get("snapshot_fences", [])
        skills = data.get("skill_evidence", [])
        unknown = data.get("unknown_surfaces", [])
        if (
            not isinstance(inputs, list)
            or not isinstance(fences, list)
            or not isinstance(skills, list)
            or not isinstance(unknown, list)
        ):
            raise ValueError("ProjectionReceipt detail collections must be JSON arrays")
        work_ref = data.get("work_ref")
        request = data.get("request")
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
            invocation_id=(
                None
                if data.get("invocation_id") is None
                else _identifier(data["invocation_id"], "invocation_id")
            ),
            agent_id=_optional_identifier(data.get("agent_id"), "agent_id"),
            work_ref=None if work_ref is None else _reference(work_ref, "work_ref"),
            input_byte_budget=(
                None
                if data.get("input_byte_budget") is None
                else _positive_integer(
                    data["input_byte_budget"], "input byte budget", maximum=2_000_000
                )
            ),
            structural_revision=_nonnegative_integer(
                data.get("structural_revision", 0), "structural_revision"
            ),
            status=data.get("status", "ready"),  # type: ignore[arg-type]
            request=None if request is None else ProjectionRequest.from_dict(request),
            inputs=tuple(ProjectionInput.from_dict(item) for item in inputs),
            snapshot_fences=tuple(ProjectionSnapshotFence.from_dict(item) for item in fences),
            skill_evidence=tuple(SkillEvidence.from_dict(item) for item in skills),
            unknown_surfaces=tuple(_reference(item, "unknown_surface") for item in unknown),
            created_at=_reference(data.get("created_at", "legacy"), "created_at"),
        )


@dataclass(frozen=True)
class BuiltProjection:
    prompt: str
    receipt: ProjectionReceipt

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str):
            raise ValueError("prompt must be text")
        if not isinstance(self.receipt, ProjectionReceipt):
            raise ValueError("receipt must be a ProjectionReceipt")
        if len(self.prompt.encode("utf-8")) != self.receipt.byte_count:
            raise ValueError("prompt byte count does not match receipt")

    def as_dict(self) -> dict[str, object]:
        return {"prompt": self.prompt, "receipt": self.receipt.as_dict()}

    @classmethod
    def from_dict(cls, value: object) -> Self:
        data = _object(value, frozenset({"prompt", "receipt"}), "BuiltProjection")
        if not isinstance(data["prompt"], str):
            raise ValueError("prompt must be text")
        return cls(data["prompt"], ProjectionReceipt.from_dict(data["receipt"]))


@dataclass(frozen=True)
class RetrievalPage:
    governing_runtime: RuntimeAddress
    target_runtime: RuntimeAddress
    items: tuple[Mapping[str, Any], ...]
    next_cursor: str | None
    complete: bool
    source_revisions: tuple[AttributedInputPin, ...]
    limits: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.governing_runtime, RuntimeAddress) or not isinstance(
            self.target_runtime, RuntimeAddress
        ):
            raise ValueError("retrieval runtimes must be complete RuntimeAddress values")
        if not isinstance(self.items, tuple):
            raise ValueError("items must be a tuple")
        if self.next_cursor is not None:
            _reference(self.next_cursor, "next_cursor")
        if type(self.complete) is not bool:
            raise ValueError("complete must be a boolean")
        if not isinstance(self.source_revisions, tuple) or any(
            not isinstance(pin, AttributedInputPin) for pin in self.source_revisions
        ):
            raise ValueError("source_revisions must contain AttributedInputPin values")
        frozen_items = tuple(
            _freeze_json(_canonical_json_object(item, "retrieval item")) for item in self.items
        )
        frozen_limits = _freeze_json(_canonical_json_object(self.limits, "retrieval limits"))
        object.__setattr__(self, "items", frozen_items)
        object.__setattr__(self, "limits", frozen_limits)

    def as_dict(self) -> dict[str, object]:
        return {
            "governing_runtime": self.governing_runtime.as_dict(),
            "target_runtime": self.target_runtime.as_dict(),
            "items": [_thaw_json(item) for item in self.items],
            "next_cursor": self.next_cursor,
            "complete": self.complete,
            "source_revisions": [pin.as_dict() for pin in self.source_revisions],
            "limits": _thaw_json(self.limits),
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        fields = frozenset(
            {
                "governing_runtime",
                "target_runtime",
                "items",
                "next_cursor",
                "complete",
                "source_revisions",
                "limits",
            }
        )
        data = _object(value, fields, "RetrievalPage")
        items = data["items"]
        revisions = data["source_revisions"]
        if not isinstance(items, list) or not isinstance(revisions, list):
            raise ValueError("RetrievalPage collections must be JSON arrays")
        complete = data["complete"]
        if type(complete) is not bool:
            raise ValueError("complete must be a boolean")
        next_cursor = data["next_cursor"]
        return cls(
            RuntimeAddress.from_dict(data["governing_runtime"]),
            RuntimeAddress.from_dict(data["target_runtime"]),
            tuple(_canonical_json_object(item, "retrieval item") for item in items),
            None if next_cursor is None else _reference(next_cursor, "next_cursor"),
            complete,
            tuple(AttributedInputPin.from_dict(pin) for pin in revisions),
            _canonical_json_object(data["limits"], "retrieval limits"),
        )


@dataclass(frozen=True)
class SupplementReceipt:
    supplement_id: str
    projection_id: str
    invocation_id: str
    use_name: str
    requirement_set_digest: str
    source_revisions: tuple[AttributedInputPin, ...]
    byte_count: int
    digest: str
    created_at: str

    def __post_init__(self) -> None:
        for field_name in ("supplement_id", "projection_id", "invocation_id", "use_name"):
            _identifier(getattr(self, field_name), field_name)
        _sha256(self.requirement_set_digest, "requirement_set_digest")
        if not isinstance(self.source_revisions, tuple) or any(
            not isinstance(pin, AttributedInputPin) for pin in self.source_revisions
        ):
            raise ValueError("source_revisions must contain AttributedInputPin values")
        _nonnegative_integer(self.byte_count, "byte_count")
        _sha256(self.digest, "digest")
        _reference(self.created_at, "created_at")

    def as_dict(self) -> dict[str, object]:
        return {
            "supplement_id": self.supplement_id,
            "projection_id": self.projection_id,
            "invocation_id": self.invocation_id,
            "use_name": self.use_name,
            "requirement_set_digest": self.requirement_set_digest,
            "source_revisions": [pin.as_dict() for pin in self.source_revisions],
            "byte_count": self.byte_count,
            "digest": self.digest,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        fields = frozenset(
            {
                "supplement_id",
                "projection_id",
                "invocation_id",
                "use_name",
                "requirement_set_digest",
                "source_revisions",
                "byte_count",
                "digest",
                "created_at",
            }
        )
        data = _object(value, fields, "SupplementReceipt")
        pins = data["source_revisions"]
        if not isinstance(pins, list):
            raise ValueError("source_revisions must be a JSON array")
        return cls(
            supplement_id=_identifier(data["supplement_id"], "supplement_id"),
            projection_id=_identifier(data["projection_id"], "projection_id"),
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            use_name=_identifier(data["use_name"], "use_name"),
            requirement_set_digest=_sha256(
                data["requirement_set_digest"], "requirement_set_digest"
            ),
            source_revisions=tuple(AttributedInputPin.from_dict(pin) for pin in pins),
            byte_count=_nonnegative_integer(data["byte_count"], "byte_count"),
            digest=_sha256(data["digest"], "digest"),
            created_at=_reference(data["created_at"], "created_at"),
        )


@dataclass(frozen=True)
class UseDecision:
    status: str
    invocation_id: str
    projection_id: str
    use_name: str
    blockers: tuple[str, ...]
    recovery_action: str | None

    def __post_init__(self) -> None:
        if self.status not in {"allowed", "missing-required", "stale-required"}:
            raise ValueError("invalid use decision status")
        for field_name in ("invocation_id", "projection_id", "use_name"):
            _identifier(getattr(self, field_name), field_name)
        _reference_tuple(self.blockers, "blockers")
        if self.recovery_action is not None:
            _reference(self.recovery_action, "recovery_action")

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "invocation_id": self.invocation_id,
            "projection_id": self.projection_id,
            "use_name": self.use_name,
            "blockers": list(self.blockers),
            "recovery_action": self.recovery_action,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        fields = frozenset(
            {
                "status",
                "invocation_id",
                "projection_id",
                "use_name",
                "blockers",
                "recovery_action",
            }
        )
        data = _object(value, fields, "UseDecision")
        blockers = data["blockers"]
        if not isinstance(blockers, list):
            raise ValueError("blockers must be a JSON array")
        recovery = data["recovery_action"]
        return cls(
            status=data["status"],  # type: ignore[arg-type]
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            projection_id=_identifier(data["projection_id"], "projection_id"),
            use_name=_identifier(data["use_name"], "use_name"),
            blockers=tuple(_reference(item, "blocker") for item in blockers),
            recovery_action=(
                None if recovery is None else _reference(recovery, "recovery_action")
            ),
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
    "RecordReference",
    "RecordScope",
    "RegistrationState",
    "RequirementBoundary",
    "RuntimeAddress",
    "SemanticClass",
    "RevisionReference",
    "WorkReference",
    "decode_cursor",
    "encode_cursor",
]
