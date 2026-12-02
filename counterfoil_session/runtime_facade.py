"""Transport-neutral runtime facade with strict, project-bound request values.

The facade composes already-open domain services.  It never opens SQLite, installs a
schema, starts a provider, or derives owner authority from transport input.  HTTP,
CLI, and TUI adapters may share these values without sharing parser objects.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .primitives import IDENTIFIER
from .runtime_contracts import RuntimeAddress
from .runtime_store import RuntimeStore
from .store import RevisionConflict

MAX_BODY_BYTES = 64_000
MAX_CURSOR_BYTES = 8_000
MAX_PAGE_SIZE = 100
MAX_COLLECTION_ITEMS = 1_000
MAX_JSON_DEPTH = 32

_SHA256 = re.compile(r"[a-f0-9]{64}")
_MESSAGE_FIELDS = frozenset(
    {
        "schema",
        "project_id",
        "replica_id",
        "invocation_id",
        "target_runtime_id",
        "target_entity_id",
        "message_id",
        "retry_key",
        "kind",
        "payload",
        "related_work_refs",
        "related_record_refs",
        "source_revision",
        "expected_target_revision",
        "response_to_message_id",
    }
)
_MESSAGE_KINDS = frozenset({"event", "query", "command", "edit-request", "response"})
_MESSAGE_IMPORT_FIELDS = frozenset(
    {"schema", "project_id", "replica_id", "envelope", "routing"}
)
_PROJECTION_BUILD_FIELDS = frozenset(
    {
        "schema",
        "runtime",
        "agent_id",
        "work_ref",
        "purpose",
        "input_byte_budget",
        "invocation_id",
    }
)
_INVOCATION_PREPARE_FIELDS = frozenset(
    {
        "schema",
        "project_id",
        "replica_id",
        "target_runtime_id",
        "target_entity_id",
        "invocation_id",
        "projection_id",
        "expected_digest",
        "visible_thread_id",
        "retry_key",
    }
)
_INVOCATION_FOCUS_FIELDS = frozenset(
    {
        "schema",
        "project_id",
        "replica_id",
        "invocation_id",
        "target_runtime_id",
        "target_entity_id",
        "expected_revision",
        "retry_key",
    }
)
_TERMINAL_PREPARE_FIELDS = frozenset(
    {
        "schema",
        "project_id",
        "replica_id",
        "invocation_id",
        "expected_revision",
        "retry_key",
    }
)


class FacadeError(ValueError):
    """A bounded, typed transport error safe to serialize."""

    def __init__(self, code: str, status_code: int, message: str) -> None:
        if not isinstance(code, str) or not IDENTIFIER.fullmatch(code):
            raise ValueError("Invalid facade error code")
        if type(status_code) is not int or status_code not in {400, 401, 403, 404, 409, 500}:
            raise ValueError("Invalid facade error status")
        if (
            not isinstance(message, str)
            or not message
            or message != message.strip()
            or len(message) > 240
        ):
            raise ValueError("Invalid facade error message")
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


def map_facade_error(error: BaseException) -> dict[str, object]:
    """Map by exception type only; never parse or expose arbitrary exception text."""
    if isinstance(error, FacadeError):
        return {
            "status": error.status_code,
            "body": {"error": error.message, "code": error.code},
        }
    if isinstance(error, RevisionConflict):
        return {
            "status": 409,
            "body": {
                "error": "Runtime revision changed; reload before retrying",
                "code": "revision-conflict",
            },
        }
    if isinstance(error, (ValueError, TypeError, KeyError, RecursionError, UnicodeError)):
        return {
            "status": 400,
            "body": {"error": "Invalid runtime request", "code": "invalid-request"},
        }
    return {
        "status": 500,
        "body": {
            "error": "Local runtime operation failed",
            "code": "local-operation-failed",
        },
    }


def _invalid(message: str) -> FacadeError:
    return FacadeError("invalid-request", 400, message)


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise _invalid(f"Invalid {label}")
    return value


def _reference(value: object, label: str, maximum: int = 4_000) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > maximum
    ):
        raise _invalid(f"Invalid {label}")
    return value


def _digest(value: object, label: str = "expected_digest") -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise _invalid(f"{label} must be a lowercase SHA-256 digest")
    return value


def _nonnegative(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise _invalid(f"{label} must be a nonnegative integer")
    return value


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _invalid("Duplicate JSON field")
        result[key] = value
    return result


def _nonfinite(_value: str) -> None:
    raise _invalid("Nonfinite JSON number refused")


def _check_json_shape(value: object, *, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise _invalid("JSON nesting exceeds the depth limit")
    if isinstance(value, dict):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise _invalid("JSON object exceeds the item limit")
        for key, item in value.items():
            if type(key) is not str:
                raise _invalid("JSON object keys must be strings")
            _check_json_shape(item, depth=depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise _invalid("JSON array exceeds the item limit")
        for item in value:
            _check_json_shape(item, depth=depth + 1)
    elif value is None or type(value) in {str, bool, int, float}:
        return
    else:
        raise _invalid("Unsupported JSON value")


class StrictJson:
    """Strict bounded JSON parsing shared by CLI and authenticated HTTP adapters."""

    @staticmethod
    def object(
        raw: bytes,
        *,
        expected_fields: frozenset[str] | None = None,
        maximum_bytes: int = MAX_BODY_BYTES,
    ) -> dict[str, Any]:
        if not isinstance(raw, bytes) or not raw or len(raw) > maximum_bytes:
            raise _invalid(f"Expected a JSON object no larger than {maximum_bytes} bytes")
        try:
            text = raw.decode("utf-8", errors="strict")
            value = json.loads(
                text,
                object_pairs_hook=_json_pairs,
                parse_constant=_nonfinite,
            )
        except FacadeError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise _invalid("Malformed UTF-8 JSON object") from exc
        if not isinstance(value, dict):
            raise _invalid("Expected one JSON object")
        _check_json_shape(value)
        if expected_fields is not None and set(value) != expected_fields:
            raise _invalid("Unexpected or missing JSON fields")
        return value

    @staticmethod
    def canonical_object(value: Mapping[str, object]) -> str:
        try:
            raw = json.dumps(
                value,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (RecursionError, TypeError, ValueError, UnicodeError) as exc:
            raise _invalid("Value must contain strict JSON data") from exc
        return json.dumps(
            StrictJson.object(raw, maximum_bytes=2_000_000),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )


@dataclass(frozen=True)
class RuntimeAuthContext:
    project_root: Path
    project_id: str
    replica_id: str
    session_id: str
    actor: str

    def __post_init__(self) -> None:
        if not isinstance(self.project_root, Path) or not self.project_root.is_absolute():
            raise ValueError("project_root must be an absolute canonical path")
        _identifier(self.project_id, "project_id")
        _identifier(self.replica_id, "replica_id")
        _identifier(self.session_id, "session_id")
        _reference(self.actor, "actor", 160)


@dataclass(frozen=True)
class OpaqueCursor:
    value: str

    def __post_init__(self) -> None:
        _reference(self.value, "cursor", MAX_CURSOR_BYTES)
        if len(self.value.encode("utf-8")) > MAX_CURSOR_BYTES:
            raise _invalid("Cursor exceeds the byte limit")


@dataclass(frozen=True)
class PageRequest:
    target: RuntimeAddress
    cursor: OpaqueCursor | None = None
    limit: int = MAX_PAGE_SIZE

    def __post_init__(self) -> None:
        if not isinstance(self.target, RuntimeAddress):
            raise _invalid("A complete runtime address is required")
        if self.cursor is not None and not isinstance(self.cursor, OpaqueCursor):
            raise _invalid("cursor must be opaque text")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise _invalid(f"limit must be between 1 and {MAX_PAGE_SIZE}")


@dataclass(frozen=True)
class EntitySelector:
    entity_id: str | None = None
    runtime: RuntimeAddress | None = None

    def __post_init__(self) -> None:
        if (self.entity_id is None) == (self.runtime is None):
            raise _invalid("Select exactly one entity_id or runtime")
        if self.entity_id is not None:
            _identifier(self.entity_id, "entity_id")
        if self.runtime is not None and not isinstance(self.runtime, RuntimeAddress):
            raise _invalid("runtime must be a complete address")


@dataclass(frozen=True)
class EntityRegistrationRequest:
    entity_id: str
    parent: RuntimeAddress
    owner_ref: str
    retry_key: str
    apply: bool = False
    expected_digest: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.entity_id, "entity_id")
        if not isinstance(self.parent, RuntimeAddress):
            raise _invalid("parent must be a complete runtime address")
        _reference(self.owner_ref, "owner_ref")
        _identifier(self.retry_key, "retry_key")
        if type(self.apply) is not bool or self.apply != (self.expected_digest is not None):
            raise _invalid("--apply and --expected-digest must be supplied together")
        if self.expected_digest is not None:
            _digest(self.expected_digest)


@dataclass(frozen=True)
class StructuralChangeRequest:
    runtime: RuntimeAddress
    expected_revision: int
    retry_key: str

    def __post_init__(self) -> None:
        if not isinstance(self.runtime, RuntimeAddress):
            raise _invalid("runtime must be a complete address")
        _nonnegative(self.expected_revision, "expected_revision")
        _identifier(self.retry_key, "retry_key")


@dataclass(frozen=True)
class ReparentRequest:
    runtime: RuntimeAddress
    parent: RuntimeAddress
    expected_revision: int
    retry_key: str

    def __post_init__(self) -> None:
        if not isinstance(self.runtime, RuntimeAddress) or not isinstance(
            self.parent, RuntimeAddress
        ):
            raise _invalid("reparent requires complete runtime addresses")
        _nonnegative(self.expected_revision, "expected_revision")
        _identifier(self.retry_key, "retry_key")


@dataclass(frozen=True)
class MigrationApplyRequest:
    expected_digest: str

    def __post_init__(self) -> None:
        _digest(self.expected_digest)


@dataclass(frozen=True)
class DrainRequest:
    limit: int = MAX_PAGE_SIZE

    def __post_init__(self) -> None:
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise _invalid(f"limit must be between 1 and {MAX_PAGE_SIZE}")


@dataclass(frozen=True)
class IdentifierRequest:
    value: str

    def __post_init__(self) -> None:
        _identifier(self.value, "identifier")


@dataclass(frozen=True)
class MessageSubmission:
    target: RuntimeAddress
    invocation_id: str
    target_entity_id: str
    message_id: str
    retry_key: str
    kind: str
    _canonical: str

    @classmethod
    def from_dict(
        cls,
        auth: RuntimeAuthContext,
        value: Mapping[str, object],
        *,
        allowed_kinds: frozenset[str] = _MESSAGE_KINDS,
    ) -> MessageSubmission:
        if not isinstance(auth, RuntimeAuthContext):
            raise _invalid("Authenticated runtime context is required")
        canonical = StrictJson.canonical_object(value)
        data = StrictJson.object(canonical.encode("utf-8"), expected_fields=_MESSAGE_FIELDS)
        if data["schema"] != "counterfoil-runtime-message-request-v1":
            raise _invalid("Unknown message request schema")
        if data["project_id"] != auth.project_id or data["replica_id"] != auth.replica_id:
            raise FacadeError("identity-mismatch", 400, "Message identity does not match")
        kind = data["kind"]
        if not isinstance(kind, str) or kind not in allowed_kinds:
            raise _invalid("Message kind is not allowed by this route")
        if not isinstance(data["payload"], dict):
            raise _invalid("payload must be a JSON object")
        for label in ("related_work_refs", "related_record_refs"):
            refs = data[label]
            if not isinstance(refs, list) or len(refs) > MAX_COLLECTION_ITEMS:
                raise _invalid(f"{label} must be a bounded JSON array")
            for ref in refs:
                _reference(ref, label)
        for label in ("source_revision", "expected_target_revision"):
            revision = data[label]
            if revision is not None and not isinstance(revision, dict):
                raise _invalid(f"{label} must be null or a revision object")
        response_to = data["response_to_message_id"]
        if response_to is not None:
            _identifier(response_to, "response_to_message_id")
        target = RuntimeAddress(
            auth.project_id,
            auth.replica_id,
            _identifier(data["target_runtime_id"], "target_runtime_id"),
        )
        return cls(
            target=target,
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            target_entity_id=_identifier(data["target_entity_id"], "target_entity_id"),
            message_id=_identifier(data["message_id"], "message_id"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            kind=kind,
            _canonical=canonical,
        )

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class JsonRequest:
    """An exact, immutable JSON request for an owning domain service."""

    schema: str
    _canonical: str

    @classmethod
    def from_dict(
        cls,
        value: Mapping[str, object],
        *,
        schema: str,
        expected_fields: frozenset[str] | None = None,
    ) -> JsonRequest:
        canonical = StrictJson.canonical_object(value)
        data = StrictJson.object(canonical.encode("utf-8"), expected_fields=expected_fields)
        if data.get("schema") != schema:
            raise _invalid("Unknown request schema")
        return cls(schema=schema, _canonical=canonical)

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


def _pinned_data(
    auth: RuntimeAuthContext,
    value: Mapping[str, object],
    *,
    schema: str,
    fields: frozenset[str],
) -> tuple[dict[str, Any], str]:
    if not isinstance(auth, RuntimeAuthContext):
        raise _invalid("Authenticated runtime context is required")
    canonical = StrictJson.canonical_object(value)
    data = StrictJson.object(canonical.encode("utf-8"), expected_fields=fields)
    if data["schema"] != schema:
        raise _invalid("Unknown request schema")
    if data.get("project_id") != auth.project_id or data.get("replica_id") != auth.replica_id:
        raise FacadeError("identity-mismatch", 400, "Request identity does not match")
    return data, canonical


@dataclass(frozen=True)
class MessageImportRequest:
    _canonical: str

    @classmethod
    def from_dict(
        cls, auth: RuntimeAuthContext, value: Mapping[str, object]
    ) -> MessageImportRequest:
        data, canonical = _pinned_data(
            auth,
            value,
            schema="counterfoil-runtime-message-import-v1",
            fields=_MESSAGE_IMPORT_FIELDS,
        )
        if not isinstance(data["envelope"], dict) or not isinstance(data["routing"], dict):
            raise _invalid("Import envelope and routing must be JSON objects")
        return cls(canonical)

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class ProjectionBuildRequest:
    runtime: RuntimeAddress
    invocation_id: str
    _canonical: str

    @classmethod
    def from_dict(
        cls, auth: RuntimeAuthContext, value: Mapping[str, object]
    ) -> ProjectionBuildRequest:
        canonical = StrictJson.canonical_object(value)
        data = StrictJson.object(
            canonical.encode("utf-8"), expected_fields=_PROJECTION_BUILD_FIELDS
        )
        if data["schema"] != "counterfoil-runtime-projection-build-request-v1":
            raise _invalid("Unknown request schema")
        try:
            runtime = RuntimeAddress.from_dict(data["runtime"])
        except ValueError as exc:
            raise _invalid("Projection runtime address is invalid") from exc
        if (runtime.project_id, runtime.replica_id) != (auth.project_id, auth.replica_id):
            raise FacadeError("identity-mismatch", 400, "Request identity does not match")
        agent_id = data["agent_id"]
        if agent_id is not None:
            _identifier(agent_id, "agent_id")
        work_ref = data["work_ref"]
        if work_ref is not None:
            _reference(work_ref, "work_ref")
        _reference(data["purpose"], "purpose")
        budget = data["input_byte_budget"]
        if type(budget) is not int or not 1 <= budget <= 2_000_000:
            raise _invalid("input_byte_budget must be between 1 and 2000000")
        return cls(runtime, _identifier(data["invocation_id"], "invocation_id"), canonical)

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class InvocationPrepareRequest:
    target: RuntimeAddress
    target_entity_id: str
    invocation_id: str
    projection_id: str
    expected_digest: str
    visible_thread_id: str
    retry_key: str
    _canonical: str

    @classmethod
    def from_dict(
        cls, auth: RuntimeAuthContext, value: Mapping[str, object]
    ) -> InvocationPrepareRequest:
        data, canonical = _pinned_data(
            auth,
            value,
            schema="counterfoil-invocation-prepare-request-v1",
            fields=_INVOCATION_PREPARE_FIELDS,
        )
        target = RuntimeAddress(
            auth.project_id,
            auth.replica_id,
            _identifier(data["target_runtime_id"], "target_runtime_id"),
        )
        return cls(
            target=target,
            target_entity_id=_identifier(data["target_entity_id"], "target_entity_id"),
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            projection_id=_identifier(data["projection_id"], "projection_id"),
            expected_digest=_digest(data["expected_digest"]),
            visible_thread_id=_identifier(data["visible_thread_id"], "visible_thread_id"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            _canonical=canonical,
        )

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class InvocationFocusRequest:
    invocation_id: str
    target: RuntimeAddress
    target_entity_id: str
    expected_revision: int
    retry_key: str
    _canonical: str

    @classmethod
    def from_dict(
        cls, auth: RuntimeAuthContext, value: Mapping[str, object]
    ) -> InvocationFocusRequest:
        data, canonical = _pinned_data(
            auth,
            value,
            schema="counterfoil-runtime-focus-request-v1",
            fields=_INVOCATION_FOCUS_FIELDS,
        )
        return cls(
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            target=RuntimeAddress(
                auth.project_id,
                auth.replica_id,
                _identifier(data["target_runtime_id"], "target_runtime_id"),
            ),
            target_entity_id=_identifier(data["target_entity_id"], "target_entity_id"),
            expected_revision=_nonnegative(data["expected_revision"], "expected_revision"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            _canonical=canonical,
        )

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class TerminalPrepareRequest:
    invocation_id: str
    expected_revision: int
    retry_key: str
    _canonical: str

    @classmethod
    def from_dict(
        cls, auth: RuntimeAuthContext, value: Mapping[str, object]
    ) -> TerminalPrepareRequest:
        data, canonical = _pinned_data(
            auth,
            value,
            schema="counterfoil-terminal-prepare-request-v1",
            fields=_TERMINAL_PREPARE_FIELDS,
        )
        return cls(
            invocation_id=_identifier(data["invocation_id"], "invocation_id"),
            expected_revision=_nonnegative(data["expected_revision"], "expected_revision"),
            retry_key=_identifier(data["retry_key"], "retry_key"),
            _canonical=canonical,
        )

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class TerminalOpenRequest:
    invocation_id: str
    expected_revision: int
    retry_key: str
    provider: str
    provider_version: str
    _canonical: str

    @classmethod
    def from_dict(
        cls, auth: RuntimeAuthContext, value: Mapping[str, object]
    ) -> TerminalOpenRequest:
        data, canonical = _pinned_data(
            auth,
            value,
            schema="counterfoil-terminal-open-request-v1",
            fields=_TERMINAL_PREPARE_FIELDS | {"provider", "provider_version"},
        )
        return cls(
            _identifier(data["invocation_id"], "invocation_id"),
            _nonnegative(data["expected_revision"], "expected_revision"),
            _identifier(data["retry_key"], "retry_key"),
            _identifier(data["provider"], "provider"),
            _reference(data["provider_version"], "provider_version", 160),
            canonical,
        )

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


@dataclass(frozen=True)
class ProjectionLookupRequest:
    invocation_id: str
    projection_id: str
    expected_digest: str
    cursor: OpaqueCursor | None = None
    limit: int = MAX_PAGE_SIZE

    def __post_init__(self) -> None:
        _identifier(self.invocation_id, "invocation_id")
        _identifier(self.projection_id, "projection_id")
        _digest(self.expected_digest)
        if self.cursor is not None and not isinstance(self.cursor, OpaqueCursor):
            raise _invalid("cursor must be opaque text")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise _invalid(f"limit must be between 1 and {MAX_PAGE_SIZE}")


@dataclass(frozen=True)
class UseGateRequest:
    invocation_id: str
    use_name: str
    projection_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.invocation_id, "invocation_id")
        _identifier(self.use_name, "use_name")
        if self.projection_id is not None:
            _identifier(self.projection_id, "projection_id")


@dataclass(frozen=True)
class FacadeResponse:
    status_code: int
    operation: str
    mutation: bool
    _canonical: str

    @classmethod
    def create(
        cls,
        operation: str,
        value: Mapping[str, object],
        *,
        mutation: bool,
        status_code: int = 200,
    ) -> FacadeResponse:
        _reference(operation, "operation", 160)
        if type(status_code) is not int or not 200 <= status_code <= 299:
            raise ValueError("Facade success status must be 2xx")
        return cls(status_code, operation, mutation, StrictJson.canonical_object(value))

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)


class RuntimeReadServices(Protocol):
    """Read-only services opened and schema-verified outside the facade."""

    def migration_preview(self) -> Mapping[str, object]: ...

    def entity_resolve(self, request: EntitySelector) -> Mapping[str, object]: ...

    def entity_children(self, request: PageRequest) -> Mapping[str, object]: ...

    def entity_registration_preview(
        self, request: EntityRegistrationRequest
    ) -> Mapping[str, object]: ...

    def runtime_status(self, request: IdentifierRequest) -> Mapping[str, object]: ...

    def message_page(self, request: PageRequest) -> Mapping[str, object]: ...

    def message_status(self, request: IdentifierRequest) -> Mapping[str, object]: ...

    def projection_retrieve(self, request: ProjectionLookupRequest) -> Mapping[str, object]: ...

    def projection_why(self, request: ProjectionLookupRequest) -> Mapping[str, object]: ...

    def projection_use_gate(self, request: UseGateRequest) -> Mapping[str, object]: ...

    def invocation_status(self, request: IdentifierRequest) -> Mapping[str, object]: ...

    def terminal_status(self, request: IdentifierRequest) -> Mapping[str, object]: ...


class RuntimeMutationServices(Protocol):
    """Explicit mutation services; provider execution is intentionally absent."""

    def migration_apply(self, request: MigrationApplyRequest) -> Mapping[str, object]: ...

    def entity_register(self, request: EntityRegistrationRequest) -> Mapping[str, object]: ...

    def entity_reparent(self, request: ReparentRequest) -> Mapping[str, object]: ...

    def entity_tombstone(self, request: StructuralChangeRequest) -> Mapping[str, object]: ...

    def entity_restore(self, request: StructuralChangeRequest) -> Mapping[str, object]: ...

    def runtime_activate(self, request: IdentifierRequest) -> Mapping[str, object]: ...

    def runtime_release(self, request: IdentifierRequest) -> Mapping[str, object]: ...

    def runtime_drain(self, request: DrainRequest) -> Mapping[str, object]: ...

    def message_enqueue(self, request: MessageSubmission) -> Mapping[str, object]: ...

    def message_import(self, request: MessageImportRequest) -> Mapping[str, object]: ...

    def projection_build(self, request: ProjectionBuildRequest) -> Mapping[str, object]: ...

    def invocation_prepare(self, request: InvocationPrepareRequest) -> Mapping[str, object]: ...

    def invocation_focus(self, request: InvocationFocusRequest) -> Mapping[str, object]: ...

    def terminal_prepare(self, request: TerminalPrepareRequest) -> Mapping[str, object]: ...

    def terminal_open(self, request: TerminalOpenRequest) -> Mapping[str, object]: ...


class RuntimeFacade:
    """One authenticated project/replica facade over injected domain services."""

    def __init__(
        self,
        auth: RuntimeAuthContext,
        reads: RuntimeReadServices,
        mutations: RuntimeMutationServices | None,
    ) -> None:
        if not isinstance(auth, RuntimeAuthContext):
            raise ValueError("RuntimeFacade requires an authenticated context")
        if reads is None:
            raise ValueError("RuntimeFacade requires read-only services")
        self.auth = auth
        self.reads = reads
        self.mutations = mutations

    @classmethod
    def for_read(cls, auth: RuntimeAuthContext, reads: RuntimeReadServices) -> RuntimeFacade:
        return cls(auth, reads, None)

    @classmethod
    def for_mutation(
        cls,
        auth: RuntimeAuthContext,
        reads: RuntimeReadServices,
        mutations: RuntimeMutationServices,
    ) -> RuntimeFacade:
        if mutations is None:
            raise ValueError("Mutation services are required")
        return cls(auth, reads, mutations)

    def address(self, runtime_id: str) -> RuntimeAddress:
        return RuntimeAddress(
            self.auth.project_id,
            self.auth.replica_id,
            _identifier(runtime_id, "runtime_id"),
        )

    def _bound(self, address: RuntimeAddress) -> None:
        if not isinstance(address, RuntimeAddress) or (
            address.project_id,
            address.replica_id,
        ) != (self.auth.project_id, self.auth.replica_id):
            raise FacadeError(
                "identity-mismatch", 400, "Runtime address does not match this project replica"
            )

    def _response(
        self,
        operation: str,
        value: Mapping[str, object] | FacadeResponse,
        *,
        mutation: bool,
        status_code: int = 200,
    ) -> FacadeResponse:
        if isinstance(value, FacadeResponse):
            if value.mutation != mutation:
                raise FacadeError(
                    "local-operation-failed", 500, "Runtime service returned an invalid result"
                )
            result = value
        elif isinstance(value, Mapping):
            result = FacadeResponse.create(
                operation, value, mutation=mutation, status_code=status_code
            )
        else:
            raise FacadeError(
                "local-operation-failed", 500, "Runtime service returned an invalid result"
            )
        body = result.as_dict()
        for key, expected in (
            ("project_id", self.auth.project_id),
            ("replica_id", self.auth.replica_id),
        ):
            if key in body and body[key] != expected:
                raise FacadeError(
                    "local-operation-failed", 500, "Runtime service crossed its identity scope"
                )
        return result

    def _mutation_service(self) -> RuntimeMutationServices:
        if self.mutations is None:
            raise FacadeError(
                "runtime-unavailable", 409, "Explicit mutation services are unavailable"
            )
        return self.mutations

    def migration_preview(self) -> FacadeResponse:
        return self._response(
            "migration-preview", self.reads.migration_preview(), mutation=False
        )

    def migration_apply(self, expected_digest: str) -> FacadeResponse:
        request = MigrationApplyRequest(expected_digest)
        return self._response(
            "migration-apply",
            self._mutation_service().migration_apply(request),
            mutation=True,
        )

    def entity_resolve(
        self, *, entity_id: str | None = None, runtime_id: str | None = None
    ) -> FacadeResponse:
        runtime = None if runtime_id is None else self.address(runtime_id)
        request = EntitySelector(entity_id=entity_id, runtime=runtime)
        return self._response(
            "entity-resolve", self.reads.entity_resolve(request), mutation=False
        )

    def entity_children(self, request: PageRequest) -> FacadeResponse:
        self._bound(request.target)
        return self._response(
            "entity-children", self.reads.entity_children(request), mutation=False
        )

    def entity_register(self, request: EntityRegistrationRequest) -> FacadeResponse:
        self._bound(request.parent)
        if not request.apply:
            return self._response(
                "entity-register-preview",
                self.reads.entity_registration_preview(request),
                mutation=False,
            )
        return self._response(
            "entity-register-apply",
            self._mutation_service().entity_register(request),
            mutation=True,
        )

    def entity_reparent(self, request: ReparentRequest) -> FacadeResponse:
        self._bound(request.runtime)
        self._bound(request.parent)
        return self._response(
            "entity-reparent",
            self._mutation_service().entity_reparent(request),
            mutation=True,
        )

    def entity_tombstone(self, request: StructuralChangeRequest) -> FacadeResponse:
        self._bound(request.runtime)
        return self._response(
            "entity-tombstone",
            self._mutation_service().entity_tombstone(request),
            mutation=True,
        )

    def entity_restore(self, request: StructuralChangeRequest) -> FacadeResponse:
        self._bound(request.runtime)
        return self._response(
            "entity-restore",
            self._mutation_service().entity_restore(request),
            mutation=True,
        )

    def runtime_status(self, address: RuntimeAddress) -> FacadeResponse:
        self._bound(address)
        return self._response(
            "runtime-status",
            self.reads.runtime_status(IdentifierRequest(address.runtime_id)),
            mutation=False,
        )

    def runtime_activate(self, address: RuntimeAddress) -> FacadeResponse:
        self._bound(address)
        return self._response(
            "runtime-activate",
            self._mutation_service().runtime_activate(IdentifierRequest(address.runtime_id)),
            mutation=True,
        )

    def runtime_release(self, address: RuntimeAddress) -> FacadeResponse:
        self._bound(address)
        return self._response(
            "runtime-release",
            self._mutation_service().runtime_release(IdentifierRequest(address.runtime_id)),
            mutation=True,
        )

    def runtime_drain(self, limit: int = MAX_PAGE_SIZE) -> FacadeResponse:
        return self._response(
            "runtime-drain",
            self._mutation_service().runtime_drain(DrainRequest(limit)),
            mutation=True,
        )

    def message_page(self, request: PageRequest) -> FacadeResponse:
        self._bound(request.target)
        return self._response("message-page", self.reads.message_page(request), mutation=False)

    def message_status(self, message_id: str) -> FacadeResponse:
        return self._response(
            "message-status",
            self.reads.message_status(IdentifierRequest(message_id)),
            mutation=False,
        )

    def message_enqueue(self, request: MessageSubmission) -> FacadeResponse:
        self._bound(request.target)
        return self._response(
            "message-enqueue",
            self._mutation_service().message_enqueue(request),
            mutation=True,
            status_code=201,
        )

    def message_import(self, request: MessageImportRequest) -> FacadeResponse:
        if not isinstance(request, MessageImportRequest):
            raise _invalid("A strict message import request is required")
        return self._response(
            "message-import",
            self._mutation_service().message_import(request),
            mutation=True,
            status_code=201,
        )

    def projection_build(self, request: ProjectionBuildRequest) -> FacadeResponse:
        if not isinstance(request, ProjectionBuildRequest):
            raise _invalid("A strict projection build request is required")
        self._bound(request.runtime)
        return self._response(
            "projection-build",
            self._mutation_service().projection_build(request),
            mutation=True,
            status_code=201,
        )

    def projection_retrieve(self, request: ProjectionLookupRequest) -> FacadeResponse:
        return self._response(
            "projection-retrieve",
            self.reads.projection_retrieve(request),
            mutation=False,
        )

    def projection_why(self, request: ProjectionLookupRequest) -> FacadeResponse:
        return self._response(
            "projection-why", self.reads.projection_why(request), mutation=False
        )

    def projection_use_gate(self, request: UseGateRequest) -> FacadeResponse:
        return self._response(
            "projection-use-gate",
            self.reads.projection_use_gate(request),
            mutation=False,
        )

    def invocation_prepare(self, request: InvocationPrepareRequest) -> FacadeResponse:
        if not isinstance(request, InvocationPrepareRequest):
            raise _invalid("A strict invocation prepare request is required")
        self._bound(request.target)
        return self._response(
            "invocation-prepare",
            self._mutation_service().invocation_prepare(request),
            mutation=True,
            status_code=201,
        )

    def invocation_status(self, invocation_id: str) -> FacadeResponse:
        return self._response(
            "invocation-status",
            self.reads.invocation_status(IdentifierRequest(invocation_id)),
            mutation=False,
        )

    def invocation_focus(self, request: InvocationFocusRequest) -> FacadeResponse:
        if not isinstance(request, InvocationFocusRequest):
            raise _invalid("A strict invocation focus request is required")
        self._bound(request.target)
        return self._response(
            "invocation-focus",
            self._mutation_service().invocation_focus(request),
            mutation=True,
            status_code=201,
        )

    def terminal_prepare(self, request: TerminalPrepareRequest) -> FacadeResponse:
        if not isinstance(request, TerminalPrepareRequest):
            raise _invalid("A strict terminal prepare request is required")
        return self._response(
            "terminal-prepare",
            self._mutation_service().terminal_prepare(request),
            mutation=True,
            status_code=201,
        )

    def terminal_status(self, invocation_id: str) -> FacadeResponse:
        return self._response(
            "terminal-status",
            self.reads.terminal_status(IdentifierRequest(invocation_id)),
            mutation=False,
        )

    def terminal_open(self, request: TerminalOpenRequest) -> FacadeResponse:
        if not isinstance(request, TerminalOpenRequest):
            raise _invalid("A strict terminal open request is required")
        return self._response(
            "terminal-open",
            self._mutation_service().terminal_open(request),
            mutation=True,
            status_code=201,
        )


def _canonical_digest(value: Mapping[str, object]) -> str:
    return hashlib.sha256(StrictJson.canonical_object(value).encode("utf-8")).hexdigest()


def _public_cursor(value: Mapping[str, object]) -> str:
    raw = StrictJson.canonical_object(value).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _cursor_payload(cursor: OpaqueCursor, expected: Mapping[str, object]) -> dict[str, Any]:
    try:
        padding = "=" * (-len(cursor.value) % 4)
        raw = base64.b64decode(cursor.value + padding, altchars=b"-_", validate=True)
        value = StrictJson.object(raw, maximum_bytes=MAX_CURSOR_BYTES)
    except (ValueError, UnicodeError) as exc:
        raise FacadeError("invalid-cursor", 400, "Invalid runtime cursor") from exc
    fields = frozenset(
        {
            "schema",
            "operation",
            "project_id",
            "replica_id",
            "target_runtime_id",
            "subject_id",
            "query_digest",
            "page_size",
            "source_revision",
            "after",
        }
    )
    if set(value) != fields or value.get("schema") != "counterfoil-runtime-cursor-v1":
        raise FacadeError("invalid-cursor", 400, "Invalid runtime cursor")
    if value.get("source_revision") != expected.get("source_revision"):
        raise FacadeError("stale-cursor", 409, "Runtime cursor source changed")
    if any(
        value.get(key) != expected_value
        for key, expected_value in expected.items()
        if key != "source_revision"
    ):
        raise FacadeError("invalid-cursor", 400, "Runtime cursor scope does not match")
    if type(value.get("after")) is not int or value["after"] < 0:
        raise FacadeError("invalid-cursor", 400, "Invalid runtime cursor position")
    return value


class ExistingRuntimeReads:
    """Read an already-cut-over store without installing or repairing any schema."""

    def __init__(self, auth: RuntimeAuthContext, store: RuntimeStore) -> None:
        self.auth = auth
        self.store = store
        with store.transaction() as database:
            root = database.execute(
                "SELECT runtime_id FROM runtime_entities WHERE entity_id=? AND kind='project'",
                (auth.project_id,),
            ).fetchone()
        if root is None or root["runtime_id"] != f"runtime:{auth.replica_id}":
            raise FacadeError(
                "runtime-unavailable", 409, "Runtime contract identity is unavailable"
            )

    @staticmethod
    def _table(database: Any, name: str) -> bool:
        return (
            database.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
            is not None
        )

    def _structural_revision(self, database: Any) -> int:
        if self._table(database, "runtime_registry_state"):
            row = database.execute(
                "SELECT structural_revision FROM runtime_registry_state WHERE project_id=?",
                (self.auth.project_id,),
            ).fetchone()
            if row is not None:
                return row["structural_revision"]
        row = database.execute(
            "SELECT COALESCE(MAX(revision), 0) AS revision FROM runtime_structure"
        ).fetchone()
        return row["revision"]

    def _entity(self, database: Any, *, clause: str, value: str) -> dict[str, object]:
        row = database.execute(
            "SELECT e.*, s.parent_runtime_id, COALESCE(s.tombstoned, 0) AS tombstoned "
            "FROM runtime_entities e LEFT JOIN runtime_structure s "
            "ON s.child_runtime_id=e.runtime_id "
            f"WHERE e.{clause}=?",
            (value,),
        ).fetchone()
        if row is None:
            raise FacadeError("runtime-not-found", 404, "Runtime entity was not found")
        try:
            owner = json.loads(row["owner_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise FacadeError(
                "local-operation-failed", 500, "Stored runtime owner is invalid"
            ) from exc
        parent = row["parent_runtime_id"]
        return {
            "schema": "counterfoil-runtime-detail-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "entity_id": row["entity_id"],
            "runtime": RuntimeAddress(
                self.auth.project_id, self.auth.replica_id, row["runtime_id"]
            ).as_dict(),
            "parent_runtime": (
                None
                if parent is None
                else RuntimeAddress(
                    self.auth.project_id, self.auth.replica_id, parent
                ).as_dict()
            ),
            "kind": row["kind"],
            "owner_ref": owner.get("owner_ref") if isinstance(owner, dict) else None,
            "owner_version": owner.get("owner_version") if isinstance(owner, dict) else None,
            "state": row["state"],
            "tombstoned": bool(row["tombstoned"] or row["state"] == "tombstoned"),
            "structural_revision": self._structural_revision(database),
            "active": False,
            "completeness": {
                "checkpoint": "current-row",
                "pending_messages": "current-row-count",
                "process_state": "not-observed",
            },
        }

    def migration_preview(self) -> Mapping[str, object]:
        from .runtime_migration import preview_runtime_migration

        return preview_runtime_migration(self.auth.project_root)

    def entity_resolve(self, request: EntitySelector) -> Mapping[str, object]:
        with self.store.transaction() as database:
            if request.entity_id is not None:
                return self._entity(database, clause="entity_id", value=request.entity_id)
            assert request.runtime is not None
            return self._entity(database, clause="runtime_id", value=request.runtime.runtime_id)

    def runtime_status(self, request: IdentifierRequest) -> Mapping[str, object]:
        with self.store.transaction() as database:
            detail = self._entity(database, clause="runtime_id", value=request.value)
            pending = database.execute(
                "SELECT COUNT(*) AS count FROM runtime_mailbox "
                "WHERE target_runtime_id=? AND state IN ('pending', 'processing')",
                (request.value,),
            ).fetchone()["count"]
            checkpoint = database.execute(
                "SELECT generation, updated_at FROM runtime_checkpoints WHERE runtime_id=?",
                (request.value,),
            ).fetchone()
        detail["pending_messages"] = pending
        detail["checkpoint"] = None if checkpoint is None else dict(checkpoint)
        return detail

    def entity_children(self, request: PageRequest) -> Mapping[str, object]:
        with self.store.transaction() as database:
            revision = self._structural_revision(database)
            source_revision = str(revision)
            expected = {
                "operation": "entity-children",
                "project_id": self.auth.project_id,
                "replica_id": self.auth.replica_id,
                "target_runtime_id": request.target.runtime_id,
                "query_digest": None,
                "page_size": request.limit,
                "source_revision": source_revision,
            }
            after = ""
            if request.cursor is not None:
                payload = _cursor_payload(request.cursor, expected)
                after = payload["subject_id"] or ""
                if not isinstance(after, str):
                    raise FacadeError("invalid-cursor", 400, "Invalid runtime cursor")
            rows = database.execute(
                "SELECT e.*, s.parent_runtime_id, s.tombstoned "
                "FROM runtime_structure s JOIN runtime_entities e "
                "ON e.runtime_id=s.child_runtime_id "
                "WHERE s.parent_runtime_id=? AND s.child_runtime_id>? "
                "ORDER BY s.child_runtime_id LIMIT ?",
                (request.target.runtime_id, after, request.limit + 1),
            ).fetchall()
            items = [
                self._entity(database, clause="runtime_id", value=row["runtime_id"])
                for row in rows[: request.limit]
            ]
        has_more = len(rows) > request.limit
        next_cursor = None
        if has_more and items:
            cursor = {
                **expected,
                "schema": "counterfoil-runtime-cursor-v1",
                "subject_id": items[-1]["runtime"]["runtime_id"],
                "after": 0,
            }
            next_cursor = _public_cursor(cursor)
        return {
            "schema": "counterfoil-runtime-page-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "target_runtime": request.target.as_dict(),
            "structural_revision": revision,
            "items": items,
            "next_cursor": next_cursor,
            "complete": not has_more,
            "source_revisions": {"structure": revision},
            "limits": {"requested_page_size": request.limit, "max_page_size": MAX_PAGE_SIZE},
        }

    def entity_registration_preview(
        self, request: EntityRegistrationRequest
    ) -> Mapping[str, object]:
        from .runtime_registry import runtime_id_for

        with self.store.transaction() as database:
            self._entity(database, clause="runtime_id", value=request.parent.runtime_id)
            revision = self._structural_revision(database)
        status = "available" if request.owner_ref == "owner:runtime-local" else "needs-owner"
        preview: dict[str, object] = {
            "schema": "counterfoil-entity-registration-preview-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "entity_id": request.entity_id,
            "runtime": RuntimeAddress(
                self.auth.project_id,
                self.auth.replica_id,
                runtime_id_for(self.auth.project_id, request.entity_id),
            ).as_dict(),
            "parent_runtime": request.parent.as_dict(),
            "owner_ref": request.owner_ref,
            "retry_key": request.retry_key,
            "structural_revision": revision,
            "owner_status": status,
            "ready": status == "available",
        }
        preview["expected_digest"] = _canonical_digest(preview)
        return preview

    def _mailbox_revision(self, database: Any, runtime_id: str) -> str:
        row = database.execute(
            "SELECT COUNT(*) AS count, COALESCE(MAX(sequence), 0) AS sequence, "
            "COALESCE(MAX(updated_at), '') AS updated_at FROM runtime_mailbox "
            "WHERE target_runtime_id=?",
            (runtime_id,),
        ).fetchone()
        return _canonical_digest(dict(row))

    def _message(self, row: Any) -> dict[str, object]:
        return {
            "schema": "counterfoil-runtime-message-receipt-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "sequence": row["sequence"],
            "envelope": json.loads(row["envelope_json"]),
            "digest": row["digest"],
            "state": row["state"],
            "attempt_count": row["attempt_count"],
            "lease": (
                None
                if row["lease_owner"] is None
                else {"owner": row["lease_owner"], "expires_at": row["lease_expires_at"]}
            ),
            "result": None if row["result_json"] is None else json.loads(row["result_json"]),
            "refusal_reason": row["refusal_reason"],
            "import_handoff_ref": row["import_handoff_ref"],
            "awaiting_external": bool(row["awaiting_external"]),
            "external_owner_ref": row["external_owner_ref"],
            "expected_owner_version": row["expected_owner_version"],
            "resulting_owner_version": row["resulting_owner_version"],
            "observations": {
                key: row[key]
                for key in (
                    "created_at",
                    "delivered_at",
                    "acknowledged_at",
                    "resolved_at",
                    "failed_at",
                    "updated_at",
                )
            },
        }

    def message_page(self, request: PageRequest) -> Mapping[str, object]:
        with self.store.transaction() as database:
            source_revision = self._mailbox_revision(database, request.target.runtime_id)
            expected = {
                "operation": "message-page",
                "project_id": self.auth.project_id,
                "replica_id": self.auth.replica_id,
                "target_runtime_id": request.target.runtime_id,
                "subject_id": None,
                "query_digest": None,
                "page_size": request.limit,
                "source_revision": source_revision,
            }
            after = 0
            if request.cursor is not None:
                after = _cursor_payload(request.cursor, expected)["after"]
            rows = database.execute(
                "SELECT * FROM runtime_mailbox WHERE target_runtime_id=? AND sequence>? "
                "ORDER BY sequence LIMIT ?",
                (request.target.runtime_id, after, request.limit + 1),
            ).fetchall()
        visible = rows[: request.limit]
        has_more = len(rows) > request.limit
        next_cursor = None
        if has_more:
            next_cursor = _public_cursor(
                {
                    **expected,
                    "schema": "counterfoil-runtime-cursor-v1",
                    "after": visible[-1]["sequence"],
                }
            )
        return {
            "schema": "counterfoil-runtime-message-page-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "target_runtime": request.target.as_dict(),
            "items": [self._message(row) for row in visible],
            "next_cursor": next_cursor,
            "complete": not has_more,
            "source_revisions": {"mailbox": source_revision},
            "limits": {"requested_page_size": request.limit, "max_page_size": MAX_PAGE_SIZE},
        }

    def message_status(self, request: IdentifierRequest) -> Mapping[str, object]:
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=?", (request.value,)
            ).fetchone()
        if row is None:
            raise FacadeError("message-not-found", 404, "Runtime message was not found")
        return self._message(row)

    def _projection_context(
        self, request: ProjectionLookupRequest, row: Any, *, reasons_only: bool
    ) -> dict[str, object]:
        return {
            "operation": "projection-why" if reasons_only else "projection-retrieve",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "target_runtime_id": row["runtime_id"],
            "subject_id": request.projection_id,
            "query_digest": request.expected_digest,
            "page_size": request.limit,
            "source_revision": _canonical_digest(
                {"digest": row["digest"], "input_count": row["input_count"]}
            ),
        }

    def _projection(
        self, request: ProjectionLookupRequest, *, reasons_only: bool = False
    ) -> tuple[Any, list[Any]]:
        """Read small receipt metadata and at most one indexed page plus lookahead."""
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT runtime_id, digest, "
                "json_remove(receipt_json, '$.inputs', '$.record_pins') AS receipt_json, "
                "(SELECT COUNT(*) FROM runtime_projection_inputs i "
                "WHERE i.projection_id=p.projection_id) AS input_count "
                "FROM runtime_projections p WHERE projection_id=? AND invocation_id=?",
                (request.projection_id, request.invocation_id),
            ).fetchone()
            if row is None:
                raise FacadeError(
                    "projection-not-found", 404, "Runtime projection was not found"
                )
            if row["digest"] != request.expected_digest:
                raise FacadeError("stale-projection", 409, "Projection digest changed")
            expected = self._projection_context(request, row, reasons_only=reasons_only)
            after = (
                0
                if request.cursor is None
                else _cursor_payload(request.cursor, expected)["after"]
            )
            inputs = database.execute(
                "SELECT * FROM runtime_projection_inputs WHERE projection_id=? "
                "AND ordinal>=? ORDER BY ordinal LIMIT ?",
                (request.projection_id, after, request.limit + 1),
            ).fetchall()
        return row, inputs

    def _projection_page(
        self, request: ProjectionLookupRequest, *, reasons_only: bool
    ) -> Mapping[str, object]:
        row, rows = self._projection(request, reasons_only=reasons_only)
        expected = self._projection_context(request, row, reasons_only=reasons_only)
        source_revision = expected["source_revision"]
        visible = rows[: request.limit]
        has_more = len(rows) > request.limit
        items = []
        for item in visible:
            value = {
                "ordinal": item["ordinal"],
                "source_runtime": RuntimeAddress(
                    item["source_project_id"],
                    item["source_replica_id"],
                    item["source_runtime_id"],
                ).as_dict(),
                "source_kind": item["source_kind"],
                "source_id": item["source_id"],
                "revision": item["revision"],
                "digest": item["digest"],
                "boundary": item["boundary"],
                "use_name": item["use_name"],
                "selected": bool(item["selected"]),
                "reason_code": item["reason_code"],
                "reason_text": item["reason_text"],
                "relevance": item["relevance"],
            }
            items.append(value)
        next_cursor = None
        if has_more:
            next_cursor = _public_cursor(
                {
                    **expected,
                    "schema": "counterfoil-runtime-cursor-v1",
                    "after": visible[-1]["ordinal"] + 1,
                }
            )
        receipt = json.loads(row["receipt_json"])
        receipt.pop("inputs", None)
        receipt.pop("record_pins", None)
        return {
            "schema": "counterfoil-runtime-projection-page-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "invocation_id": request.invocation_id,
            "projection_id": request.projection_id,
            "projection": receipt,
            "items": items,
            "next_cursor": next_cursor,
            "complete": not has_more,
            "source_revisions": {"projection": source_revision},
            "limits": {"requested_page_size": request.limit, "max_page_size": MAX_PAGE_SIZE},
        }

    def projection_retrieve(self, request: ProjectionLookupRequest) -> Mapping[str, object]:
        return self._projection_page(request, reasons_only=False)

    def projection_why(self, request: ProjectionLookupRequest) -> Mapping[str, object]:
        return self._projection_page(request, reasons_only=True)

    def projection_use_gate(self, request: UseGateRequest) -> Mapping[str, object]:
        from .runtime_retrieval import UseGate

        view = self.store.saved_invocation_view(request.invocation_id)
        decision = UseGate(view).check(
            request.invocation_id, request.use_name, request.projection_id
        )
        return {
            "schema": "counterfoil-runtime-use-gate-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            **decision.as_dict(),
            "ready": decision.status == "allowed",
            "reasons": [] if decision.status == "allowed" else [decision.status],
        }

    def _invocation(self, request: IdentifierRequest) -> dict[str, object]:
        with self.store.transaction() as database:
            if not self._table(database, "runtime_invocation_receipts"):
                raise FacadeError(
                    "runtime-unavailable", 409, "Invocation receipts are unavailable"
                )
            row = database.execute(
                "SELECT receipt_json FROM runtime_invocation_receipts WHERE invocation_id=?",
                (request.value,),
            ).fetchone()
        if row is None:
            raise FacadeError("runtime-not-found", 404, "Runtime invocation was not found")
        value = json.loads(row["receipt_json"])
        for key in (
            "terminal_evidence_json",
            "terminal_acquisition_token",
            "provider_session_id",
        ):
            value.pop(key, None)
        return {
            "schema": "counterfoil-runtime-invocation-receipt-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            **value,
        }

    def invocation_status(self, request: IdentifierRequest) -> Mapping[str, object]:
        return self._invocation(request)

    def terminal_status(self, request: IdentifierRequest) -> Mapping[str, object]:
        return {
            **self._invocation(request),
            "schema": "counterfoil-terminal-handoff-status-v1",
            "transport": "manual-terminal",
            "provider_started": False,
        }


class ExplicitRuntimeMutations:
    """Explicit-write adapter for core services plus an injectable invocation-ledger port."""

    def __init__(
        self,
        auth: RuntimeAuthContext,
        store: RuntimeStore,
        reads: ExistingRuntimeReads,
        *,
        invocation_port: RuntimeMutationServices | None = None,
    ) -> None:
        self.auth = auth
        self.store = store
        self.reads = reads
        self.invocation_port = invocation_port
        self._registry: Any = None
        self._owner: Any = None
        self._messages: Any = None
        self._manager: Any = None
        self._scheduler: Any = None

    def _core(self) -> tuple[Any, Any, Any, Any, Any]:
        if self._registry is None:
            from .owner_adapters import LocalOwnerAdapter
            from .runtime import RuntimeManager
            from .runtime_messages import MessageService
            from .runtime_registry import RuntimeRegistry
            from .runtime_scheduler import RuntimeScheduler

            self._registry = RuntimeRegistry(self.store)
            self._owner = LocalOwnerAdapter(self.store)
            self._messages = MessageService(
                self.store,
                self._registry,
                owners={self._owner.owner_ref: self._owner},
            )
            self._manager = RuntimeManager(self.store, self._registry, self._messages)
            self._scheduler = RuntimeScheduler(self._manager, self._messages)
        return (
            self._registry,
            self._owner,
            self._messages,
            self._manager,
            self._scheduler,
        )

    def migration_apply(self, request: MigrationApplyRequest) -> Mapping[str, object]:
        from .runtime_migration import apply_runtime_migration

        return apply_runtime_migration(self.auth.project_root, request.expected_digest)

    def entity_register(self, request: EntityRegistrationRequest) -> Mapping[str, object]:
        preview_request = EntityRegistrationRequest(
            request.entity_id, request.parent, request.owner_ref, request.retry_key
        )
        preview = self.reads.entity_registration_preview(preview_request)
        if preview["expected_digest"] != request.expected_digest:
            raise FacadeError("revision-conflict", 409, "Registration preview is stale")
        if preview["owner_status"] != "available":
            return preview
        registry, owner, _, _, _ = self._core()
        registration = registry.register_entity(
            entity_id=request.entity_id,
            parent_runtime_id=request.parent.runtime_id,
            owner=owner,
            retry_key=request.retry_key,
        )
        return {
            "schema": "counterfoil-entity-registration-receipt-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            **registration.as_dict(),
        }

    def entity_reparent(self, request: ReparentRequest) -> Mapping[str, object]:
        registry, _, _, _, _ = self._core()
        revision = registry.reparent(
            request.runtime.runtime_id,
            request.parent.runtime_id,
            request.expected_revision,
        )
        return self._structure_receipt(request.runtime, revision, "reparented")

    def entity_tombstone(self, request: StructuralChangeRequest) -> Mapping[str, object]:
        registry, _, _, _, _ = self._core()
        revision = registry.tombstone(
            request.runtime.runtime_id,
            expected_structural_revision=request.expected_revision,
        )
        return self._structure_receipt(request.runtime, revision, "tombstoned")

    def entity_restore(self, request: StructuralChangeRequest) -> Mapping[str, object]:
        registry, _, _, _, _ = self._core()
        revision = registry.restore(
            request.runtime.runtime_id,
            expected_structural_revision=request.expected_revision,
        )
        return self._structure_receipt(request.runtime, revision, "restored")

    def _structure_receipt(
        self, runtime: RuntimeAddress, revision: int, state: str
    ) -> Mapping[str, object]:
        return {
            "schema": "counterfoil-runtime-structure-receipt-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "runtime": runtime.as_dict(),
            "structural_revision": revision,
            "state": state,
        }

    def runtime_activate(self, request: IdentifierRequest) -> Mapping[str, object]:
        _, _, _, manager, _ = self._core()
        address = RuntimeAddress(self.auth.project_id, self.auth.replica_id, request.value)
        manager.activate(address)
        return {
            "schema": "counterfoil-runtime-status-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "runtime": address.as_dict(),
            "active": True,
        }

    def runtime_release(self, request: IdentifierRequest) -> Mapping[str, object]:
        _, _, _, manager, _ = self._core()
        address = RuntimeAddress(self.auth.project_id, self.auth.replica_id, request.value)
        manager.release(address)
        return {
            "schema": "counterfoil-runtime-status-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "runtime": address.as_dict(),
            "active": False,
        }

    def runtime_drain(self, request: DrainRequest) -> Mapping[str, object]:
        _, _, _, _, scheduler = self._core()
        receipt = scheduler.drain(request.limit)
        return {
            "schema": "counterfoil-runtime-drain-receipt-v1",
            "project_id": receipt.project_id,
            "replica_id": receipt.replica_id,
            "limit": receipt.limit,
            "processed": receipt.processed,
            "provider_required": list(receipt.provider_required),
            "recovered": receipt.recovered,
        }

    def _task8(self, name: str, request: object) -> Mapping[str, object]:
        if self.invocation_port is None:
            from .runtime_mutations import ProductionRuntimeMutations

            registry, _, messages, _, _ = self._core()
            self.invocation_port = ProductionRuntimeMutations(
                self.auth, self.store, self.reads, registry, messages
            )
        method = getattr(self.invocation_port, name)
        return method(request)

    def message_enqueue(self, request: MessageSubmission) -> Mapping[str, object]:
        return self._task8("message_enqueue", request)

    def message_import(self, request: MessageImportRequest) -> Mapping[str, object]:
        return self._task8("message_import", request)

    def projection_build(self, request: ProjectionBuildRequest) -> Mapping[str, object]:
        return self._task8("projection_build", request)

    def invocation_prepare(self, request: InvocationPrepareRequest) -> Mapping[str, object]:
        return self._task8("invocation_prepare", request)

    def invocation_focus(self, request: InvocationFocusRequest) -> Mapping[str, object]:
        return self._task8("invocation_focus", request)

    def terminal_prepare(self, request: TerminalPrepareRequest) -> Mapping[str, object]:
        return self._task8("terminal_prepare", request)

    def terminal_open(self, request: TerminalOpenRequest) -> Mapping[str, object]:
        return self._task8("terminal_open", request)


def open_project_runtime_facade(
    project: Path,
    *,
    mutation: bool,
    session_id: str = "cli",
    session_root: Path | None = None,
    invocation_port: RuntimeMutationServices | None = None,
) -> RuntimeFacade:
    """Compose one canonical project/replica facade without writing on read opens."""
    from .primitives import PrimitiveStore
    from .project import load_project, safe_path
    from .replica import load_replica

    selected = Path(project).expanduser().resolve(strict=True)
    manifest = load_project(selected)
    contract = manifest.get("runtime_contract")
    if not isinstance(contract, dict):
        raise FacadeError(
            "runtime-unavailable", 409, "Project has no migrated runtime contract"
        )
    replica = load_replica(selected, expected_project_id=manifest["project_id"])
    if contract["replica_id"] != replica.replica_id:
        raise FacadeError(
            "identity-mismatch", 400, "Runtime contract belongs to another replica"
        )
    legacy = PrimitiveStore(
        safe_path(selected, contract["legacy_database"]), manifest["project_id"]
    )
    if not legacy.has_durable_v2_cutover():
        raise FacadeError("runtime-unavailable", 409, "Runtime cutover evidence is unavailable")
    store = RuntimeStore(
        safe_path(selected, contract["database"]),
        manifest["project_id"],
        replica.replica_id,
    )
    auth = RuntimeAuthContext(
        selected,
        manifest["project_id"],
        replica.replica_id,
        session_id,
        "local-cli" if session_root is None else "local-inspector",
    )
    reads = ExistingRuntimeReads(auth, store)
    if not mutation:
        return RuntimeFacade.for_read(auth, reads)
    mutations = ExplicitRuntimeMutations(auth, store, reads, invocation_port=invocation_port)
    return RuntimeFacade.for_mutation(auth, reads, mutations)


def open_runtime_facade(
    session_store: Any,
    session_id: str,
    *,
    mutation: bool,
    invocation_port: RuntimeMutationServices | None = None,
) -> RuntimeFacade:
    """Compose from a saved inspector session without launch refresh or assignment writes."""
    session = session_store.read(session_id)
    project = Path(session["project"]).expanduser().resolve(strict=True)
    from .project import load_project

    manifest = load_project(project)
    if session.get("project_id") != manifest["project_id"]:
        raise FacadeError("identity-mismatch", 400, "Inspector session identity changed")
    return open_project_runtime_facade(
        project,
        mutation=mutation,
        session_id=session_id,
        session_root=session_store.root,
        invocation_port=invocation_port,
    )


__all__ = [
    "DrainRequest",
    "EntityRegistrationRequest",
    "EntitySelector",
    "ExistingRuntimeReads",
    "ExplicitRuntimeMutations",
    "FacadeError",
    "FacadeResponse",
    "IdentifierRequest",
    "InvocationFocusRequest",
    "InvocationPrepareRequest",
    "JsonRequest",
    "MAX_BODY_BYTES",
    "MAX_CURSOR_BYTES",
    "MAX_PAGE_SIZE",
    "MessageImportRequest",
    "MessageSubmission",
    "MigrationApplyRequest",
    "OpaqueCursor",
    "PageRequest",
    "ProjectionBuildRequest",
    "ProjectionLookupRequest",
    "ReparentRequest",
    "RuntimeAuthContext",
    "RuntimeFacade",
    "RuntimeMutationServices",
    "RuntimeReadServices",
    "StrictJson",
    "StructuralChangeRequest",
    "TerminalPrepareRequest",
    "TerminalOpenRequest",
    "UseGateRequest",
    "map_facade_error",
    "open_project_runtime_facade",
    "open_runtime_facade",
]
