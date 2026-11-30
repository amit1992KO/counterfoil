"""Durable replica-local mailboxes and explicit reviewed message imports."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from .owner_adapters import LocalOwnerAdapter, OwnerAdapter, supports_atomic_parent_fence
from .primitives import IDENTIFIER
from .runtime_contracts import (
    CrossReplicaEnvelope,
    MessageEnvelope,
    MessageKind,
    MessageState,
    RecordScope,
    RuntimeAddress,
)
from .runtime_registry import RuntimeEntity, RuntimeRegistry
from .runtime_store import RuntimeStore
from .store import now

_TERMINAL_STATES = frozenset({MessageState.RESOLVED, MessageState.REFUSED, MessageState.FAILED})
_MAX_JSON_BYTES = 256_000
_MESSAGE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runtime_mailbox("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL UNIQUE, "
    "retry_key TEXT NOT NULL UNIQUE, target_runtime_id TEXT NOT NULL, "
    "envelope_json TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL, "
    "attempt_count INTEGER NOT NULL DEFAULT 0, lease_owner TEXT, lease_expires_at REAL, "
    "result_json TEXT, refusal_reason TEXT, import_handoff_ref TEXT, "
    "awaiting_external INTEGER NOT NULL DEFAULT 0, external_owner_ref TEXT, "
    "expected_owner_version TEXT, resulting_owner_version TEXT, "
    "created_at TEXT NOT NULL, delivered_at TEXT, acknowledged_at TEXT, "
    "resolved_at TEXT, failed_at TEXT, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS runtime_mailbox_by_target_state "
    "ON runtime_mailbox(target_runtime_id, state, sequence)",
    "CREATE INDEX IF NOT EXISTS runtime_mailbox_by_state_lease "
    "ON runtime_mailbox(state, lease_expires_at, sequence)",
)

_REFUSAL_REASONS = frozenset(
    {
        "stale-parent",
        "revision-conflict",
        "needs-owner",
        "unsupported",
        "policy-refused",
    }
)
_MAILBOX_COLUMNS = (
    "sequence",
    "message_id",
    "retry_key",
    "target_runtime_id",
    "envelope_json",
    "digest",
    "state",
    "attempt_count",
    "lease_owner",
    "lease_expires_at",
    "result_json",
    "refusal_reason",
    "import_handoff_ref",
    "awaiting_external",
    "external_owner_ref",
    "expected_owner_version",
    "resulting_owner_version",
    "created_at",
    "delivered_at",
    "acknowledged_at",
    "resolved_at",
    "failed_at",
    "updated_at",
)


def _effect_checkpoint(boundary: str) -> None:
    """Crash-injection seam; production execution intentionally does nothing."""


@dataclass(frozen=True)
class MessageReceipt:
    """One immutable observation of a durable mailbox row."""

    sequence: int
    envelope: MessageEnvelope
    digest: str
    state: MessageState
    attempt_count: int
    lease_owner: str | None
    lease_expires_at: float | None
    result: Mapping[str, Any] | None
    refusal_reason: str | None
    import_handoff_ref: str | None
    awaiting_external: bool
    external_owner_ref: str | None
    expected_owner_version: str | None
    resulting_owner_version: str | None
    created_at: str
    delivered_at: str | None
    acknowledged_at: str | None
    resolved_at: str | None
    failed_at: str | None
    updated_at: str


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def _canonical_json(value: object, label: str) -> str:
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (RecursionError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc
    if len(encoded.encode("utf-8")) > _MAX_JSON_BYTES:
        raise ValueError(f"{label} exceeds the {_MAX_JSON_BYTES}-byte limit")
    return encoded


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical_json(value, "digest input").encode("utf-8")).hexdigest()


def _decode_object(value: str, label: str) -> dict[str, Any]:
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Stored {label} is invalid") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"Stored {label} is invalid")
    return decoded


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("Import expiry must be a timestamp")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError("Import expiry must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("Import expiry must include a timezone")
    return parsed.astimezone(UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MessageService:
    """Own durable mailbox transitions for exactly one project replica."""

    def __init__(
        self,
        store: RuntimeStore,
        registry: RuntimeRegistry,
        *,
        lease_seconds: float = 30.0,
        max_attempts: int = 5,
        owners: Mapping[str, OwnerAdapter] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not isinstance(store, RuntimeStore) or not isinstance(registry, RuntimeRegistry):
            raise ValueError("MessageService requires RuntimeStore and RuntimeRegistry")
        if registry.store is not store:
            raise ValueError("MessageService registry belongs to another store")
        if (
            type(lease_seconds) not in {int, float}
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise ValueError("lease_seconds must be positive")
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.store = store
        self.registry = registry
        self.lease_seconds = float(lease_seconds)
        self.max_attempts = max_attempts
        self._clock = clock
        supplied_owners = {} if owners is None else dict(owners)
        for owner_ref, owner in supplied_owners.items():
            if owner_ref != owner.owner_ref or not isinstance(owner, OwnerAdapter):
                raise ValueError("owners must map exact owner refs to OwnerAdapter values")
            if isinstance(owner, LocalOwnerAdapter) and owner.store is not self.store:
                raise ValueError("Local owner must share the same RuntimeStore")
        self.owners = MappingProxyType(supplied_owners)
        with self.store.transaction(write=True) as database:
            for statement in _MESSAGE_SCHEMA:
                database.execute(statement)
            columns = tuple(
                row["name"] for row in database.execute("PRAGMA table_info(runtime_mailbox)")
            )
            indexes = {
                row["name"] for row in database.execute("PRAGMA index_list(runtime_mailbox)")
            }
            if columns != _MAILBOX_COLUMNS or not {
                "runtime_mailbox_by_target_state",
                "runtime_mailbox_by_state_lease",
            }.issubset(indexes):
                raise ValueError("Runtime mailbox schema is incomplete or incompatible")

    def _is_current_project_owner(self, owner_ref: object) -> bool:
        if not isinstance(owner_ref, str):
            return False
        owner = self.owners.get(owner_ref)
        return owner is not None and supports_atomic_parent_fence(owner, self.store)

    def enqueue(self, envelope: MessageEnvelope) -> MessageReceipt:
        """Durably enqueue only ordinary same-project, same-replica traffic."""
        self._validate_envelope(envelope)
        local = (self.store.project_id, self.store.replica_id)
        if (envelope.source.project_id, envelope.source.replica_id) != local or (
            envelope.target.project_id,
            envelope.target.replica_id,
        ) != local:
            raise ValueError(
                "Cross-project or cross-replica delivery requires explicit reviewed import"
            )
        self._registered_endpoint(envelope.source, envelope.source_entity_id, "source")
        self._registered_endpoint(envelope.target, envelope.target_entity_id, "target")
        return self._enqueue(envelope, import_handoff_ref=None)

    def import_envelope(
        self,
        envelope: MessageEnvelope,
        routing: CrossReplicaEnvelope,
    ) -> MessageReceipt:
        """Import traffic only after resolving exact reviewed evidence in this store."""
        self._validate_envelope(envelope)
        if not isinstance(routing, CrossReplicaEnvelope):
            raise ValueError("A strict CrossReplicaEnvelope is required")
        if routing.source != envelope.source or routing.target != envelope.target:
            raise ValueError("Import source or target address mismatch")
        local = (self.store.project_id, self.store.replica_id)
        if (routing.target.project_id, routing.target.replica_id) != local:
            raise ValueError("Import target is not this project replica")
        if (routing.source.project_id, routing.source.replica_id) == local:
            raise ValueError("Same-replica traffic must use ordinary enqueue")
        if routing.digest != _digest(envelope.as_dict()):
            raise ValueError("Imported message digest mismatch")
        observed = self._clock()
        if not isinstance(observed, datetime) or observed.tzinfo is None:
            raise ValueError("Trusted import clock must return a timezone-aware datetime")
        if _timestamp(routing.expiry) <= observed.astimezone(UTC):
            raise ValueError("Reviewed import envelope is expired")
        target = self._registered_endpoint(envelope.target, envelope.target_entity_id, "target")
        self._verify_reviewed_import(routing, target)
        return self._enqueue(envelope, import_handoff_ref=routing.reviewed_handoff_ref)

    def _validate_envelope(self, envelope: MessageEnvelope) -> None:
        if not isinstance(envelope, MessageEnvelope):
            raise ValueError("A strict MessageEnvelope is required")
        if envelope.state is not MessageState.PENDING:
            raise ValueError("Only pending message envelopes can be enqueued")
        if envelope.source_entity_id is None or envelope.target_entity_id is None:
            raise ValueError("Messages require complete source and target entity identities")

    def _registered_endpoint(
        self,
        address: RuntimeAddress,
        entity_id: str | None,
        label: str,
    ) -> RuntimeEntity:
        if (address.project_id, address.replica_id) != (
            self.store.project_id,
            self.store.replica_id,
        ):
            raise ValueError(f"{label.capitalize()} address is outside this replica")
        entity = self.registry.require_registered(address.runtime_id)
        if entity.address != address:
            raise ValueError(f"{label.capitalize()} runtime address mismatch")
        if entity_id is not None and entity.entity_id != entity_id:
            raise ValueError(f"{label.capitalize()} entity identity mismatch")
        return entity

    def _enqueue(
        self,
        envelope: MessageEnvelope,
        *,
        import_handoff_ref: str | None,
    ) -> MessageReceipt:
        encoded = _canonical_json(envelope.as_dict(), "message envelope")
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self.store.transaction(write=True) as database:
            prior = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=? OR retry_key=?",
                (envelope.message_id, envelope.retry_key),
            ).fetchone()
            if prior is not None:
                same_message = prior["message_id"] == envelope.message_id
                same_retry = prior["retry_key"] == envelope.retry_key
                same_content = prior["digest"] == digest
                same_import = prior["import_handoff_ref"] == import_handoff_ref
                if same_message and same_retry and same_content and same_import:
                    return self._receipt(prior)
                if same_retry:
                    raise ValueError("Message retry key was already used for different content")
                raise ValueError("message ID was already used for different content")
            timestamp = now()
            cursor = database.execute(
                "INSERT INTO runtime_mailbox("
                "message_id, retry_key, target_runtime_id, envelope_json, digest, state, "
                "attempt_count, import_handoff_ref, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    envelope.message_id,
                    envelope.retry_key,
                    envelope.target.runtime_id,
                    encoded,
                    digest,
                    MessageState.PENDING.value,
                    import_handoff_ref,
                    timestamp,
                    timestamp,
                ),
            )
            if cursor.lastrowid is None:
                raise ValueError("Message sequence was not assigned")
            self.store.append_message_in_transaction(
                database,
                runtime_id=envelope.target.runtime_id,
                message_id=envelope.message_id,
                body={
                    "digest": digest,
                    "envelope": envelope.as_dict(),
                    "state": MessageState.PENDING.value,
                },
            )
            row = database.execute(
                "SELECT * FROM runtime_mailbox WHERE sequence=?", (cursor.lastrowid,)
            ).fetchone()
        assert row is not None
        return self._receipt(row)

    def get(self, message_id: str) -> MessageReceipt:
        message_id = _identifier(message_id, "message_id")
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=?", (message_id,)
            ).fetchone()
        if row is None:
            raise ValueError("Unknown message")
        return self._receipt(row)

    def claim_next(
        self,
        lease_owner: str,
        *,
        now_at: float | None = None,
    ) -> MessageReceipt | None:
        """Claim the first due message per target without overtaking its mailbox."""
        lease_owner = _identifier(lease_owner, "lease_owner")
        observed = time.time() if now_at is None else now_at
        if type(observed) not in {int, float} or not math.isfinite(observed) or observed < 0:
            raise ValueError("now_at must be a nonnegative timestamp")
        observed = float(observed)
        with self.store.transaction(write=True) as database:
            self._expire_exhausted(database, observed)
            row = database.execute(
                "SELECT m.* FROM runtime_mailbox AS m "
                "JOIN runtime_entities AS e ON e.runtime_id=m.target_runtime_id "
                "LEFT JOIN runtime_structure AS s ON s.child_runtime_id=m.target_runtime_id "
                "WHERE e.state IN ('active', 'dormant') "
                "AND COALESCE(s.tombstoned, 0)=0 "
                "AND m.awaiting_external=0 "
                "AND (m.state=? OR (m.state=? AND m.lease_expires_at<=?)) "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM runtime_mailbox AS earlier "
                "  WHERE earlier.target_runtime_id=m.target_runtime_id "
                "  AND earlier.sequence<m.sequence "
                "  AND earlier.state IN (?, ?)"
                ") ORDER BY m.sequence LIMIT 1",
                (
                    MessageState.PENDING.value,
                    MessageState.PROCESSING.value,
                    observed,
                    MessageState.PENDING.value,
                    MessageState.PROCESSING.value,
                ),
            ).fetchone()
            if row is None:
                return None
            timestamp = now()
            changed = database.execute(
                "UPDATE runtime_mailbox SET state=?, attempt_count=attempt_count+1, "
                "lease_owner=?, lease_expires_at=?, "
                "delivered_at=COALESCE(delivered_at, ?), updated_at=? "
                "WHERE sequence=? AND state=? OR "
                "(sequence=? AND state=? AND lease_expires_at<=?)",
                (
                    MessageState.PROCESSING.value,
                    lease_owner,
                    observed + self.lease_seconds,
                    timestamp,
                    timestamp,
                    row["sequence"],
                    MessageState.PENDING.value,
                    row["sequence"],
                    MessageState.PROCESSING.value,
                    observed,
                ),
            )
            if changed.rowcount != 1:
                raise ValueError("Message claim conflict")
            claimed = database.execute(
                "SELECT * FROM runtime_mailbox WHERE sequence=?", (row["sequence"],)
            ).fetchone()
        assert claimed is not None
        return self._receipt(claimed)

    def _expire_exhausted(self, database: sqlite3.Connection, observed: float) -> None:
        timestamp = now()
        database.execute(
            "UPDATE runtime_mailbox SET state=?, result_json=?, failed_at=?, updated_at=?, "
            "lease_owner=NULL, lease_expires_at=NULL "
            "WHERE state=? AND lease_expires_at<=? AND attempt_count>=?",
            (
                MessageState.FAILED.value,
                _canonical_json({"reason": "attempts-exhausted"}, "message result"),
                timestamp,
                timestamp,
                MessageState.PROCESSING.value,
                observed,
                self.max_attempts,
            ),
        )

    def apply_local(
        self,
        message_id: str,
        lease_owner: str,
        *,
        now_at: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> MessageReceipt:
        """Apply a local-owner effect and its receipt in one immediate transaction."""
        message_id = _identifier(message_id, "message_id")
        lease_owner = _identifier(lease_owner, "lease_owner")
        external: tuple[MessageEnvelope, RuntimeEntity, OwnerAdapter, str] | None = None
        with self.store.transaction(write=True) as database:
            observed = (
                clock() if clock is not None else (time.time() if now_at is None else now_at)
            )
            if (
                type(observed) not in {int, float}
                or not math.isfinite(observed)
                or observed < 0
            ):
                raise ValueError("now_at must be a nonnegative finite timestamp")
            row = self._claimed_row(database, message_id, lease_owner, float(observed))
            envelope = MessageEnvelope.from_dict(
                _decode_object(row["envelope_json"], "envelope")
            )
            if row["digest"] != _digest(envelope.as_dict()):
                raise ValueError("Stored message digest mismatch")
            target_state = database.execute(
                "SELECT state FROM runtime_entities WHERE runtime_id=?",
                (envelope.target.runtime_id,),
            ).fetchone()
            if target_state is not None and target_state["state"] == "unavailable":
                return self._return_pending_in_transaction(
                    database, row, reason="target-unavailable"
                )
            source = self.registry.require_registered_in_transaction(
                database, envelope.source.runtime_id
            )
            target = self.registry.require_registered_in_transaction(
                database, envelope.target.runtime_id
            )
            if source.address != envelope.source or target.address != envelope.target:
                raise ValueError("Message runtime address changed")
            if (
                envelope.source_entity_id is not None
                and envelope.source_entity_id != source.entity_id
            ) or (
                envelope.target_entity_id is not None
                and envelope.target_entity_id != target.entity_id
            ):
                raise ValueError("Message entity identity changed")
            payload = envelope.as_dict()["payload"]
            assert isinstance(payload, dict)
            try:
                record = self._effect_record(payload)
            except ValueError:
                return self._refuse_in_transaction(database, row, "policy-refused")
            if record.get("runtime_id") != target.address.runtime_id:
                return self._refuse_in_transaction(database, row, "policy-refused")
            expected_structure = payload.get("expected_structural_revision")
            if type(expected_structure) is not int or expected_structure < 0:
                return self._refuse_in_transaction(database, row, "policy-refused")
            owner_ref = record.get("owner_ref")
            if not isinstance(owner_ref, str) or owner_ref != target.owner_ref:
                return self._refuse_in_transaction(database, row, "policy-refused")
            owner = self.owners.get(owner_ref)
            atomic_owner = owner is not None and supports_atomic_parent_fence(owner, self.store)
            if envelope.kind is MessageKind.COMMAND and not atomic_owner:
                reason = "needs-owner" if owner is not None else "unsupported"
                return self._refuse_in_transaction(database, row, reason)
            if envelope.kind not in {MessageKind.COMMAND, MessageKind.EDIT_REQUEST}:
                return self._refuse_in_transaction(database, row, "unsupported")
            current_structure = self.registry.structural_revision_in_transaction(database)
            if envelope.kind is MessageKind.COMMAND and (
                target.parent_runtime_id != source.address.runtime_id
                or expected_structure != current_structure
            ):
                return self._refuse_in_transaction(database, row, "stale-parent")
            if not atomic_owner:
                if owner is None:
                    return self._refuse_in_transaction(database, row, "unsupported")
                expected_owner = payload.get("expected_owner_version")
                resulting_owner = payload.get("resulting_owner_version")
                if (
                    not isinstance(expected_owner, str)
                    or not expected_owner
                    or expected_owner != target.owner_version
                    or not isinstance(resulting_owner, str)
                    or not resulting_owner
                ):
                    return self._refuse_in_transaction(database, row, "revision-conflict")
                if clock is not None:
                    self._claimed_row(database, message_id, lease_owner, clock())
                self._mark_external_pending(
                    database,
                    row,
                    owner_ref=owner_ref,
                    expected_version=expected_owner,
                    resulting_version=resulting_owner,
                )
                external = (
                    envelope,
                    target,
                    owner,
                    expected_owner,
                )
            else:
                scope_value = record.get("scope")
                try:
                    scope = RecordScope(scope_value)
                except (TypeError, ValueError):
                    return self._refuse_in_transaction(database, row, "policy-refused")
                if scope not in {
                    RecordScope.PROJECT_COMMON,
                    RecordScope.ENTITY_SPECIFIC,
                }:
                    return self._refuse_in_transaction(database, row, "policy-refused")
                if any(
                    key in record and record[key] is not None
                    for key in ("agent_id", "invocation_id")
                ):
                    return self._refuse_in_transaction(database, row, "policy-refused")
                record_id = record.get("id")
                expected_revision = record.get("expected_revision")
                if not isinstance(record_id, str) or type(expected_revision) is not int:
                    return self._refuse_in_transaction(database, row, "policy-refused")
                head = database.execute(
                    "SELECT revision, runtime_id FROM runtime_heads WHERE id=?",
                    (record_id,),
                ).fetchone()
                current_revision = 0 if head is None else head["revision"]
                if current_revision != expected_revision or (
                    head is not None and head["runtime_id"] != target.address.runtime_id
                ):
                    return self._refuse_in_transaction(database, row, "revision-conflict")
                if clock is not None:
                    self._claimed_row(database, message_id, lease_owner, clock())
                try:
                    saved = self.store.put_record_in_transaction(database, record)
                except ValueError as exc:
                    reason = (
                        "revision-conflict"
                        if "revision" in str(exc).lower()
                        else "policy-refused"
                    )
                    return self._refuse_in_transaction(database, row, reason)
                _effect_checkpoint("after-record")
                if clock is not None:
                    self._claimed_row(database, message_id, lease_owner, clock())
                return self._terminal_in_transaction(
                    database,
                    row,
                    MessageState.RESOLVED,
                    {
                        "status": "applied",
                        "record_id": saved["id"],
                        "revision": saved["revision"],
                    },
                    refusal_reason=None,
                )
        assert external is not None
        envelope, target, owner, expected_owner = external
        record = envelope.as_dict()["payload"]["record"]
        assert isinstance(record, dict)
        try:
            owner.request_edit(
                entity_id=target.entity_id,
                expected_version=expected_owner,
                change=record,
                retry_key=envelope.retry_key,
            )
        except Exception:
            return self.get(message_id)
        return self.get(message_id)

    @staticmethod
    def _effect_record(payload: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "operation",
            "basis",
            "expected_structural_revision",
            "record",
            "expected_owner_version",
            "resulting_owner_version",
        }
        operation = payload.get("operation")
        basis = payload.get("basis")
        record = payload.get("record")
        if (
            not set(payload).issubset(allowed)
            or operation != "put-record"
            or not isinstance(basis, str)
            or not basis.strip()
            or not isinstance(record, dict)
        ):
            raise ValueError("Unsupported or invalid message effect contract")
        return record

    def _claimed_row(
        self,
        database: sqlite3.Connection,
        message_id: str,
        lease_owner: str,
        observed: float,
    ) -> sqlite3.Row:
        if type(observed) not in {int, float} or not math.isfinite(observed) or observed < 0:
            raise ValueError(
                "Trusted completion clock must return a nonnegative finite timestamp"
            )
        row = database.execute(
            "SELECT * FROM runtime_mailbox WHERE message_id=?", (message_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown message")
        if MessageState(row["state"]) in _TERMINAL_STATES:
            raise ValueError("Message terminal receipt is immutable")
        if row["state"] != MessageState.PROCESSING.value or row["lease_owner"] != lease_owner:
            raise ValueError("Message is not claimed by this lease owner")
        if row["lease_expires_at"] is None or row["lease_expires_at"] <= observed:
            raise ValueError("Message claim lease expired")
        return row

    def _return_pending_in_transaction(
        self,
        database: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        reason: str,
    ) -> MessageReceipt:
        timestamp = now()
        database.execute(
            "UPDATE runtime_mailbox SET state=?, result_json=?, lease_owner=NULL, "
            "lease_expires_at=NULL, updated_at=? WHERE message_id=?",
            (
                MessageState.PENDING.value,
                _canonical_json({"status": "pending", "reason": reason}, "message result"),
                timestamp,
                row["message_id"],
            ),
        )
        pending = database.execute(
            "SELECT * FROM runtime_mailbox WHERE message_id=?", (row["message_id"],)
        ).fetchone()
        assert pending is not None
        return self._receipt(pending)

    def _refuse_in_transaction(
        self,
        database: sqlite3.Connection,
        row: sqlite3.Row,
        reason: str,
    ) -> MessageReceipt:
        if reason not in _REFUSAL_REASONS:
            raise ValueError("Unknown refusal reason")
        return self._terminal_in_transaction(
            database,
            row,
            MessageState.REFUSED,
            {"status": "refused", "reason": reason},
            refusal_reason=reason,
        )

    def _terminal_in_transaction(
        self,
        database: sqlite3.Connection,
        row: sqlite3.Row,
        state: MessageState,
        result: Mapping[str, object],
        *,
        refusal_reason: str | None,
    ) -> MessageReceipt:
        if state not in _TERMINAL_STATES:
            raise ValueError("Message finish state must be terminal")
        timestamp = now()
        database.execute(
            "UPDATE runtime_mailbox SET state=?, result_json=?, refusal_reason=?, "
            "acknowledged_at=?, resolved_at=?, failed_at=?, updated_at=?, "
            "lease_owner=NULL, lease_expires_at=NULL, awaiting_external=0 "
            "WHERE message_id=?",
            (
                state.value,
                _canonical_json(result, "message result"),
                refusal_reason,
                timestamp,
                timestamp if state in {MessageState.RESOLVED, MessageState.REFUSED} else None,
                timestamp if state is MessageState.FAILED else None,
                timestamp,
                row["message_id"],
            ),
        )
        terminal = database.execute(
            "SELECT * FROM runtime_mailbox WHERE message_id=?", (row["message_id"],)
        ).fetchone()
        assert terminal is not None
        return self._receipt(terminal)

    def _mark_external_pending(
        self,
        database: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        owner_ref: str,
        expected_version: str,
        resulting_version: str,
    ) -> None:
        timestamp = now()
        database.execute(
            "UPDATE runtime_mailbox SET state=?, result_json=?, awaiting_external=1, "
            "external_owner_ref=?, expected_owner_version=?, resulting_owner_version=?, "
            "lease_owner=NULL, lease_expires_at=NULL, updated_at=? WHERE message_id=?",
            (
                MessageState.PENDING.value,
                _canonical_json(
                    {
                        "status": "pending",
                        "expected_owner_version": expected_version,
                        "resulting_owner_version": resulting_version,
                    },
                    "message result",
                ),
                owner_ref,
                expected_version,
                resulting_version,
                timestamp,
                row["message_id"],
            ),
        )

    def reconcile_external(
        self,
        message_id: str,
    ) -> MessageReceipt:
        """Resolve an uncertain external request only from the owner's exact version."""
        message_id = _identifier(message_id, "message_id")
        receipt = self.get(message_id)
        if receipt.state in _TERMINAL_STATES:
            return receipt
        if not receipt.awaiting_external or receipt.external_owner_ref is None:
            raise ValueError("Message is not awaiting an external owner")
        owner = self.owners.get(receipt.external_owner_ref)
        if owner is None or owner.owner_ref != receipt.external_owner_ref:
            raise ValueError("Configured external owner is unavailable")
        target = self.registry.require_registered(receipt.envelope.target.runtime_id)
        try:
            observed = owner.lookup_entity(target.entity_id)
        except Exception:
            return receipt
        if observed is None or observed.version == receipt.expected_owner_version:
            return receipt
        if observed.owner_ref != owner.owner_ref or observed.entity_id != target.entity_id:
            return self._finish_external_refusal(message_id, "revision-conflict")
        if observed.version != receipt.resulting_owner_version:
            return self._finish_external_refusal(message_id, "revision-conflict")
        return self._complete_external(message_id, observed.version)

    def _complete_external(self, message_id: str, version: str) -> MessageReceipt:
        with self.store.transaction(write=True) as database:
            row = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=?", (message_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Unknown message")
            if MessageState(row["state"]) in _TERMINAL_STATES:
                return self._receipt(row)
            if not row["awaiting_external"] or row["resulting_owner_version"] != version:
                raise ValueError("External reconciliation version mismatch")
            return self._terminal_in_transaction(
                database,
                row,
                MessageState.RESOLVED,
                {"status": "applied", "owner_version": version},
                refusal_reason=None,
            )

    def _finish_external_refusal(self, message_id: str, reason: str) -> MessageReceipt:
        with self.store.transaction(write=True) as database:
            row = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=?", (message_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Unknown message")
            if MessageState(row["state"]) in _TERMINAL_STATES:
                return self._receipt(row)
            if not row["awaiting_external"]:
                raise ValueError("Message is not awaiting external reconciliation")
            return self._refuse_in_transaction(database, row, reason)

    def complete_handler(
        self,
        receipt: MessageReceipt,
        lease_owner: str,
        handler_result: Mapping[str, object],
        *,
        requires_provider: bool,
        clock: Callable[[], float],
    ) -> MessageReceipt:
        """Publish the exact handler outcome and terminal receipt atomically."""
        message_id = receipt.envelope.message_id
        _canonical_json(handler_result, "handler result")
        with self.store.transaction(write=True) as database:
            row = self._claimed_row(database, message_id, lease_owner, clock())
            if (
                row["digest"] != receipt.digest
                or row["attempt_count"] != receipt.attempt_count
                or self._receipt(row).envelope != receipt.envelope
            ):
                raise ValueError("Handler outcome belongs to another message claim")
            if requires_provider:
                self.store.save_provider_work_in_transaction(
                    database,
                    receipt.envelope.target,
                    message_id,
                    {
                        "digest": receipt.digest,
                        "envelope": receipt.envelope.as_dict(),
                        "handler_result": handler_result,
                        "requires_provider": True,
                    },
                )
                result = {
                    "status": "requires-provider",
                    "requires_provider": True,
                    "work_message_id": message_id,
                    "handler_result": handler_result,
                }
            else:
                result = {
                    "status": "handled",
                    "kind": receipt.envelope.kind.value,
                    "handler_result": handler_result,
                }
            _effect_checkpoint("after-handler-outcome")
            self._claimed_row(database, message_id, lease_owner, clock())
            return self._terminal_in_transaction(
                database,
                row,
                MessageState.RESOLVED,
                result,
                refusal_reason=None,
            )

    def acknowledge(
        self,
        message_id: str,
        lease_owner: str,
        result: Mapping[str, object],
        *,
        now_at: float | None = None,
    ) -> MessageReceipt:
        return self._finish(
            message_id,
            lease_owner,
            MessageState.RESOLVED,
            result,
            refusal_reason=None,
            now_at=now_at,
        )

    def fail(
        self,
        message_id: str,
        lease_owner: str,
        result: Mapping[str, object],
        *,
        now_at: float | None = None,
    ) -> MessageReceipt:
        return self._finish(
            message_id,
            lease_owner,
            MessageState.FAILED,
            result,
            refusal_reason=None,
            now_at=now_at,
        )

    def _finish(
        self,
        message_id: str,
        lease_owner: str,
        state: MessageState,
        result: Mapping[str, object],
        *,
        refusal_reason: str | None,
        now_at: float | None,
    ) -> MessageReceipt:
        message_id = _identifier(message_id, "message_id")
        lease_owner = _identifier(lease_owner, "lease_owner")
        if state not in _TERMINAL_STATES:
            raise ValueError("Message finish state must be terminal")
        encoded_result = _canonical_json(result, "message result")
        with self.store.transaction(write=True) as database:
            row = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=?", (message_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Unknown message")
            if MessageState(row["state"]) in _TERMINAL_STATES:
                raise ValueError("Message terminal receipt is immutable")
            observed = time.time() if now_at is None else now_at
            if (
                type(observed) not in {int, float}
                or not math.isfinite(observed)
                or observed < 0
            ):
                raise ValueError("now_at must be a nonnegative finite timestamp")
            self._claimed_row(database, message_id, lease_owner, float(observed))
            timestamp = now()
            database.execute(
                "UPDATE runtime_mailbox SET state=?, result_json=?, refusal_reason=?, "
                "acknowledged_at=?, resolved_at=?, failed_at=?, updated_at=?, "
                "lease_owner=NULL, lease_expires_at=NULL WHERE message_id=?",
                (
                    state.value,
                    encoded_result,
                    refusal_reason,
                    timestamp,
                    timestamp
                    if state in {MessageState.RESOLVED, MessageState.REFUSED}
                    else None,
                    timestamp if state is MessageState.FAILED else None,
                    timestamp,
                    message_id,
                ),
            )
            terminal = database.execute(
                "SELECT * FROM runtime_mailbox WHERE message_id=?", (message_id,)
            ).fetchone()
        assert terminal is not None
        return self._receipt(terminal)

    def _verify_reviewed_import(
        self,
        routing: CrossReplicaEnvelope,
        target: RuntimeEntity,
    ) -> None:
        if len(routing.exported_record_pins) > 1_000 or len(routing.authority_refs) > 1_000:
            raise ValueError("Reviewed import exceeds the bounded pin or authority budget")
        project_runtime_id = self.registry.project_runtime().address.runtime_id
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT r.body, r.provenance, r.runtime_id, a.owner_ref "
                "FROM runtime_heads AS h "
                "JOIN runtime_records AS r ON r.id=h.id AND r.revision=h.revision "
                "JOIN runtime_record_authority AS a "
                "ON a.id=r.id AND a.revision=r.revision WHERE h.id=?",
                (routing.reviewed_handoff_ref,),
            ).fetchone()
            review_rows = []
            for authority_ref in routing.authority_refs:
                review_rows.append(
                    (
                        authority_ref,
                        database.execute(
                            "SELECT r.body, r.runtime_id, a.owner_ref "
                            "FROM runtime_heads AS h "
                            "JOIN runtime_records AS r "
                            "ON r.id=h.id AND r.revision=h.revision "
                            "JOIN runtime_record_authority AS a "
                            "ON a.id=r.id AND a.revision=r.revision WHERE h.id=?",
                            (authority_ref,),
                        ).fetchone(),
                    )
                )
        if row is None:
            raise ValueError("Reviewed import handoff is not resolved in the target store")
        body = _decode_object(row["body"], "reviewed import handoff")
        expected = {
            "kind",
            "verdict",
            "source",
            "target",
            "message_digest",
            "expiry",
            "authority_refs",
            "exports",
        }
        if set(body) != expected or body["kind"] != "reviewed-cross-replica-handoff":
            raise ValueError("Reviewed import handoff contract is invalid")
        if body["verdict"] not in {"accepted", "accepted-with-gaps"}:
            raise ValueError("Cross-replica import lacks an accepted review")
        if row["runtime_id"] != project_runtime_id:
            raise ValueError("Reviewed import handoff is not project-governed")
        if not self._is_current_project_owner(row["owner_ref"]):
            raise ValueError("Reviewed import handoff authority is not project-owned")
        if target.owner_ref is None:
            raise ValueError("Reviewed import target owner authority is unresolved")
        provenance = json.loads(row["provenance"])
        has_project_authority = False
        has_target_authority = False
        for authority_ref, review_row in review_rows:
            if review_row is None:
                raise ValueError("Reviewed import review authority is unresolved")
            review = _decode_object(review_row["body"], "import review authority")
            is_project_authority = review_row[
                "runtime_id"
            ] == project_runtime_id and self._is_current_project_owner(review_row["owner_ref"])
            is_target_authority = (
                review_row["runtime_id"] == target.address.runtime_id
                and review_row["owner_ref"] == target.owner_ref
            )
            if (
                review.get("kind") != "review"
                or review.get("verdict") not in {"accepted", "accepted-with-gaps"}
                or not isinstance(provenance, list)
                or authority_ref not in provenance
                or not (is_project_authority or is_target_authority)
            ):
                raise ValueError("Reviewed import review authority is invalid")
            has_project_authority = has_project_authority or is_project_authority
            has_target_authority = has_target_authority or is_target_authority
        if not has_project_authority or not has_target_authority:
            raise ValueError("Reviewed import review authority is incomplete")
        exact = (
            body["source"] == routing.source.as_dict()
            and body["target"] == routing.target.as_dict()
            and body["message_digest"] == routing.digest
            and body["expiry"] == routing.expiry
            and body["authority_refs"] == list(routing.authority_refs)
        )
        if not exact:
            raise ValueError("Reviewed import handoff does not match the routing envelope")
        exports = body["exports"]
        if not isinstance(exports, list) or len(exports) != len(routing.exported_record_pins):
            raise ValueError("Reviewed import exported pins are incomplete")
        for entry, pin in zip(exports, routing.exported_record_pins, strict=True):
            if not isinstance(entry, dict) or set(entry) != {"pin", "value"}:
                raise ValueError("Reviewed import export entry is invalid")
            if entry["pin"] != pin.as_dict() or _digest(entry["value"]) != pin.digest:
                raise ValueError("Reviewed import exported pin digest mismatch")

    @staticmethod
    def _receipt(row: sqlite3.Row) -> MessageReceipt:
        state = MessageState(row["state"])
        envelope = MessageEnvelope.from_dict(_decode_object(row["envelope_json"], "envelope"))
        envelope = replace(envelope, state=state)
        result = None
        if row["result_json"] is not None:
            result = _freeze(_decode_object(row["result_json"], "message result"))
        return MessageReceipt(
            sequence=row["sequence"],
            envelope=envelope,
            digest=row["digest"],
            state=state,
            attempt_count=row["attempt_count"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            result=result,
            refusal_reason=row["refusal_reason"],
            import_handoff_ref=row["import_handoff_ref"],
            awaiting_external=bool(row["awaiting_external"]),
            external_owner_ref=row["external_owner_ref"],
            expected_owner_version=row["expected_owner_version"],
            resulting_owner_version=row["resulting_owner_version"],
            created_at=row["created_at"],
            delivered_at=row["delivered_at"],
            acknowledged_at=row["acknowledged_at"],
            resolved_at=row["resolved_at"],
            failed_at=row["failed_at"],
            updated_at=row["updated_at"],
        )


__all__ = ["MessageReceipt", "MessageService"]
