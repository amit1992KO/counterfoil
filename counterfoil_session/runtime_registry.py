"""Replica-local Evergreen runtime identity and structural registry."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass

from .owner_adapters import (
    LocalOwnerAdapter,
    OwnerAdapter,
    OwnerCreateRequest,
    OwnerRecord,
)
from .primitives import IDENTIFIER
from .runtime_contracts import EntityRegistration, RegistrationState, RuntimeAddress
from .runtime_store import RuntimeStore
from .store import now

_MAX_PAGE_SIZE = 1_000
_DEFAULT_TRAVERSAL_BUDGET = 1_024
_DEFAULT_REGISTRATION_LEASE_SECONDS = 30.0

_REGISTRY_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runtime_registry_state("
    "project_id TEXT PRIMARY KEY, structural_revision INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runtime_registrations("
    "retry_key TEXT PRIMARY KEY, entity_id TEXT NOT NULL UNIQUE, "
    "runtime_id TEXT NOT NULL UNIQUE, parent_runtime_id TEXT NOT NULL, "
    "owner_ref TEXT NOT NULL, owner_identity TEXT, owner_version TEXT, "
    "state TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runtime_registration_claims("
    "retry_key TEXT PRIMARY KEY, claimant_id TEXT NOT NULL, "
    "generation INTEGER NOT NULL, lease_expires_at REAL NOT NULL, "
    "updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS runtime_structure_by_parent "
    "ON runtime_structure(parent_runtime_id, child_runtime_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS runtime_one_project_entity "
    "ON runtime_entities(kind) WHERE kind='project'",
)


def _registration_checkpoint(boundary: str) -> None:
    """Crash-injection seam; production execution intentionally does nothing."""


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def runtime_id_for(project_id: str, entity_id: str) -> str:
    """Return a namespace-bound stable ID distinct from the entity identity."""
    project_id = _identifier(project_id, "project_id")
    entity_id = _identifier(entity_id, "entity_id")
    encoded = json.dumps(
        ["counterfoil-evergreen-runtime-v1", project_id, entity_id],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return "runtime:entity:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class RuntimeEntity:
    entity_id: str
    address: RuntimeAddress
    kind: str
    owner_ref: str | None
    owner_version: str | None
    state: str
    parent_runtime_id: str | None
    structural_revision: int
    tombstoned: bool


@dataclass(frozen=True)
class ChildrenPage:
    items: tuple[RuntimeEntity, ...]
    next_cursor: str | None
    complete: bool
    structural_revision: int


@dataclass(frozen=True)
class _RegistrationClaim:
    claimant_id: str
    generation: int


def _encode_cursor(runtime_id: str) -> str:
    return base64.urlsafe_b64encode(runtime_id.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> str:
    if cursor is None:
        return ""
    if not isinstance(cursor, str) or not cursor or len(cursor) > 256:
        raise ValueError("Invalid children cursor")
    try:
        padding = "=" * (-len(cursor) % 4)
        decoded = base64.b64decode(cursor + padding, altchars=b"-_", validate=True).decode(
            "utf-8"
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Invalid children cursor") from exc
    return _identifier(decoded, "children cursor")


class RuntimeRegistry:
    """The project runtime's authoritative, transaction-bound structural registry."""

    def __init__(
        self,
        store: RuntimeStore,
        *,
        traversal_budget: int = _DEFAULT_TRAVERSAL_BUDGET,
        registration_lease_seconds: float = _DEFAULT_REGISTRATION_LEASE_SECONDS,
    ) -> None:
        if not isinstance(store, RuntimeStore):
            raise ValueError("RuntimeRegistry requires a RuntimeStore")
        if type(traversal_budget) is not int or traversal_budget < 1:
            raise ValueError("traversal_budget must be a positive integer")
        if (
            type(registration_lease_seconds) not in {int, float}
            or registration_lease_seconds <= 0
        ):
            raise ValueError("registration_lease_seconds must be positive")
        self.store = store
        self.traversal_budget = traversal_budget
        self.registration_lease_seconds = float(registration_lease_seconds)
        self._claimant_id = f"claim:{uuid.uuid4()}"
        self._attempt_guard = threading.Lock()
        self._active_external_retries: set[str] = set()
        with self.store.transaction(write=True) as database:
            for statement in _REGISTRY_SCHEMA:
                database.execute(statement)
            database.execute(
                "INSERT OR IGNORE INTO runtime_registry_state VALUES (?, 0)",
                (self.store.project_id,),
            )

    def _revision_in_transaction(self, database: sqlite3.Connection) -> int:
        row = database.execute(
            "SELECT structural_revision FROM runtime_registry_state WHERE project_id=?",
            (self.store.project_id,),
        ).fetchone()
        if row is None or type(row["structural_revision"]) is not int:
            raise ValueError("Runtime structural revision is unavailable")
        return row["structural_revision"]

    def structural_revision(self) -> int:
        with self.store.transaction() as database:
            return self._revision_in_transaction(database)

    def structural_revision_in_transaction(self, database: sqlite3.Connection) -> int:
        """Resolve the structural fence inside a caller-owned store transaction."""
        self.store._require_transaction_identity(database)
        return self._revision_in_transaction(database)

    def _decode_entity(self, row: sqlite3.Row, structural_revision: int) -> RuntimeEntity:
        try:
            owner = json.loads(row["owner_json"])
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError("Runtime owner metadata is invalid") from exc
        if not isinstance(owner, dict):
            raise ValueError("Runtime owner metadata is invalid")
        return RuntimeEntity(
            entity_id=row["entity_id"],
            address=RuntimeAddress(
                self.store.project_id,
                self.store.replica_id,
                row["runtime_id"],
            ),
            kind=row["kind"],
            owner_ref=owner.get("owner_ref")
            if isinstance(owner.get("owner_ref"), str)
            else None,
            owner_version=(
                owner.get("owner_version")
                if isinstance(owner.get("owner_version"), str)
                else None
            ),
            state=row["state"],
            parent_runtime_id=row["parent_runtime_id"],
            structural_revision=structural_revision,
            tombstoned=bool(row["tombstoned"] or row["state"] == "tombstoned"),
        )

    def _entity_by_clause(
        self, database: sqlite3.Connection, clause: str, value: str
    ) -> RuntimeEntity | None:
        revision = self._revision_in_transaction(database)
        row = database.execute(
            "SELECT e.*, s.parent_runtime_id, "
            "COALESCE(s.tombstoned, 0) AS tombstoned "
            "FROM runtime_entities AS e LEFT JOIN runtime_structure AS s "
            "ON s.child_runtime_id=e.runtime_id "
            f"WHERE e.{clause}=?",
            (value,),
        ).fetchone()
        return None if row is None else self._decode_entity(row, revision)

    def project_runtime(self) -> RuntimeEntity:
        expected_runtime_id = f"runtime:{self.store.replica_id}"
        with self.store.transaction() as database:
            entity = self._entity_by_clause(database, "entity_id", self.store.project_id)
        if (
            entity is None
            or entity.kind != "project"
            or entity.address.runtime_id != expected_runtime_id
            or entity.parent_runtime_id is not None
            or entity.tombstoned
        ):
            raise ValueError("Canonical project runtime is missing or invalid")
        return entity

    def resolve_entity(self, entity_id: str) -> RuntimeEntity | None:
        entity_id = _identifier(entity_id, "entity_id")
        with self.store.transaction() as database:
            return self._entity_by_clause(database, "entity_id", entity_id)

    def _require_terminal_runtime(
        self,
        database: sqlite3.Connection,
        runtime_id: str,
        label: str,
        *,
        allow_tombstoned: bool = False,
    ) -> sqlite3.Row:
        subject = "Runtime" if label == "runtime" else f"{label.capitalize()} runtime"
        unknown = "Unknown runtime" if label == "runtime" else f"Unknown {label} runtime"
        row = database.execute(
            "SELECT e.*, s.parent_runtime_id, "
            "COALESCE(s.tombstoned, 0) AS tombstoned, "
            "r.state AS registration_state "
            "FROM runtime_entities AS e LEFT JOIN runtime_structure AS s "
            "ON s.child_runtime_id=e.runtime_id "
            "LEFT JOIN runtime_registrations AS r ON r.runtime_id=e.runtime_id "
            "WHERE e.runtime_id=?",
            (runtime_id,),
        ).fetchone()
        if row is None:
            pending = database.execute(
                "SELECT 1 FROM runtime_registrations WHERE runtime_id=?", (runtime_id,)
            ).fetchone()
            if pending is not None:
                raise ValueError(f"{subject} registration is incomplete")
            raise ValueError(unknown)
        tombstoned = bool(row["tombstoned"] or row["state"] == "tombstoned")
        if row["kind"] == "project":
            if row["parent_runtime_id"] is not None or tombstoned:
                raise ValueError("Canonical project runtime is missing or invalid")
            return row
        if (
            row["registration_state"] != RegistrationState.RUNTIME_REGISTERED.value
            or row["parent_runtime_id"] is None
        ):
            raise ValueError(f"{subject} registration is incomplete")
        if tombstoned and not allow_tombstoned:
            raise ValueError(f"{subject} is tombstoned")
        return row

    def _check_expected_revision(
        self, database: sqlite3.Connection, expected_structural_revision: int
    ) -> int:
        if type(expected_structural_revision) is not int or expected_structural_revision < 0:
            raise ValueError("expected_structural_revision must be nonnegative")
        current = self._revision_in_transaction(database)
        if current != expected_structural_revision:
            raise ValueError(f"Stale structural revision: expected {current}")
        return current

    def _advance_revision(self, database: sqlite3.Connection, current: int) -> int:
        changed = database.execute(
            "UPDATE runtime_registry_state SET structural_revision=? "
            "WHERE project_id=? AND structural_revision=?",
            (current + 1, self.store.project_id, current),
        )
        if changed.rowcount != 1:
            raise ValueError("Structural revision conflict")
        return current + 1

    def _validate_parent_chain(
        self,
        database: sqlite3.Connection,
        child_runtime_id: str,
        parent_runtime_id: str,
    ) -> None:
        current: str | None = parent_runtime_id
        seen: set[str] = set()
        remaining = self.traversal_budget
        while current is not None:
            if remaining == 0:
                raise ValueError("Ancestor traversal work budget exceeded")
            remaining -= 1
            if current == child_runtime_id or current in seen:
                raise ValueError("Structural cycle refused")
            seen.add(current)
            row = self._require_terminal_runtime(database, current, "parent")
            current = row["parent_runtime_id"]

    def register_entity(
        self,
        *,
        entity_id: str,
        parent_runtime_id: str,
        owner: OwnerAdapter,
        retry_key: str,
    ) -> EntityRegistration:
        entity_id = _identifier(entity_id, "entity_id")
        parent_runtime_id = _identifier(parent_runtime_id, "parent_runtime_id")
        retry_key = _identifier(retry_key, "retry_key")
        if not isinstance(owner, OwnerAdapter):
            raise ValueError("owner must implement the explicit OwnerAdapter protocol")
        owner_ref = owner.owner_ref
        runtime_id = runtime_id_for(self.store.project_id, entity_id)
        request = OwnerCreateRequest(entity_id, runtime_id, owner_ref, retry_key)
        with self.store.transaction(write=True) as database:
            row = database.execute(
                "SELECT * FROM runtime_registrations "
                "WHERE retry_key=? OR entity_id=? OR runtime_id=?",
                (retry_key, entity_id, runtime_id),
            ).fetchone()
            if row is None:
                self._require_terminal_runtime(database, parent_runtime_id, "parent")
                timestamp = now()
                database.execute(
                    "INSERT INTO runtime_registrations "
                    "VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)",
                    (
                        retry_key,
                        entity_id,
                        runtime_id,
                        parent_runtime_id,
                        owner_ref,
                        RegistrationState.PREPARED.value,
                        timestamp,
                        timestamp,
                    ),
                )
            else:
                self._validate_registration_request(row, request, parent_runtime_id)
                if row["state"] != RegistrationState.RUNTIME_REGISTERED.value:
                    self._require_terminal_runtime(database, parent_runtime_id, "parent")
        _registration_checkpoint("after-prepared")
        return self.reconcile_registration(retry_key, owner)

    def _validate_registration_request(
        self,
        row: sqlite3.Row,
        request: OwnerCreateRequest,
        parent_runtime_id: str,
    ) -> None:
        intended = (
            request.retry_key,
            request.entity_id,
            request.runtime_id,
            parent_runtime_id,
            request.owner_ref,
        )
        actual = tuple(
            row[key]
            for key in (
                "retry_key",
                "entity_id",
                "runtime_id",
                "parent_runtime_id",
                "owner_ref",
            )
        )
        if actual == intended:
            return
        if row["retry_key"] == request.retry_key:
            raise ValueError("Registration retry key was used for different content")
        raise ValueError("Evergreen entity already has a different registration")

    def _claim_external_reconciliation(
        self, database: sqlite3.Connection, retry_key: str
    ) -> tuple[sqlite3.Row, _RegistrationClaim | None]:
        registration = database.execute(
            "SELECT * FROM runtime_registrations WHERE retry_key=?", (retry_key,)
        ).fetchone()
        if registration is None:
            raise ValueError("Unknown registration retry key")
        if registration["state"] not in {
            RegistrationState.PREPARED.value,
            RegistrationState.OWNER_UNCERTAIN.value,
        }:
            return registration, None
        self._require_terminal_runtime(database, registration["parent_runtime_id"], "parent")
        observed_at = time.time()
        claim = database.execute(
            "SELECT * FROM runtime_registration_claims WHERE retry_key=?", (retry_key,)
        ).fetchone()
        if claim is None:
            generation = 1
            database.execute(
                "INSERT INTO runtime_registration_claims VALUES (?, ?, ?, ?, ?)",
                (
                    retry_key,
                    self._claimant_id,
                    generation,
                    observed_at + self.registration_lease_seconds,
                    now(),
                ),
            )
        elif claim["claimant_id"] == self._claimant_id:
            generation = claim["generation"]
            database.execute(
                "UPDATE runtime_registration_claims "
                "SET lease_expires_at=?, updated_at=? WHERE retry_key=?",
                (observed_at + self.registration_lease_seconds, now(), retry_key),
            )
        elif claim["lease_expires_at"] <= observed_at:
            generation = claim["generation"] + 1
            changed = database.execute(
                "UPDATE runtime_registration_claims "
                "SET claimant_id=?, generation=?, lease_expires_at=?, updated_at=? "
                "WHERE retry_key=? AND generation=? AND lease_expires_at=?",
                (
                    self._claimant_id,
                    generation,
                    observed_at + self.registration_lease_seconds,
                    now(),
                    retry_key,
                    claim["generation"],
                    claim["lease_expires_at"],
                ),
            )
            if changed.rowcount != 1:
                raise ValueError("Registration reconciliation claim conflict")
        else:
            raise ValueError("Registration reconciliation is already claimed")
        return registration, _RegistrationClaim(self._claimant_id, generation)

    def _start_external_attempt(self, retry_key: str) -> None:
        with self._attempt_guard:
            if retry_key in self._active_external_retries:
                raise ValueError("Registration reconciliation is already claimed")
            self._active_external_retries.add(retry_key)

    def _finish_external_attempt(self, retry_key: str) -> None:
        with self._attempt_guard:
            self._active_external_retries.discard(retry_key)

    def _claim_is_current(
        self,
        database: sqlite3.Connection,
        retry_key: str,
        claim: _RegistrationClaim,
    ) -> bool:
        row = database.execute(
            "SELECT claimant_id, generation FROM runtime_registration_claims WHERE retry_key=?",
            (retry_key,),
        ).fetchone()
        return row is not None and tuple(row) == (claim.claimant_id, claim.generation)

    def _confirm_external_owner(
        self,
        retry_key: str,
        claim: _RegistrationClaim,
        owner_record: OwnerRecord,
    ) -> None:
        with self.store.transaction(write=True) as database:
            registration = database.execute(
                "SELECT * FROM runtime_registrations WHERE retry_key=?", (retry_key,)
            ).fetchone()
            if registration is None:
                raise ValueError("Registration disappeared during owner reconciliation")
            if self._claim_is_current(database, retry_key, claim):
                if registration["state"] != RegistrationState.OWNER_UNCERTAIN.value:
                    raise ValueError("Registration changed during owner reconciliation")
                self._confirm_owner(database, retry_key, owner_record)
                return
            confirmed = (
                registration["owner_identity"],
                registration["owner_version"],
            )
            observed = (owner_record.entity_id, owner_record.version)
            if (
                registration["state"]
                in {
                    RegistrationState.OWNER_CONFIRMED.value,
                    RegistrationState.RUNTIME_REGISTERED.value,
                }
                and confirmed == observed
            ):
                return
            if registration["state"] in {
                RegistrationState.OWNER_CONFIRMED.value,
                RegistrationState.RUNTIME_REGISTERED.value,
            }:
                raise ValueError("Owner result conflicts with confirmed owner identity/version")
            raise ValueError("Registration reconciliation lease was lost")

    def reconcile_registration(self, retry_key: str, owner: OwnerAdapter) -> EntityRegistration:
        retry_key = _identifier(retry_key, "retry_key")
        if not isinstance(owner, OwnerAdapter):
            raise ValueError("owner must implement the explicit OwnerAdapter protocol")
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_registrations WHERE retry_key=?", (retry_key,)
            ).fetchone()
        if row is None:
            raise ValueError("Unknown registration retry key")
        if row["owner_ref"] != owner.owner_ref:
            raise ValueError("Registration belongs to a different owner")
        request = OwnerCreateRequest(
            row["entity_id"], row["runtime_id"], row["owner_ref"], row["retry_key"]
        )
        state = RegistrationState(row["state"])
        if state is RegistrationState.RUNTIME_REGISTERED:
            self.require_registered(request.runtime_id)
            return self._registration(row)

        if state is RegistrationState.PREPARED:
            if isinstance(owner, LocalOwnerAdapter):
                if (
                    owner.store.path != self.store.path
                    or owner.store.project_id != self.store.project_id
                    or owner.store.replica_id != self.store.replica_id
                ):
                    raise ValueError("Local owner must share this RuntimeStore")
                with self.store.transaction(write=True) as database:
                    current = database.execute(
                        "SELECT state, parent_runtime_id FROM runtime_registrations "
                        "WHERE retry_key=?",
                        (retry_key,),
                    ).fetchone()
                    if current is None or current["state"] != RegistrationState.PREPARED.value:
                        raise ValueError("Registration changed during local owner commit")
                    self._require_terminal_runtime(
                        database, current["parent_runtime_id"], "parent"
                    )
                    prepared = owner.prepare_create(request)
                    if prepared != request:
                        raise ValueError("Owner changed the deterministic create request")
                    owner_record = owner.commit_create_in_transaction(database, request)
                    self._validate_owner_record(request, owner_record)
                    self._confirm_owner(database, retry_key, owner_record)
                _registration_checkpoint("after-owner-confirmed")
                state = RegistrationState.OWNER_CONFIRMED
        if not isinstance(owner, LocalOwnerAdapter) and state in {
            RegistrationState.PREPARED,
            RegistrationState.OWNER_UNCERTAIN,
        }:
            self._start_external_attempt(retry_key)
            try:
                with self.store.transaction(write=True) as database:
                    registration, claim = self._claim_external_reconciliation(
                        database, retry_key
                    )
                    state = RegistrationState(registration["state"])
                if state is RegistrationState.RUNTIME_REGISTERED:
                    self.require_registered(request.runtime_id)
                    return self._registration(registration)
                if state in {
                    RegistrationState.PREPARED,
                    RegistrationState.OWNER_UNCERTAIN,
                }:
                    assert claim is not None
                    if state is RegistrationState.PREPARED:
                        prepared = owner.prepare_create(request)
                        if prepared != request:
                            raise ValueError("Owner changed the deterministic create request")
                        with self.store.transaction(write=True) as database:
                            if not self._claim_is_current(database, retry_key, claim):
                                raise ValueError("Registration reconciliation lease was lost")
                            changed = database.execute(
                                "UPDATE runtime_registrations SET state=?, updated_at=? "
                                "WHERE retry_key=? AND state=?",
                                (
                                    RegistrationState.OWNER_UNCERTAIN.value,
                                    now(),
                                    retry_key,
                                    RegistrationState.PREPARED.value,
                                ),
                            )
                            if changed.rowcount != 1:
                                raise ValueError(
                                    "Registration changed during owner preparation"
                                )
                        state = RegistrationState.OWNER_UNCERTAIN
                    _registration_checkpoint("before-owner-commit")
                    owner_record = owner.lookup_entity(request.entity_id)
                    if owner_record is None:
                        owner_record = owner.commit_create(request)
                        _registration_checkpoint("after-owner-commit")
                    self._validate_owner_record(request, owner_record)
                    self._confirm_external_owner(retry_key, claim, owner_record)
                    _registration_checkpoint("after-owner-confirmed")
                    state = RegistrationState.OWNER_CONFIRMED
            finally:
                self._finish_external_attempt(retry_key)

        if state is RegistrationState.OWNER_CONFIRMED:
            with self.store.transaction(write=True) as database:
                row = database.execute(
                    "SELECT * FROM runtime_registrations WHERE retry_key=?", (retry_key,)
                ).fetchone()
                if row is None:
                    raise ValueError("Registration disappeared during reconciliation")
                self._require_terminal_runtime(database, row["parent_runtime_id"], "parent")
                self._publish_runtime(database, row)
            _registration_checkpoint("after-runtime-insertion")
            with self.store.transaction(write=True) as database:
                database.execute(
                    "UPDATE runtime_registrations SET state=?, updated_at=? "
                    "WHERE retry_key=? AND state=?",
                    (
                        RegistrationState.RUNTIME_REGISTERED.value,
                        now(),
                        retry_key,
                        RegistrationState.OWNER_CONFIRMED.value,
                    ),
                )
                row = database.execute(
                    "SELECT * FROM runtime_registrations WHERE retry_key=?", (retry_key,)
                ).fetchone()
                database.execute(
                    "DELETE FROM runtime_registration_claims WHERE retry_key=?",
                    (retry_key,),
                )
            _registration_checkpoint("after-runtime-registered")
        assert row is not None
        result = self._registration(row)
        if result.state is not RegistrationState.RUNTIME_REGISTERED:
            raise ValueError("Registration recovery did not complete")
        return result

    def _confirm_owner(
        self,
        database: sqlite3.Connection,
        retry_key: str,
        owner_record: OwnerRecord,
    ) -> None:
        database.execute(
            "UPDATE runtime_registrations SET owner_identity=?, owner_version=?, "
            "state=?, updated_at=? WHERE retry_key=?",
            (
                owner_record.entity_id,
                owner_record.version,
                RegistrationState.OWNER_CONFIRMED.value,
                now(),
                retry_key,
            ),
        )

    def _publish_runtime(self, database: sqlite3.Connection, row: sqlite3.Row) -> None:
        if not isinstance(row["owner_identity"], str) or not isinstance(
            row["owner_version"], str
        ):
            raise ValueError("Confirmed registration lacks exact owner identity/version")
        existing_entity = database.execute(
            "SELECT * FROM runtime_entities WHERE runtime_id=? OR entity_id=?",
            (row["runtime_id"], row["entity_id"]),
        ).fetchone()
        existing_edge = database.execute(
            "SELECT * FROM runtime_structure WHERE child_runtime_id=?",
            (row["runtime_id"],),
        ).fetchone()
        owner_json = json.dumps(
            {
                "entity_id": row["owner_identity"],
                "owner_ref": row["owner_ref"],
                "owner_version": row["owner_version"],
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        if existing_entity is not None or existing_edge is not None:
            if (
                existing_entity is None
                or existing_edge is None
                or existing_entity["runtime_id"] != row["runtime_id"]
                or existing_entity["entity_id"] != row["entity_id"]
                or existing_entity["kind"] != "evergreen"
                or existing_entity["owner_json"] != owner_json
                or existing_entity["state"] != "active"
                or existing_edge["parent_runtime_id"] != row["parent_runtime_id"]
                or existing_edge["tombstoned"]
            ):
                raise ValueError("Partial or conflicting runtime publication")
            return
        self._require_terminal_runtime(database, row["parent_runtime_id"], "parent")
        current = self._revision_in_transaction(database)
        revision = self._advance_revision(database, current)
        database.execute(
            "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
            (
                row["runtime_id"],
                row["entity_id"],
                "evergreen",
                owner_json,
                "active",
                now(),
            ),
        )
        database.execute(
            "INSERT INTO runtime_structure VALUES (?, ?, ?, 0)",
            (row["runtime_id"], row["parent_runtime_id"], revision),
        )

    def require_registered(self, runtime_id: str) -> RuntimeEntity:
        runtime_id = _identifier(runtime_id, "runtime_id")
        with self.store.transaction() as database:
            row = self._require_terminal_runtime(database, runtime_id, "runtime")
            return self._decode_entity(row, self._revision_in_transaction(database))

    def require_registered_in_transaction(
        self,
        database: sqlite3.Connection,
        runtime_id: str,
    ) -> RuntimeEntity:
        """Resolve one terminal runtime under the caller's current structural lock."""
        self.store._require_transaction_identity(database)
        runtime_id = _identifier(runtime_id, "runtime_id")
        row = self._require_terminal_runtime(database, runtime_id, "runtime")
        return self._decode_entity(row, self._revision_in_transaction(database))

    def _validate_owner_record(
        self, request: OwnerCreateRequest, owner_record: OwnerRecord
    ) -> None:
        if not isinstance(owner_record, OwnerRecord):
            raise ValueError("Owner returned an invalid entity record")
        if (
            owner_record.entity_id != request.entity_id
            or owner_record.owner_ref != request.owner_ref
        ):
            raise ValueError("Owner returned a conflicting entity identity")

    def _registration(self, row: sqlite3.Row) -> EntityRegistration:
        return EntityRegistration(
            entity_id=row["entity_id"],
            runtime=RuntimeAddress(
                self.store.project_id, self.store.replica_id, row["runtime_id"]
            ),
            parent_runtime=RuntimeAddress(
                self.store.project_id,
                self.store.replica_id,
                row["parent_runtime_id"],
            ),
            owner_ref=row["owner_ref"],
            retry_key=row["retry_key"],
            state=RegistrationState(row["state"]),
        )

    def children_page(
        self,
        parent_runtime_id: str,
        cursor: str | None,
        limit: int,
    ) -> ChildrenPage:
        parent_runtime_id = _identifier(parent_runtime_id, "parent_runtime_id")
        after = _decode_cursor(cursor)
        if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {_MAX_PAGE_SIZE}")
        with self.store.transaction() as database:
            self._require_terminal_runtime(database, parent_runtime_id, "parent")
            revision = self._revision_in_transaction(database)
            rows = database.execute(
                "SELECT e.*, s.parent_runtime_id, s.tombstoned "
                "FROM runtime_structure AS s INDEXED BY runtime_structure_by_parent "
                "JOIN runtime_entities AS e ON e.runtime_id=s.child_runtime_id "
                "WHERE s.parent_runtime_id=? AND s.child_runtime_id>? "
                "AND s.tombstoned=0 AND e.state='active' "
                "ORDER BY s.child_runtime_id LIMIT ?",
                (parent_runtime_id, after, limit + 1),
            ).fetchall()
        visible = rows[:limit]
        has_more = len(rows) > limit
        return ChildrenPage(
            items=tuple(self._decode_entity(row, revision) for row in visible),
            next_cursor=(_encode_cursor(visible[-1]["runtime_id"]) if has_more else None),
            complete=not has_more,
            structural_revision=revision,
        )

    def reparent(
        self,
        child_runtime_id: str,
        parent_runtime_id: str,
        expected_structural_revision: int,
    ) -> int:
        child_runtime_id = _identifier(child_runtime_id, "child_runtime_id")
        parent_runtime_id = _identifier(parent_runtime_id, "parent_runtime_id")
        with self.store.transaction(write=True) as database:
            current = self._check_expected_revision(database, expected_structural_revision)
            child = self._require_terminal_runtime(database, child_runtime_id, "child")
            if child["kind"] == "project":
                raise ValueError("Canonical project runtime cannot be reparented")
            self._validate_parent_chain(database, child_runtime_id, parent_runtime_id)
            revision = self._advance_revision(database, current)
            changed = database.execute(
                "UPDATE runtime_structure SET parent_runtime_id=?, revision=? "
                "WHERE child_runtime_id=?",
                (parent_runtime_id, revision, child_runtime_id),
            )
            if changed.rowcount != 1:
                raise ValueError("Child structural edge is missing")
            return revision

    def tombstone(self, runtime_id: str, *, expected_structural_revision: int) -> int:
        return self._set_tombstone(runtime_id, expected_structural_revision, True)

    def restore(self, runtime_id: str, *, expected_structural_revision: int) -> int:
        return self._set_tombstone(runtime_id, expected_structural_revision, False)

    def _set_tombstone(
        self, runtime_id: str, expected_structural_revision: int, tombstoned: bool
    ) -> int:
        runtime_id = _identifier(runtime_id, "runtime_id")
        with self.store.transaction(write=True) as database:
            current = self._check_expected_revision(database, expected_structural_revision)
            row = self._require_terminal_runtime(
                database, runtime_id, "runtime", allow_tombstoned=True
            )
            if row["kind"] == "project":
                raise ValueError("Canonical project runtime cannot be tombstoned")
            current_tombstone = bool(row["tombstoned"] or row["state"] == "tombstoned")
            if current_tombstone == tombstoned:
                raise ValueError("Runtime tombstone state is unchanged")
            if tombstoned:
                pending_child = database.execute(
                    "SELECT retry_key FROM runtime_registrations "
                    "WHERE parent_runtime_id=? AND state<>? LIMIT 1",
                    (runtime_id, RegistrationState.RUNTIME_REGISTERED.value),
                ).fetchone()
                if pending_child is not None:
                    raise ValueError("Runtime is the parent of a nonterminal registration")
            if not tombstoned:
                edge = database.execute(
                    "SELECT parent_runtime_id FROM runtime_structure WHERE child_runtime_id=?",
                    (runtime_id,),
                ).fetchone()
                if edge is None:
                    raise ValueError("Runtime structural edge is missing")
                self._validate_parent_chain(database, runtime_id, edge["parent_runtime_id"])
            revision = self._advance_revision(database, current)
            database.execute(
                "UPDATE runtime_entities SET state=? WHERE runtime_id=?",
                ("tombstoned" if tombstoned else "active", runtime_id),
            )
            database.execute(
                "UPDATE runtime_structure SET tombstoned=?, revision=? "
                "WHERE child_runtime_id=?",
                (int(tombstoned), revision, runtime_id),
            )
            return revision


__all__ = [
    "ChildrenPage",
    "RuntimeEntity",
    "RuntimeRegistry",
    "runtime_id_for",
]
