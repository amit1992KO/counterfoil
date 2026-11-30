"""Explicit authoritative-owner boundaries for Evergreen entity registration."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .primitives import IDENTIFIER
from .runtime_store import RuntimeStore
from .store import now


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def _reference(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 4_000:
        raise ValueError(f"Invalid {label}")
    return value


def _change(value: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("Owner edit change must be a JSON object")
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        decoded = json.loads(encoded)
    except (RecursionError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("Owner edit change must contain finite JSON values") from exc
    if not isinstance(decoded, dict):
        raise ValueError("Owner edit change must be a JSON object")
    return decoded


def supports_atomic_parent_fence(owner: OwnerAdapter, store: RuntimeStore) -> bool:
    """Only the same-store local owner can share Counterfoil's structural transaction."""
    return isinstance(owner, LocalOwnerAdapter) and owner.store is store


@dataclass(frozen=True)
class OwnerCreateRequest:
    entity_id: str
    runtime_id: str
    owner_ref: str
    retry_key: str

    def __post_init__(self) -> None:
        _identifier(self.entity_id, "entity_id")
        _identifier(self.runtime_id, "runtime_id")
        _reference(self.owner_ref, "owner_ref")
        _identifier(self.retry_key, "retry_key")


@dataclass(frozen=True)
class OwnerRecord:
    entity_id: str
    owner_ref: str
    version: str

    def __post_init__(self) -> None:
        _identifier(self.entity_id, "entity_id")
        _reference(self.owner_ref, "owner_ref")
        _reference(self.version, "owner version")


@runtime_checkable
class OwnerAdapter(Protocol):
    """Explicit owner API with retry-key-idempotent create commit semantics."""

    owner_ref: str

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest: ...

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None: ...

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        """MUST be idempotent: one authoritative record for each request retry key."""
        ...

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: Mapping[str, object],
        retry_key: str,
    ) -> str: ...


@dataclass(frozen=True)
class ExternalOwnerAdapter:
    """External authority supplied only through explicit operation callables."""

    owner_ref: str
    prepare: Callable[[OwnerCreateRequest], OwnerCreateRequest]
    lookup: Callable[[str], OwnerRecord | None]
    commit: Callable[[OwnerCreateRequest], OwnerRecord]
    edit: Callable[[str, str, Mapping[str, object], str], str]

    def __post_init__(self) -> None:
        _reference(self.owner_ref, "owner_ref")
        for value in (self.prepare, self.lookup, self.commit, self.edit):
            if not callable(value):
                raise ValueError("External owner operations must be callable")

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest:
        return self.prepare(request)

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None:
        return self.lookup(_identifier(entity_id, "entity_id"))

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        return self.commit(request)

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: Mapping[str, object],
        retry_key: str,
    ) -> str:
        result = self.edit(
            _identifier(entity_id, "entity_id"),
            _reference(expected_version, "expected owner version"),
            _change(change),
            _identifier(retry_key, "retry_key"),
        )
        return _reference(result, "owner edit result")


@dataclass(frozen=True)
class ReadOnlyOwnerAdapter:
    """Exact external lookup discovered without any inferred mutation authority."""

    owner_ref: str
    lookup: Callable[[str], OwnerRecord | None]

    def __post_init__(self) -> None:
        _reference(self.owner_ref, "owner_ref")
        if not callable(self.lookup):
            raise ValueError("External owner lookup must be callable")

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest:
        if request.owner_ref != self.owner_ref:
            raise ValueError("Create request names a different owner")
        return request

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None:
        return self.lookup(_identifier(entity_id, "entity_id"))

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        raise ValueError("External owner discovery does not grant mutation authority")

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: Mapping[str, object],
        retry_key: str,
    ) -> str:
        _identifier(entity_id, "entity_id")
        _reference(expected_version, "expected owner version")
        _change(change)
        _identifier(retry_key, "retry_key")
        raise ValueError("External owner discovery does not grant mutation authority")


_LOCAL_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runtime_local_owner_entities("
    "entity_id TEXT PRIMARY KEY, runtime_id TEXT NOT NULL UNIQUE, "
    "owner_ref TEXT NOT NULL, version TEXT NOT NULL, retry_key TEXT NOT NULL UNIQUE, "
    "created_at TEXT NOT NULL)",
)
_LOCAL_IDENTITY_FIELDS = ("entity_id", "runtime_id", "owner_ref", "version", "retry_key")


@dataclass(frozen=True)
class LocalOwnerAdapter:
    """Fallback owner sharing the RuntimeStore transaction and lock owner."""

    store: RuntimeStore
    owner_ref: str = "owner:runtime-local"

    def __post_init__(self) -> None:
        if not isinstance(self.store, RuntimeStore):
            raise ValueError("LocalOwnerAdapter requires a RuntimeStore")
        _reference(self.owner_ref, "owner_ref")
        with self.store.transaction(write=True) as database:
            for statement in _LOCAL_SCHEMA:
                database.execute(statement)

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest:
        if request.owner_ref != self.owner_ref:
            raise ValueError("Create request names a different owner")
        return request

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None:
        entity_id = _identifier(entity_id, "entity_id")
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT entity_id, owner_ref, version "
                "FROM runtime_local_owner_entities WHERE entity_id=?",
                (entity_id,),
            ).fetchone()
        return (
            None
            if row is None
            else OwnerRecord(row["entity_id"], row["owner_ref"], row["version"])
        )

    def commit_create_in_transaction(
        self, database: sqlite3.Connection, request: OwnerCreateRequest
    ) -> OwnerRecord:
        self.store._require_transaction_identity(database)
        if request.owner_ref != self.owner_ref:
            raise ValueError("Create request names a different owner")
        existing = database.execute(
            "SELECT * FROM runtime_local_owner_entities WHERE entity_id=? OR retry_key=?",
            (request.entity_id, request.retry_key),
        ).fetchone()
        version = (
            "version:"
            + hashlib.sha256(
                json.dumps(
                    [
                        request.entity_id,
                        request.runtime_id,
                        request.owner_ref,
                        request.retry_key,
                    ],
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
        )
        intended = (
            request.entity_id,
            request.runtime_id,
            request.owner_ref,
            version,
            request.retry_key,
        )
        if existing is not None:
            if tuple(existing[key] for key in _LOCAL_IDENTITY_FIELDS) != intended:
                raise ValueError("Local owner identity or retry key conflicts")
            return OwnerRecord(request.entity_id, request.owner_ref, version)
        database.execute(
            "INSERT INTO runtime_local_owner_entities VALUES (?, ?, ?, ?, ?, ?)",
            (*intended, now()),
        )
        return OwnerRecord(request.entity_id, request.owner_ref, version)

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        with self.store.transaction(write=True) as database:
            return self.commit_create_in_transaction(database, request)

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: Mapping[str, object],
        retry_key: str,
    ) -> str:
        _identifier(entity_id, "entity_id")
        _reference(expected_version, "expected owner version")
        _change(change)
        _identifier(retry_key, "retry_key")
        return "unsupported"


__all__ = [
    "ExternalOwnerAdapter",
    "LocalOwnerAdapter",
    "OwnerAdapter",
    "OwnerCreateRequest",
    "OwnerRecord",
    "ReadOnlyOwnerAdapter",
    "supports_atomic_parent_fence",
]
