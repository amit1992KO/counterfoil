"""Replica-scoped transactional storage for the Evergreen runtime contract.

The constructor never creates a database. ``initialize_empty_for_migration`` is the
only creation API and is intentionally named for tests and the explicit v2 migrator;
normal project entry must not call it before migration publishes the v2 contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .primitives import IDENTIFIER
from .project import state_directory_lock
from .replica import _read_identity
from .runtime_contracts import (
    AttributedInputPin,
    BuiltProjection,
    InvocationPrincipal,
    ProjectionFenceKind,
    ProjectionInput,
    ProjectionReceipt,
    ProjectionRequest,
    ProjectionSnapshotFence,
    ProjectionSourceKind,
    RecordPin,
    RecordScope,
    RegistrationState,
    RequirementBoundary,
    RuntimeAddress,
    SemanticClass,
    SkillEvidence,
    SupplementReceipt,
    decode_cursor,
    encode_cursor,
)
from .runtime_cutover import (
    CUTOVER_META_KEY,
    CUTOVER_META_VALUE,
    CUTOVER_RECEIPT_KEY,
    CUTOVER_RECEIPT_SCHEMA,
    valid_target_evidence,
)
from .runtime_records import validate_v2_record
from .store import now

_SCHEMA_VERSION = "2"
_MAX_PAGE_SIZE = 1_000
_MAX_JSON_BYTES = 256_000
_MAX_PROJECTION_CANDIDATES = 10_000
_MAX_PROJECTION_SOURCE_BYTES = 64_000_000
_PROJECTION_SCHEMA_MIGRATION = "projection-search"
_PROJECTION_SCHEMA_VERSION = "2"
_COMPACT_RECEIPT_SCHEMA = "normalized-receipt-v2"
_NORMALIZED_SKILLS_SCHEMA = "normalized-skills-v2"


def _projection_checkpoint(boundary: str) -> None:
    """Crash-injection seam; production execution intentionally does nothing."""


_PROJECTION_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runtime_schema_migrations("
    "name TEXT PRIMARY KEY, version TEXT NOT NULL, applied_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runtime_projections("
    "projection_id TEXT PRIMARY KEY, runtime_id TEXT NOT NULL, invocation_id TEXT NOT NULL, "
    "agent_id TEXT, work_ref TEXT, purpose TEXT NOT NULL, input_byte_budget INTEGER NOT NULL, "
    "structural_revision INTEGER NOT NULL, status TEXT NOT NULL, prompt_text TEXT NOT NULL, "
    "byte_count INTEGER NOT NULL, digest TEXT NOT NULL, request_json TEXT NOT NULL, "
    "receipt_json TEXT NOT NULL, skill_evidence_json TEXT NOT NULL, "
    "unknown_surfaces_json TEXT NOT NULL, created_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runtime_projection_inputs("
    "projection_id TEXT NOT NULL, ordinal INTEGER NOT NULL, source_project_id TEXT NOT NULL, "
    "source_replica_id TEXT NOT NULL, source_runtime_id TEXT NOT NULL, "
    "source_kind TEXT NOT NULL, "
    "source_id TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL, "
    "boundary TEXT NOT NULL, use_name TEXT, selected INTEGER NOT NULL, "
    "reason_code TEXT NOT NULL, reason_text TEXT NOT NULL, relevance INTEGER NOT NULL, "
    "PRIMARY KEY(projection_id, ordinal))",
    "CREATE TABLE IF NOT EXISTS runtime_projection_skills("
    "projection_id TEXT NOT NULL, ordinal INTEGER NOT NULL, skill_id TEXT NOT NULL, "
    "declared TEXT NOT NULL, available TEXT NOT NULL, loaded TEXT NOT NULL, "
    "called TEXT NOT NULL, applied TEXT NOT NULL, outcome_observed TEXT NOT NULL, "
    "PRIMARY KEY(projection_id, ordinal))",
    "CREATE TABLE IF NOT EXISTS runtime_context_supplements("
    "supplement_id TEXT PRIMARY KEY, projection_id TEXT NOT NULL, invocation_id TEXT NOT NULL, "
    "use_name TEXT NOT NULL, requirement_set_digest TEXT NOT NULL, "
    "source_revisions_json TEXT NOT NULL, content_text TEXT NOT NULL, "
    "byte_count INTEGER NOT NULL, "
    "digest TEXT NOT NULL, created_at TEXT NOT NULL, "
    "UNIQUE(invocation_id, projection_id, use_name, requirement_set_digest))",
    "CREATE TABLE IF NOT EXISTS runtime_read_grants("
    "grant_id TEXT PRIMARY KEY, governing_runtime_id TEXT NOT NULL, "
    "target_runtime_id TEXT NOT NULL, "
    "owner_ref TEXT NOT NULL, operations_json TEXT NOT NULL, digest TEXT NOT NULL, "
    "created_at TEXT NOT NULL, UNIQUE(governing_runtime_id, target_runtime_id, owner_ref))",
    "CREATE TABLE IF NOT EXISTS runtime_head_search("
    "record_id TEXT PRIMARY KEY, runtime_id TEXT NOT NULL, head_sequence INTEGER NOT NULL, "
    "revision INTEGER NOT NULL, semantic_class TEXT NOT NULL, kind TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runtime_projection_contracts("
    "runtime_id TEXT NOT NULL, source_kind TEXT NOT NULL, source_id TEXT NOT NULL, "
    "revision INTEGER NOT NULL, digest TEXT NOT NULL, content_text TEXT NOT NULL, "
    "created_at TEXT NOT NULL, PRIMARY KEY(runtime_id, source_kind, source_id, revision))",
    "CREATE TABLE IF NOT EXISTS runtime_projection_contract_heads("
    "runtime_id TEXT NOT NULL, source_kind TEXT NOT NULL, source_id TEXT NOT NULL, "
    "revision INTEGER NOT NULL, PRIMARY KEY(runtime_id, source_kind, source_id))",
    "CREATE INDEX IF NOT EXISTS runtime_projections_by_invocation "
    "ON runtime_projections(invocation_id, created_at, projection_id)",
    "CREATE INDEX IF NOT EXISTS runtime_projections_by_runtime "
    "ON runtime_projections(runtime_id, created_at, projection_id)",
    "CREATE INDEX IF NOT EXISTS runtime_projection_inputs_by_source "
    "ON runtime_projection_inputs(source_project_id, source_replica_id, source_runtime_id, "
    "source_kind, source_id, revision)",
    "CREATE INDEX IF NOT EXISTS runtime_projection_inputs_by_use "
    "ON runtime_projection_inputs(projection_id, boundary, use_name, selected, ordinal)",
    "CREATE INDEX IF NOT EXISTS runtime_projection_skills_by_projection "
    "ON runtime_projection_skills(projection_id, ordinal)",
    "CREATE INDEX IF NOT EXISTS runtime_supplements_by_use "
    "ON runtime_context_supplements(invocation_id, projection_id, use_name, "
    "requirement_set_digest, created_at)",
    "CREATE INDEX IF NOT EXISTS runtime_read_grants_by_target "
    "ON runtime_read_grants(governing_runtime_id, target_runtime_id, owner_ref)",
    "CREATE INDEX IF NOT EXISTS runtime_records_by_kind "
    "ON runtime_records(runtime_id, json_extract(body, '$.kind'), sequence, id, revision)",
    "CREATE INDEX IF NOT EXISTS runtime_heads_by_semantic "
    "ON runtime_heads(runtime_id, semantic_class, sequence, id)",
    "CREATE INDEX IF NOT EXISTS runtime_head_search_by_kind "
    "ON runtime_head_search(runtime_id, kind, head_sequence, record_id)",
    "CREATE INDEX IF NOT EXISTS runtime_head_search_by_semantic "
    "ON runtime_head_search(runtime_id, semantic_class, head_sequence, record_id)",
    "CREATE INDEX IF NOT EXISTS runtime_projection_contracts_by_runtime "
    "ON runtime_projection_contracts(runtime_id, source_kind, source_id, revision)",
)
_SCHEMA = (
    "CREATE TABLE runtime_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE runtime_entities("
    "runtime_id TEXT PRIMARY KEY, entity_id TEXT UNIQUE, kind TEXT NOT NULL, "
    "owner_json TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL)",
    "CREATE TABLE runtime_structure("
    "child_runtime_id TEXT PRIMARY KEY, parent_runtime_id TEXT NOT NULL, "
    "revision INTEGER NOT NULL, tombstoned INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE runtime_records("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, "
    "revision INTEGER NOT NULL, runtime_id TEXT NOT NULL, scope TEXT NOT NULL, "
    "semantic_class TEXT NOT NULL, provenance TEXT NOT NULL, applicability TEXT NOT NULL, "
    "uncertainty TEXT NOT NULL, corrections TEXT NOT NULL, legacy TEXT, "
    "body TEXT NOT NULL, recorded_at TEXT NOT NULL, "
    "UNIQUE(id, revision))",
    "CREATE TABLE runtime_heads("
    "id TEXT PRIMARY KEY, revision INTEGER NOT NULL, runtime_id TEXT NOT NULL, "
    "scope TEXT NOT NULL, semantic_class TEXT NOT NULL, sequence INTEGER NOT NULL)",
    "CREATE TABLE runtime_record_authority("
    "id TEXT NOT NULL, revision INTEGER NOT NULL, agent_id TEXT, "
    "invocation_id TEXT, owner_ref TEXT, PRIMARY KEY(id, revision))",
    "CREATE TABLE runtime_retries("
    "retry_key TEXT PRIMARY KEY, digest TEXT NOT NULL, result_json TEXT NOT NULL)",
    "CREATE TABLE runtime_invocations("
    "invocation_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, replica_id TEXT NOT NULL, "
    "runtime_id TEXT NOT NULL, principal_json TEXT NOT NULL, created_at TEXT NOT NULL)",
    "CREATE TABLE runtime_edges("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, runtime_id TEXT NOT NULL, "
    "source_ref TEXT NOT NULL, target_ref TEXT NOT NULL, kind TEXT NOT NULL, "
    "body TEXT NOT NULL, recorded_at TEXT NOT NULL)",
    "CREATE TABLE runtime_messages("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, runtime_id TEXT NOT NULL, "
    "message_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL, recorded_at TEXT NOT NULL)",
    "CREATE TABLE runtime_checkpoints("
    "runtime_id TEXT PRIMARY KEY, generation INTEGER NOT NULL, "
    "state_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE runtime_provider_work("
    "message_id TEXT PRIMARY KEY, runtime_id TEXT NOT NULL, state TEXT NOT NULL, "
    "body_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE runtime_mailbox("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL UNIQUE, "
    "retry_key TEXT NOT NULL UNIQUE, target_runtime_id TEXT NOT NULL, "
    "envelope_json TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL, "
    "attempt_count INTEGER NOT NULL DEFAULT 0, lease_owner TEXT, lease_expires_at REAL, "
    "result_json TEXT, refusal_reason TEXT, import_handoff_ref TEXT, "
    "awaiting_external INTEGER NOT NULL DEFAULT 0, external_owner_ref TEXT, "
    "expected_owner_version TEXT, resulting_owner_version TEXT, "
    "created_at TEXT NOT NULL, delivered_at TEXT, acknowledged_at TEXT, "
    "resolved_at TEXT, failed_at TEXT, updated_at TEXT NOT NULL)",
    "CREATE INDEX runtime_heads_by_runtime ON runtime_heads(runtime_id, sequence, id)",
    "CREATE INDEX runtime_heads_by_scope ON runtime_heads(runtime_id, scope, sequence, id)",
    "CREATE INDEX runtime_history_by_record ON runtime_records(id, sequence)",
    "CREATE INDEX runtime_history_by_runtime ON runtime_records(runtime_id, sequence)",
    "CREATE INDEX runtime_edges_by_runtime ON runtime_edges(runtime_id, sequence)",
    "CREATE INDEX runtime_edges_by_kind ON runtime_edges(runtime_id, kind, sequence)",
    "CREATE INDEX runtime_messages_by_runtime ON runtime_messages(runtime_id, sequence)",
    "CREATE INDEX runtime_provider_work_by_runtime_state "
    "ON runtime_provider_work(runtime_id, state, message_id)",
    "CREATE INDEX runtime_mailbox_by_target_state "
    "ON runtime_mailbox(target_runtime_id, state, sequence)",
    "CREATE INDEX runtime_mailbox_by_state_lease "
    "ON runtime_mailbox(state, lease_expires_at, sequence)",
    "CREATE INDEX runtime_invocations_by_runtime "
    "ON runtime_invocations(runtime_id, invocation_id)",
)
_SCHEMA = _SCHEMA + _PROJECTION_SCHEMA

_PROJECTION_REQUIRED_TABLES = frozenset(
    {
        "runtime_projections",
        "runtime_projection_inputs",
        "runtime_projection_skills",
        "runtime_context_supplements",
        "runtime_read_grants",
        "runtime_head_search",
        "runtime_projection_contracts",
        "runtime_projection_contract_heads",
        "runtime_schema_migrations",
    }
)
_PROJECTION_REQUIRED_INDEXES = frozenset(
    {
        "runtime_projections_by_invocation",
        "runtime_projections_by_runtime",
        "runtime_projection_inputs_by_source",
        "runtime_projection_inputs_by_use",
        "runtime_projection_skills_by_projection",
        "runtime_supplements_by_use",
        "runtime_read_grants_by_target",
        "runtime_records_by_kind",
        "runtime_heads_by_semantic",
        "runtime_head_search_by_kind",
        "runtime_head_search_by_semantic",
        "runtime_projection_contracts_by_runtime",
    }
)

_REQUIRED_TABLES = frozenset(
    {
        "runtime_meta",
        "runtime_entities",
        "runtime_structure",
        "runtime_records",
        "runtime_heads",
        "runtime_record_authority",
        "runtime_retries",
        "runtime_invocations",
        "runtime_edges",
        "runtime_messages",
    }
)
_REQUIRED_INDEXES = frozenset(
    {
        "runtime_heads_by_runtime",
        "runtime_heads_by_scope",
        "runtime_history_by_record",
        "runtime_history_by_runtime",
        "runtime_edges_by_runtime",
        "runtime_edges_by_kind",
        "runtime_messages_by_runtime",
        "runtime_invocations_by_runtime",
    }
)


@dataclass(frozen=True)
class RuntimePage:
    items: tuple[dict[str, Any], ...]
    next_cursor: str | None
    complete: bool


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def _optional_identifier(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _identifier(value, label)


def _reference(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 4_000:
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


def _unbounded_canonical_bytes(value: object, label: str) -> bytes:
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (RecursionError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc


def _unbounded_digest(value: object, label: str) -> str:
    """Hash bounded-count aggregate metadata without applying a single-row body cap."""
    return hashlib.sha256(_unbounded_canonical_bytes(value, label)).hexdigest()


def _ordered_values_digest(values: Sequence[object], label: str) -> str:
    """Hash one canonical ordered JSON array without materializing the aggregate."""
    digest = hashlib.sha256()
    digest.update(b"[")
    for ordinal, value in enumerate(values):
        if ordinal:
            digest.update(b",")
        digest.update(_canonical_json(value, label).encode("utf-8"))
    digest.update(b"]")
    return digest.hexdigest()


def _projection_identity_digest(
    request: ProjectionRequest,
    principal: InvocationPrincipal,
    status: str,
    prompt_digest: str,
    inputs: tuple[ProjectionInput, ...],
    fences: tuple[ProjectionSnapshotFence, ...],
    skills: tuple[SkillEvidence, ...],
    unknown_surfaces: tuple[str, ...],
) -> str:
    """Hash exact normalized projection content without one monolithic JSON value."""
    digest = hashlib.sha256(b"counterfoil-projection-identity-v2\0")
    header = _canonical_json(
        {
            "request": request.as_dict(),
            "principal": principal.as_dict(),
            "status": status,
            "prompt_digest": prompt_digest,
            "input_count": len(inputs),
            "fence_count": len(fences),
            "skill_count": len(skills),
            "unknown_surfaces": list(unknown_surfaces),
        },
        "projection identity header",
    ).encode("utf-8")
    digest.update(len(header).to_bytes(8, "big"))
    digest.update(header)
    for kind, items in (("input", inputs), ("fence", fences), ("skill", skills)):
        for item in items:
            encoded = _canonical_json(
                {"kind": kind, "value": item.as_dict()},
                "projection identity component",
            ).encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    return digest.hexdigest()


def _legacy_projection_identity_digest(
    request: ProjectionRequest,
    principal: InvocationPrincipal,
    status: str,
    prompt_digest: str,
    inputs: tuple[ProjectionInput, ...],
    fences: tuple[ProjectionSnapshotFence, ...],
) -> str:
    """Reproduce the v1 ID so exact retries do not alias across the v2 cutover."""
    value = {
        "request": request.as_dict(),
        "invocation_principal": principal.as_dict(),
        "status": status,
        "prompt_digest": prompt_digest,
        "inputs": [item.as_dict() for item in inputs],
        "snapshot_fences": [item.as_dict() for item in fences],
    }
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (RecursionError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("legacy projection identity is invalid") from exc
    return hashlib.sha256(encoded).hexdigest()


def _page_limit(limit: object) -> int:
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {_MAX_PAGE_SIZE}")
    return limit


def _page(
    rows: Sequence[sqlite3.Row],
    limit: int,
    decoder: Any,
    *,
    cursor_key: str = "sequence",
) -> RuntimePage:
    visible = rows[:limit]
    has_more = len(rows) > limit
    items = tuple(decoder(row) for row in visible)
    next_cursor = encode_cursor(visible[-1][cursor_key]) if has_more else None
    return RuntimePage(items=items, next_cursor=next_cursor, complete=not has_more)


def _decode_body(value: str, label: str = "stored JSON") -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} is invalid") from exc


def _validate_cutover_receipt(value: object, project_id: str, replica_id: str) -> None:
    if not isinstance(value, str):
        raise ValueError("Runtime database cutover receipt is invalid")
    receipt = _decode_body(value, "runtime cutover receipt")
    expected_fields = {
        "schema",
        "status",
        "plan_digest",
        "project_id",
        "replica_id",
        "runtime_id",
        "entity_created_at",
        "record_revisions",
        "edge_count",
        "legacy_database_bytes",
        "legacy_database_digest",
        "target_evidence",
    }
    if (
        not isinstance(receipt, dict)
        or set(receipt) != expected_fields
        or receipt.get("schema") != CUTOVER_RECEIPT_SCHEMA
        or receipt.get("status") != "complete"
        or receipt.get("project_id") != project_id
        or receipt.get("replica_id") != replica_id
        or receipt.get("runtime_id") != f"runtime:{replica_id}"
        or not isinstance(receipt.get("entity_created_at"), str)
        or not receipt["entity_created_at"]
        or type(receipt.get("record_revisions")) is not int
        or receipt["record_revisions"] < 0
        or type(receipt.get("edge_count")) is not int
        or receipt["edge_count"] < 0
        or type(receipt.get("legacy_database_bytes")) is not int
        or receipt["legacy_database_bytes"] < 0
        or not isinstance(receipt.get("legacy_database_digest"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", receipt["legacy_database_digest"])
        or not valid_target_evidence(receipt.get("target_evidence"))
        or receipt["target_evidence"]["records"]["count"] != receipt["record_revisions"]
        or receipt["target_evidence"]["edges"]["count"] != receipt["edge_count"]
        or not isinstance(receipt.get("plan_digest"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", receipt["plan_digest"])
        or _canonical_json(receipt, "runtime cutover receipt") != value
    ):
        raise ValueError("Runtime database cutover receipt is invalid")


def _database_identity(path: Path) -> tuple[int, int]:
    if path.is_symlink():
        raise ValueError("Symlink runtime database refused")
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError("Runtime database must be a regular file")
    if stat.S_IMODE(metadata.st_mode) != 0o600:
        raise ValueError("Runtime database mode must be 0600")
    return metadata.st_dev, metadata.st_ino


def _verify_open_database(
    db: sqlite3.Connection, path: Path, expected_identity: tuple[int, int]
) -> None:
    database = db.execute("PRAGMA database_list").fetchone()
    if database is None or not database[2]:
        raise ValueError("Runtime database open identity is unavailable")
    opened_path = Path(database[2])
    try:
        current_identity = _database_identity(path)
        opened_identity = _database_identity(opened_path)
    except (OSError, ValueError) as exc:
        raise ValueError("Runtime database changed during open") from exc
    if current_identity != expected_identity or opened_identity != expected_identity:
        raise ValueError("Runtime database changed during open")


class RuntimeStore:
    """The single transactional owner for one project's checkout-local replica."""

    def __init__(
        self,
        path: Path,
        project_id: str,
        replica_id: str,
        *,
        migration_owner: bool = False,
    ):
        self.path = path.expanduser().absolute()
        self.project_id = _identifier(project_id, "project_id")
        self.replica_id = _identifier(replica_id, "replica_id")
        self._migration_owner = migration_owner
        self._projection_schema_ready = False

    def _refuse_pending_migration(self) -> None:
        journal = self.path.parent / ".runtime-migration.json"
        if (journal.exists() or journal.is_symlink()) and not self._migration_owner:
            raise ValueError(
                "Runtime migration is incomplete; rerun counterfoil runtime migrate --apply "
                "with the original expected digest"
            )

    def initialize_empty_for_migration(self) -> None:
        """Create an empty v2 store for explicit migration/tests, never normal entry."""
        parent = self.path.parent
        if parent.is_symlink():
            raise ValueError("Symlink runtime database directory refused")
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not parent.is_dir() or parent.is_symlink():
            raise ValueError("Runtime database parent must be an exact directory")

        temporary: Path | None = None
        connection: sqlite3.Connection | None = None
        published = False
        try:
            with state_directory_lock(parent):
                self._refuse_pending_migration()
                replica_path = parent / "replica.json"
                if replica_path.exists() or replica_path.is_symlink():
                    saved = _read_identity(replica_path, self.project_id)
                    if saved.replica_id != self.replica_id:
                        raise ValueError(
                            "Runtime store identity does not match saved replica identity"
                        )
                descriptor, temporary_name = tempfile.mkstemp(
                    prefix=f".{self.path.name}.", suffix=".tmp", dir=parent
                )
                temporary = Path(temporary_name)
                os.close(descriptor)
                os.chmod(temporary, 0o600)
                connection = sqlite3.connect(temporary, isolation_level=None)
                connection.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA:
                    connection.execute(statement)
                connection.executemany(
                    "INSERT INTO runtime_meta(key, value) VALUES (?, ?)",
                    (
                        ("schema", _SCHEMA_VERSION),
                        ("project_id", self.project_id),
                        ("replica_id", self.replica_id),
                    ),
                )
                connection.commit()
                connection.close()
                connection = None
                try:
                    os.link(temporary, self.path, follow_symlinks=False)
                except FileExistsError:
                    pass
                else:
                    published = True
                    directory_fd = os.open(parent, os.O_RDONLY | os.O_NOFOLLOW)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Runtime database unavailable or invalid: {exc}") from exc
        finally:
            if connection is not None:
                connection.close()
            if temporary is not None and temporary.exists():
                temporary.unlink()
        if not published:
            with self.transaction():
                return

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Yield one identity-checked transaction and own its commit or rollback."""
        if type(write) is not bool:
            raise ValueError("write must be a boolean")
        if not self.path.exists() and not self.path.is_symlink():
            raise ValueError(
                "Runtime v2 database is absent; explicit migration initialization is required"
            )
        connection: sqlite3.Connection | None = None
        with state_directory_lock(self.path.parent, write=write):
            self._refuse_pending_migration()
            try:
                expected_identity = _database_identity(self.path)
                mode = "rw" if write else "ro"
                uri = self.path.as_uri() + f"?mode={mode}"
                connection = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)
                connection.row_factory = sqlite3.Row
                _verify_open_database(connection, self.path, expected_identity)
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                self._check_identity(connection)
                yield connection
                connection.commit()
            except sqlite3.DatabaseError as exc:
                if connection is not None and connection.in_transaction:
                    connection.rollback()
                raise ValueError(f"Runtime database unavailable or invalid: {exc}") from exc
            except BaseException:
                if connection is not None and connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                if connection is not None:
                    connection.close()

    def _check_identity(self, db: sqlite3.Connection) -> None:
        objects = {
            (row["type"], row["name"])
            for row in db.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        }
        if any(("table", name) not in objects for name in _REQUIRED_TABLES) or any(
            ("index", name) not in objects for name in _REQUIRED_INDEXES
        ):
            raise ValueError("Incomplete runtime v2 database schema")
        metadata = dict(db.execute("SELECT key, value FROM runtime_meta"))
        expected = {
            "schema": _SCHEMA_VERSION,
            "project_id": self.project_id,
            "replica_id": self.replica_id,
        }
        optional_cutover = metadata.pop(CUTOVER_META_KEY, None)
        optional_receipt = metadata.pop(CUTOVER_RECEIPT_KEY, None)
        if metadata != expected or (optional_cutover is None) != (optional_receipt is None):
            raise ValueError("Runtime database identity mismatch")
        if optional_cutover is not None and optional_cutover != CUTOVER_META_VALUE:
            raise ValueError("Runtime database identity mismatch")
        if optional_receipt is not None:
            _validate_cutover_receipt(optional_receipt, self.project_id, self.replica_id)

    def save_invocation_in_transaction(
        self,
        db: sqlite3.Connection,
        address: RuntimeAddress,
        principal: InvocationPrincipal,
    ) -> None:
        self._require_transaction_identity(db)
        self._address(address)
        if principal.invocation_id == "":  # Defensive; the contract already rejects this.
            raise ValueError("Invalid invocation identity")
        encoded = _canonical_json(principal.as_dict(), "invocation principal")
        prior = db.execute(
            "SELECT project_id, replica_id, runtime_id, principal_json "
            "FROM runtime_invocations WHERE invocation_id=?",
            (principal.invocation_id,),
        ).fetchone()
        intended = (self.project_id, self.replica_id, address.runtime_id, encoded)
        if prior is not None:
            if tuple(prior) != intended:
                raise ValueError("Invocation identity is already bound differently")
            return
        db.execute(
            "INSERT INTO runtime_invocations VALUES (?, ?, ?, ?, ?, ?)",
            (principal.invocation_id, *intended, now()),
        )

    def saved_invocation_view(self, invocation_id: str) -> RuntimeReadView:
        """Recover exact persisted authority without saving or widening a principal."""
        invocation_id = _identifier(invocation_id, "invocation_id")
        with self.transaction() as database:
            row = database.execute(
                "SELECT project_id, replica_id, runtime_id, principal_json "
                "FROM runtime_invocations WHERE invocation_id=?",
                (invocation_id,),
            ).fetchone()
        if row is None:
            raise ValueError("Invocation principal is not saved")
        address = RuntimeAddress(row["project_id"], row["replica_id"], row["runtime_id"])
        principal = InvocationPrincipal.from_dict(_decode_body(row["principal_json"]))
        if principal.invocation_id != invocation_id:
            raise ValueError("Stored invocation principal identity mismatch")
        return self.for_invocation(address, principal)

    def for_invocation(
        self,
        address: RuntimeAddress,
        principal: InvocationPrincipal,
    ) -> RuntimeReadView:
        """Resolve saved authority; caller-supplied fields never expand that authority."""
        self._address(address)
        with self.transaction() as db:
            row = db.execute(
                "SELECT project_id, replica_id, runtime_id, principal_json "
                "FROM runtime_invocations WHERE invocation_id=?",
                (principal.invocation_id,),
            ).fetchone()
        if row is None:
            raise ValueError("Invocation principal is not saved")
        if (
            row["project_id"],
            row["replica_id"],
            row["runtime_id"],
        ) != (self.project_id, self.replica_id, address.runtime_id):
            raise ValueError("invocation is bound to a different runtime identity")
        saved = InvocationPrincipal.from_dict(_decode_body(row["principal_json"]))
        return RuntimeReadView(self, address, saved)

    def _address(self, address: RuntimeAddress) -> None:
        if not isinstance(address, RuntimeAddress):
            raise ValueError("A complete RuntimeAddress is required")
        if (address.project_id, address.replica_id) != (
            self.project_id,
            self.replica_id,
        ):
            raise ValueError("Runtime address identity mismatch")

    def _require_transaction_identity(self, db: sqlite3.Connection) -> None:
        if not isinstance(db, sqlite3.Connection) or not db.in_transaction:
            raise ValueError("An active RuntimeStore transaction is required")
        self._check_identity(db)

    def ensure_runtime_state_schema(self) -> None:
        """Install and verify the additive lazy-runtime state owned by this store."""
        statements = (
            "CREATE TABLE IF NOT EXISTS runtime_checkpoints("
            "runtime_id TEXT PRIMARY KEY, generation INTEGER NOT NULL, "
            "state_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS runtime_provider_work("
            "message_id TEXT PRIMARY KEY, runtime_id TEXT NOT NULL, state TEXT NOT NULL, "
            "body_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
            "CREATE INDEX IF NOT EXISTS runtime_provider_work_by_runtime_state "
            "ON runtime_provider_work(runtime_id, state, message_id)",
        )
        with self.transaction(write=True) as database:
            for statement in statements:
                database.execute(statement)
            checkpoint_columns = tuple(
                row["name"]
                for row in database.execute("PRAGMA table_info(runtime_checkpoints)")
            )
            work_columns = tuple(
                row["name"]
                for row in database.execute("PRAGMA table_info(runtime_provider_work)")
            )
            indexes = {
                row["name"]
                for row in database.execute("PRAGMA index_list(runtime_provider_work)")
            }
        if checkpoint_columns != ("runtime_id", "generation", "state_json", "updated_at"):
            raise ValueError("Runtime checkpoint schema is incomplete or incompatible")
        if (
            work_columns
            != (
                "message_id",
                "runtime_id",
                "state",
                "body_json",
                "created_at",
                "updated_at",
            )
            or "runtime_provider_work_by_runtime_state" not in indexes
        ):
            raise ValueError("Runtime provider-work schema is incomplete or incompatible")

    def ensure_projection_schema(self) -> None:
        """Install/backfill persisted projections once; marked stores take the cheap path."""
        if self._projection_schema_ready:
            return
        with self.transaction() as database:
            migration_table = database.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='runtime_schema_migrations'"
            ).fetchone()
            marker = (
                database.execute(
                    "SELECT version FROM runtime_schema_migrations WHERE name=?",
                    (_PROJECTION_SCHEMA_MIGRATION,),
                ).fetchone()
                if migration_table is not None
                else None
            )
        if marker is not None:
            if marker["version"] not in {"1", _PROJECTION_SCHEMA_VERSION}:
                raise ValueError("Runtime projection schema version is unsupported")
            if marker["version"] == _PROJECTION_SCHEMA_VERSION:
                self._projection_schema_ready = True
                return
        with self.transaction(write=True) as database:
            database.execute(_PROJECTION_SCHEMA[0])
            marker = database.execute(
                "SELECT version FROM runtime_schema_migrations WHERE name=?",
                (_PROJECTION_SCHEMA_MIGRATION,),
            ).fetchone()
            if marker is not None:
                if marker["version"] not in {"1", _PROJECTION_SCHEMA_VERSION}:
                    raise ValueError("Runtime projection schema version is unsupported")
            for statement in _PROJECTION_SCHEMA[1:]:
                database.execute(statement)
            expected_columns = {
                "runtime_schema_migrations": ("name", "version", "applied_at"),
                "runtime_projections": (
                    "projection_id",
                    "runtime_id",
                    "invocation_id",
                    "agent_id",
                    "work_ref",
                    "purpose",
                    "input_byte_budget",
                    "structural_revision",
                    "status",
                    "prompt_text",
                    "byte_count",
                    "digest",
                    "request_json",
                    "receipt_json",
                    "skill_evidence_json",
                    "unknown_surfaces_json",
                    "created_at",
                ),
                "runtime_projection_inputs": (
                    "projection_id",
                    "ordinal",
                    "source_project_id",
                    "source_replica_id",
                    "source_runtime_id",
                    "source_kind",
                    "source_id",
                    "revision",
                    "digest",
                    "boundary",
                    "use_name",
                    "selected",
                    "reason_code",
                    "reason_text",
                    "relevance",
                ),
                "runtime_projection_skills": (
                    "projection_id",
                    "ordinal",
                    "skill_id",
                    "declared",
                    "available",
                    "loaded",
                    "called",
                    "applied",
                    "outcome_observed",
                ),
                "runtime_context_supplements": (
                    "supplement_id",
                    "projection_id",
                    "invocation_id",
                    "use_name",
                    "requirement_set_digest",
                    "source_revisions_json",
                    "content_text",
                    "byte_count",
                    "digest",
                    "created_at",
                ),
                "runtime_read_grants": (
                    "grant_id",
                    "governing_runtime_id",
                    "target_runtime_id",
                    "owner_ref",
                    "operations_json",
                    "digest",
                    "created_at",
                ),
                "runtime_head_search": (
                    "record_id",
                    "runtime_id",
                    "head_sequence",
                    "revision",
                    "semantic_class",
                    "kind",
                ),
                "runtime_projection_contracts": (
                    "runtime_id",
                    "source_kind",
                    "source_id",
                    "revision",
                    "digest",
                    "content_text",
                    "created_at",
                ),
                "runtime_projection_contract_heads": (
                    "runtime_id",
                    "source_kind",
                    "source_id",
                    "revision",
                ),
            }
            for table, expected in expected_columns.items():
                observed = tuple(
                    row["name"] for row in database.execute(f"PRAGMA table_info({table})")
                )
                if observed != expected:
                    raise ValueError(f"{table} schema is incomplete or incompatible")
            observed_indexes = {
                row["name"]
                for row in database.execute("SELECT name FROM sqlite_master WHERE type='index'")
            }
            if not _PROJECTION_REQUIRED_INDEXES.issubset(observed_indexes):
                raise ValueError("Runtime projection indexes are incomplete")
            if marker is None:
                database.execute(
                    "INSERT INTO runtime_head_search "
                    "SELECT h.id, h.runtime_id, h.sequence, h.revision, h.semantic_class, "
                    "COALESCE(json_extract(r.body, '$.kind'), '') FROM runtime_heads h "
                    "JOIN runtime_records r ON r.id=h.id AND r.revision=h.revision "
                    "ON CONFLICT(record_id) DO UPDATE SET runtime_id=excluded.runtime_id, "
                    "head_sequence=excluded.head_sequence, revision=excluded.revision, "
                    "semantic_class=excluded.semantic_class, kind=excluded.kind "
                    "WHERE runtime_head_search.runtime_id!=excluded.runtime_id "
                    "OR runtime_head_search.head_sequence!=excluded.head_sequence "
                    "OR runtime_head_search.revision!=excluded.revision "
                    "OR runtime_head_search.semantic_class!=excluded.semantic_class "
                    "OR runtime_head_search.kind!=excluded.kind"
                )
                database.execute(
                    "INSERT INTO runtime_schema_migrations VALUES (?, ?, ?)",
                    (_PROJECTION_SCHEMA_MIGRATION, _PROJECTION_SCHEMA_VERSION, now()),
                )
            elif marker["version"] == "1":
                for projection in database.execute(
                    "SELECT projection_id, skill_evidence_json FROM runtime_projections"
                ).fetchall():
                    saved = _decode_body(
                        projection["skill_evidence_json"], "projection skill evidence"
                    )
                    if not isinstance(saved, list):
                        raise ValueError("Legacy projection skill evidence is invalid")
                    for ordinal, value in enumerate(saved):
                        skill = SkillEvidence.from_dict(value)
                        database.execute(
                            "INSERT INTO runtime_projection_skills VALUES "
                            "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                projection["projection_id"],
                                ordinal,
                                skill.skill_id,
                                skill.declared,
                                skill.available,
                                skill.loaded,
                                skill.called,
                                skill.applied,
                                skill.outcome_observed,
                            ),
                        )
                _projection_checkpoint("before-projection-schema-v2-marker")
                database.execute(
                    "UPDATE runtime_schema_migrations SET version=?, applied_at=? "
                    "WHERE name=? AND version='1'",
                    (_PROJECTION_SCHEMA_VERSION, now(), _PROJECTION_SCHEMA_MIGRATION),
                )
        self._projection_schema_ready = True

    def save_runtime_read_grant(
        self,
        governing: RuntimeAddress,
        target: RuntimeAddress,
        *,
        grant_id: str,
        owner_ref: str,
        operations: tuple[str, ...],
    ) -> None:
        """Persist one explicit owner-bound cross-runtime read authorization."""
        self.ensure_projection_schema()
        self._address(governing)
        self._address(target)
        grant_id = _identifier(grant_id, "grant_id")
        owner_ref = _reference(owner_ref, "owner_ref")
        allowed = frozenset({"get", "history", "relationships", "search", "supplement"})
        if (
            not isinstance(operations, tuple)
            or not operations
            or len(operations) != len(set(operations))
            or any(operation not in allowed for operation in operations)
        ):
            raise ValueError("operations must be a nonempty unique tuple of read operations")
        encoded = _canonical_json(sorted(operations), "read grant operations")
        preimage = _canonical_json(
            {
                "grant_id": grant_id,
                "governing": governing.as_dict(),
                "target": target.as_dict(),
                "owner_ref": owner_ref,
                "operations": sorted(operations),
            },
            "read grant",
        )
        digest = hashlib.sha256(preimage.encode("utf-8")).hexdigest()
        with self.transaction(write=True) as database:
            target_row = database.execute(
                "SELECT owner_json, state FROM runtime_entities WHERE runtime_id=?",
                (target.runtime_id,),
            ).fetchone()
            if target_row is None or target_row["state"] not in {"active", "dormant"}:
                raise ValueError("Read grant target is unavailable")
            owner = _decode_body(target_row["owner_json"], "runtime owner")
            if not isinstance(owner, dict) or owner.get("owner_ref") != owner_ref:
                raise ValueError("Read grant owner is not authoritative for target")
            prior = database.execute(
                "SELECT * FROM runtime_read_grants WHERE grant_id=? OR "
                "(governing_runtime_id=? AND target_runtime_id=? AND owner_ref=?)",
                (grant_id, governing.runtime_id, target.runtime_id, owner_ref),
            ).fetchone()
            if prior is not None:
                if prior["grant_id"] != grant_id or prior["digest"] != digest:
                    raise ValueError("Read grant identity was already used differently")
                return
            database.execute(
                "INSERT INTO runtime_read_grants VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    grant_id,
                    governing.runtime_id,
                    target.runtime_id,
                    owner_ref,
                    encoded,
                    digest,
                    now(),
                ),
            )

    def save_projection_contract_source(
        self,
        address: RuntimeAddress,
        source_kind: ProjectionSourceKind,
        source_id: str,
        content: str,
    ) -> AttributedInputPin:
        """Publish one exact owner-resolved method or manifest source revision."""
        self.ensure_projection_schema()
        self._address(address)
        if source_kind not in {ProjectionSourceKind.METHOD, ProjectionSourceKind.MANIFEST}:
            raise ValueError("Projection contract source must be method or manifest")
        source_id = _identifier(source_id, "source_id")
        if not isinstance(content, str) or not content:
            raise ValueError("Projection contract content must be nonempty text")
        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_JSON_BYTES:
            raise ValueError("Projection contract content exceeds the 256000-byte limit")
        digest = hashlib.sha256(encoded).hexdigest()
        with self.transaction(write=True) as database:
            head = database.execute(
                "SELECT h.revision, c.digest, c.content_text "
                "FROM runtime_projection_contract_heads h "
                "JOIN runtime_projection_contracts c ON c.runtime_id=h.runtime_id "
                "AND c.source_kind=h.source_kind AND c.source_id=h.source_id "
                "AND c.revision=h.revision WHERE h.runtime_id=? "
                "AND h.source_kind=? AND h.source_id=?",
                (address.runtime_id, source_kind.value, source_id),
            ).fetchone()
            if (
                head is not None
                and head["digest"] == digest
                and head["content_text"] == content
            ):
                return AttributedInputPin(
                    address, source_kind, source_id, head["revision"], digest
                )
            revision = 1 if head is None else head["revision"] + 1
            database.execute(
                "INSERT INTO runtime_projection_contracts VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    address.runtime_id,
                    source_kind.value,
                    source_id,
                    revision,
                    digest,
                    content,
                    now(),
                ),
            )
            database.execute(
                "INSERT INTO runtime_projection_contract_heads VALUES (?, ?, ?, ?) "
                "ON CONFLICT(runtime_id, source_kind, source_id) DO UPDATE SET "
                "revision=excluded.revision",
                (address.runtime_id, source_kind.value, source_id, revision),
            )
        return AttributedInputPin(address, source_kind, source_id, revision, digest)

    def load_runtime_state_in_transaction(
        self,
        db: sqlite3.Connection,
        address: RuntimeAddress,
        *,
        head_limit: int,
        pending_limit: int,
    ) -> dict[str, object]:
        """Load one bounded runtime snapshot without enumerating entities or history."""
        self._require_transaction_identity(db)
        self._address(address)
        head_limit = _page_limit(head_limit)
        pending_limit = _page_limit(pending_limit)
        heads = db.execute(
            "SELECT id, revision, scope, semantic_class, sequence "
            "FROM runtime_heads INDEXED BY runtime_heads_by_runtime "
            "WHERE runtime_id=? ORDER BY sequence, id LIMIT ?",
            (address.runtime_id, head_limit + 1),
        ).fetchall()
        mailbox = db.execute(
            "SELECT message_id, state, sequence FROM runtime_mailbox "
            "INDEXED BY runtime_mailbox_by_target_state "
            "WHERE target_runtime_id=? AND state IN ('pending', 'processing') "
            "ORDER BY sequence LIMIT ?",
            (address.runtime_id, pending_limit + 1),
        ).fetchall()
        visible_mailbox = mailbox[:pending_limit]
        remaining = max(0, pending_limit - len(visible_mailbox))
        provider_rows: Sequence[sqlite3.Row] = ()
        if len(mailbox) <= pending_limit:
            provider_rows = db.execute(
                "SELECT message_id, state FROM runtime_provider_work "
                "INDEXED BY runtime_provider_work_by_runtime_state "
                "WHERE runtime_id=? AND state='requires-provider' "
                "ORDER BY message_id LIMIT ?",
                (address.runtime_id, remaining + 1),
            ).fetchall()
        checkpoint = db.execute(
            "SELECT generation, state_json, updated_at FROM runtime_checkpoints "
            "WHERE runtime_id=?",
            (address.runtime_id,),
        ).fetchone()
        pending_complete = len(mailbox) <= pending_limit and len(provider_rows) <= remaining
        return {
            "heads": tuple(dict(row) for row in heads[:head_limit]),
            "heads_complete": len(heads) <= head_limit,
            "pending_work": tuple(
                {
                    "work_id": row["message_id"],
                    "kind": "message",
                    "state": row["state"],
                    "sequence": row["sequence"],
                }
                for row in visible_mailbox
            )
            + tuple(
                {
                    "work_id": row["message_id"],
                    "kind": "provider",
                    "state": row["state"],
                    "sequence": None,
                }
                for row in provider_rows[:remaining]
            ),
            "pending_complete": pending_complete,
            "checkpoint": (
                None
                if checkpoint is None
                else {
                    "generation": checkpoint["generation"],
                    "state": _decode_body(checkpoint["state_json"], "runtime checkpoint"),
                    "updated_at": checkpoint["updated_at"],
                }
            ),
        }

    def save_runtime_checkpoint(
        self,
        address: RuntimeAddress,
        state: Mapping[str, object],
    ) -> dict[str, object]:
        """Atomically replace one runtime's current resumable checkpoint."""
        self._address(address)
        encoded = _canonical_json(state, "runtime checkpoint")
        timestamp = now()
        with self.transaction(write=True) as database:
            row = database.execute(
                "SELECT generation FROM runtime_checkpoints WHERE runtime_id=?",
                (address.runtime_id,),
            ).fetchone()
            generation = 1 if row is None else row["generation"] + 1
            database.execute(
                "INSERT INTO runtime_checkpoints VALUES (?, ?, ?, ?) "
                "ON CONFLICT(runtime_id) DO UPDATE SET generation=excluded.generation, "
                "state_json=excluded.state_json, updated_at=excluded.updated_at",
                (address.runtime_id, generation, encoded, timestamp),
            )
        return {
            "generation": generation,
            "state": _decode_body(encoded, "runtime checkpoint"),
            "updated_at": timestamp,
        }

    def save_provider_work(
        self,
        address: RuntimeAddress,
        message_id: str,
        body: Mapping[str, object],
    ) -> dict[str, object]:
        """Durably stage provider-required work without invoking a provider."""
        with self.transaction(write=True) as database:
            return self.save_provider_work_in_transaction(database, address, message_id, body)

    def save_provider_work_in_transaction(
        self,
        database: sqlite3.Connection,
        address: RuntimeAddress,
        message_id: str,
        body: Mapping[str, object],
    ) -> dict[str, object]:
        """Stage work in the same transaction as its checked mailbox completion."""
        self._require_transaction_identity(database)
        self._address(address)
        message_id = _identifier(message_id, "message_id")
        encoded = _canonical_json(body, "provider-required work")
        timestamp = now()
        prior = database.execute(
            "SELECT * FROM runtime_provider_work WHERE message_id=?", (message_id,)
        ).fetchone()
        if prior is not None:
            if (
                prior["runtime_id"] != address.runtime_id
                or prior["state"] != "requires-provider"
                or prior["body_json"] != encoded
            ):
                raise ValueError("Provider work identity was already used differently")
            return {
                "message_id": prior["message_id"],
                "runtime_id": prior["runtime_id"],
                "state": prior["state"],
                "body": _decode_body(prior["body_json"], "provider work"),
                "created_at": prior["created_at"],
                "updated_at": prior["updated_at"],
            }
        database.execute(
            "INSERT INTO runtime_provider_work VALUES (?, ?, ?, ?, ?, ?)",
            (
                message_id,
                address.runtime_id,
                "requires-provider",
                encoded,
                timestamp,
                timestamp,
            ),
        )
        return {
            "message_id": message_id,
            "runtime_id": address.runtime_id,
            "state": "requires-provider",
            "body": _decode_body(encoded, "provider work"),
            "created_at": timestamp,
            "updated_at": timestamp,
        }

    def get_provider_work(self, message_id: str) -> dict[str, object] | None:
        """Resolve one exact provider-required work item for the invocation layer."""
        message_id = _identifier(message_id, "message_id")
        with self.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_provider_work WHERE message_id=?",
                (message_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "message_id": row["message_id"],
            "runtime_id": row["runtime_id"],
            "state": row["state"],
            "body": _decode_body(row["body_json"], "provider work"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def put_record_in_transaction(
        self, db: sqlite3.Connection, record: Mapping[str, object]
    ) -> dict[str, Any]:
        """CAS-publish one immutable revision without committing the transaction."""
        self._require_transaction_identity(db)
        value = validate_v2_record(record)
        required = {"expected_revision", "retry_key"}
        if not required.issubset(value):
            raise ValueError("record is missing required runtime write fields")
        record_id = _identifier(value["id"], "record id")
        runtime_id = _identifier(value["runtime_id"], "runtime_id")
        retry_key = _identifier(value["retry_key"], "retry_key")
        expected_revision = value["expected_revision"]
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        try:
            scope = RecordScope(value["scope"])
            semantic_class = SemanticClass(value["semantic_class"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid record scope or semantic class") from exc
        agent_id = _optional_identifier(value.get("agent_id"), "agent_id")
        invocation_id = _optional_identifier(value.get("invocation_id"), "invocation_id")
        owner_ref_value = value.get("owner_ref")
        owner_ref = (
            None if owner_ref_value is None else _reference(owner_ref_value, "owner_ref")
        )
        if scope is RecordScope.AGENT_SPECIFIC and agent_id is None:
            raise ValueError("agent-specific records require agent_id")
        if scope is RecordScope.INVOCATION_SPECIFIC and invocation_id is None:
            raise ValueError("invocation-specific records require invocation_id")
        body = _canonical_json(value["body"], "record body")
        provenance = _canonical_json(value["provenance"], "record provenance")
        applicability = _canonical_json(value["applicability"], "record applicability")
        uncertainty = _canonical_json(value["uncertainty"], "record uncertainty")
        corrections = _canonical_json(value["corrections"], "record corrections")
        legacy_value = value.get("legacy")
        legacy = (
            None if legacy_value is None else _canonical_json(legacy_value, "legacy metadata")
        )
        digest = hashlib.sha256(_canonical_json(value, "record").encode()).hexdigest()
        prior_retry = db.execute(
            "SELECT digest, result_json FROM runtime_retries WHERE retry_key=?", (retry_key,)
        ).fetchone()
        if prior_retry is not None:
            if prior_retry["digest"] != digest:
                raise ValueError("retry_key was already used for different content")
            result = _decode_body(prior_retry["result_json"], "stored retry result")
            if not isinstance(result, dict):
                raise ValueError("Stored retry result is invalid")
            return result
        head = db.execute(
            "SELECT revision, runtime_id, sequence FROM runtime_heads WHERE id=?", (record_id,)
        ).fetchone()
        current_revision = head["revision"] if head is not None else 0
        if current_revision != expected_revision:
            raise ValueError(f"Stale record revision: expected {current_revision}")
        if head is not None and head["runtime_id"] != runtime_id:
            raise ValueError("A record cannot be revised under another runtime")
        revision = current_revision + 1
        if "recorded_at" in value and not self._migration_owner:
            raise ValueError("recorded_at is assigned by RuntimeStore")
        recorded_at = value.get("recorded_at") if self._migration_owner else None
        if recorded_at is None:
            recorded_at = now()
        cursor = db.execute(
            "INSERT INTO runtime_records("
            "id, revision, runtime_id, scope, semantic_class, provenance, applicability, "
            "uncertainty, corrections, legacy, body, recorded_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record_id,
                revision,
                runtime_id,
                scope.value,
                semantic_class.value,
                provenance,
                applicability,
                uncertainty,
                corrections,
                legacy,
                body,
                recorded_at,
            ),
        )
        sequence = cursor.lastrowid
        if sequence is None:
            raise ValueError("Runtime record sequence was not assigned")
        db.execute(
            "INSERT INTO runtime_record_authority VALUES (?, ?, ?, ?, ?)",
            (record_id, revision, agent_id, invocation_id, owner_ref),
        )
        db.execute(
            "INSERT INTO runtime_heads VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, "
            "runtime_id=excluded.runtime_id, scope=excluded.scope, "
            "semantic_class=excluded.semantic_class",
            (
                record_id,
                revision,
                runtime_id,
                scope.value,
                semantic_class.value,
                sequence,
            ),
        )
        has_search = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_head_search'"
        ).fetchone()
        if has_search is not None:
            decoded_body = _decode_body(body)
            kind = decoded_body.get("kind", "") if isinstance(decoded_body, dict) else ""
            if not isinstance(kind, str):
                kind = ""
            db.execute(
                "INSERT INTO runtime_head_search VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(record_id) DO UPDATE SET runtime_id=excluded.runtime_id, "
                "revision=excluded.revision, semantic_class=excluded.semantic_class, "
                "kind=excluded.kind",
                (
                    record_id,
                    runtime_id,
                    head["sequence"] if head is not None else sequence,
                    revision,
                    semantic_class.value,
                    kind,
                ),
            )
        result = {
            "id": record_id,
            "revision": revision,
            "runtime_id": runtime_id,
            "scope": scope.value,
            "semantic_class": semantic_class.value,
            "provenance": _decode_body(provenance),
            "applicability": _decode_body(applicability),
            "uncertainty": _decode_body(uncertainty),
            "corrections": _decode_body(corrections),
            "body": _decode_body(body),
            "recorded_at": recorded_at,
        }
        if agent_id is not None:
            result["agent_id"] = agent_id
        if invocation_id is not None:
            result["invocation_id"] = invocation_id
        if owner_ref is not None:
            result["owner_ref"] = owner_ref
        if legacy is not None:
            result["legacy"] = _decode_body(legacy)
        encoded_result = _canonical_json(result, "record result")
        db.execute(
            "INSERT INTO runtime_retries VALUES (?, ?, ?)",
            (retry_key, digest, encoded_result),
        )
        return result

    def append_edge_in_transaction(
        self,
        db: sqlite3.Connection,
        *,
        runtime_id: str,
        source_ref: str,
        target_ref: str,
        kind: str,
        body: object,
    ) -> int:
        self._require_transaction_identity(db)
        cursor = db.execute(
            "INSERT INTO runtime_edges("
            "runtime_id, source_ref, target_ref, kind, body, recorded_at"
            ") VALUES (?, ?, ?, ?, ?, ?)",
            (
                _identifier(runtime_id, "runtime_id"),
                _reference(source_ref, "edge source"),
                _reference(target_ref, "edge target"),
                _identifier(kind, "edge kind"),
                _canonical_json(body, "edge body"),
                now(),
            ),
        )
        if cursor.lastrowid is None:
            raise ValueError("Runtime edge sequence was not assigned")
        return cursor.lastrowid

    def append_message_in_transaction(
        self,
        db: sqlite3.Connection,
        *,
        runtime_id: str,
        message_id: str,
        body: object,
    ) -> int:
        self._require_transaction_identity(db)
        cursor = db.execute(
            "INSERT INTO runtime_messages(runtime_id, message_id, body, recorded_at) "
            "VALUES (?, ?, ?, ?)",
            (
                _identifier(runtime_id, "runtime_id"),
                _identifier(message_id, "message_id"),
                _canonical_json(body, "message body"),
                now(),
            ),
        )
        if cursor.lastrowid is None:
            raise ValueError("Runtime message sequence was not assigned")
        return cursor.lastrowid


class RuntimeReadView:
    """Principal-filtered reads; this type exposes no administrative connection."""

    def __init__(
        self,
        store: RuntimeStore,
        address: RuntimeAddress,
        principal: InvocationPrincipal,
        *,
        governing_address: RuntimeAddress | None = None,
        allowed_operations: frozenset[str] | None = None,
    ) -> None:
        self._store = store
        self.address = address
        self.governing_address = governing_address or address
        self.principal = principal
        self._allowed_operations = allowed_operations

    def for_target(self, target: RuntimeAddress, operation: str) -> RuntimeReadView:
        """Resolve one stored grant without rebinding the governing invocation."""
        self._store.ensure_projection_schema()
        self._store._address(target)
        allowed = {"get", "history", "relationships", "search", "supplement"}
        if operation not in allowed:
            raise ValueError("Unknown retrieval operation")
        if target == self.governing_address:
            return self
        if self.address != self.governing_address:
            raise ValueError("Target reads cannot be chained into ambient authority")
        with self._store.transaction() as database:
            row = (
                database.execute(
                    "SELECT g.operations_json, g.owner_ref, e.owner_json, e.state, "
                    "COALESCE(s.tombstoned, 0) AS tombstoned "
                    "FROM runtime_read_grants AS g "
                    "JOIN runtime_entities AS e ON e.runtime_id=g.target_runtime_id "
                    "LEFT JOIN runtime_structure AS s ON s.child_runtime_id=e.runtime_id "
                    "WHERE g.governing_runtime_id=? AND g.target_runtime_id=? "
                    "AND g.owner_ref IN ("
                    + ",".join("?" for _ in self.principal.owner_refs)
                    + ")",
                    (
                        self.governing_address.runtime_id,
                        target.runtime_id,
                        *self.principal.owner_refs,
                    ),
                ).fetchone()
                if self.principal.owner_refs
                else None
            )
        if row is None:
            raise ValueError("No explicit cross-runtime read grant")
        operations = _decode_body(row["operations_json"], "read grant operations")
        owner = _decode_body(row["owner_json"], "runtime owner")
        if (
            not isinstance(operations, list)
            or operation not in operations
            or not isinstance(owner, dict)
            or owner.get("owner_ref") != row["owner_ref"]
            or row["state"] not in {"active", "dormant"}
            or bool(row["tombstoned"])
        ):
            raise ValueError("Cross-runtime read grant is not applicable")
        return RuntimeReadView(
            self._store,
            target,
            self.principal,
            governing_address=self.governing_address,
            allowed_operations=frozenset(operations),
        )

    def _require_operation(self, operation: str) -> None:
        if self._allowed_operations is not None and operation not in self._allowed_operations:
            raise ValueError("Cross-runtime read grant does not permit this operation")

    def _scope_sql(self, alias: str = "h") -> tuple[str, list[str]]:
        clauses: list[str] = []
        parameters: list[str] = []
        scopes = self.principal.permitted_scopes
        if RecordScope.PROJECT_COMMON in scopes:
            clauses.append(f"{alias}.scope=?")
            parameters.append(RecordScope.PROJECT_COMMON.value)
        if RecordScope.ENTITY_SPECIFIC in scopes:
            clauses.append(f"{alias}.scope=?")
            parameters.append(RecordScope.ENTITY_SPECIFIC.value)
        if RecordScope.AGENT_SPECIFIC in scopes and self.principal.agent_id is not None:
            clauses.append(f"({alias}.scope=? AND a.agent_id=?)")
            parameters.extend((RecordScope.AGENT_SPECIFIC.value, self.principal.agent_id))
        if RecordScope.INVOCATION_SPECIFIC in scopes:
            clauses.append(f"({alias}.scope=? AND a.invocation_id=?)")
            parameters.extend(
                (RecordScope.INVOCATION_SPECIFIC.value, self.principal.invocation_id)
            )
        if not clauses:
            return "0", []
        owner_refs = self.principal.owner_refs
        owner_clause = "a.owner_ref IS NULL"
        if owner_refs:
            owner_clause += f" OR a.owner_ref IN ({','.join('?' for _ in owner_refs)})"
            parameters.extend(owner_refs)
        return f"({' OR '.join(clauses)}) AND ({owner_clause})", parameters

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": row["id"],
            "revision": row["revision"],
            "runtime_id": row["runtime_id"],
            "scope": row["scope"],
            "semantic_class": row["semantic_class"],
            "provenance": _decode_body(row["provenance"]),
            "applicability": _decode_body(row["applicability"]),
            "uncertainty": _decode_body(row["uncertainty"]),
            "corrections": _decode_body(row["corrections"]),
            "body": _decode_body(row["body"]),
            "recorded_at": row["recorded_at"],
        }
        for key in ("agent_id", "invocation_id", "owner_ref"):
            if row[key] is not None:
                result[key] = row[key]
        if row["legacy"] is not None:
            result["legacy"] = _decode_body(row["legacy"])
        return result

    @staticmethod
    def _record_digest(record: Mapping[str, object]) -> str:
        encoded = _canonical_json(record, "record snapshot")
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def get_record_head(self, record_id: str) -> dict[str, Any] | None:
        self._require_operation("get")
        record_id = _identifier(record_id, "record id")
        scope_sql, scope_parameters = self._scope_sql()
        with self._store.transaction() as db:
            row = db.execute(
                "SELECT r.*, a.agent_id, a.invocation_id, a.owner_ref "
                "FROM runtime_heads h "
                "JOIN runtime_records r ON r.id=h.id AND r.revision=h.revision "
                "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
                f"WHERE h.id=? AND h.runtime_id=? AND {scope_sql}",
                (record_id, self.address.runtime_id, *scope_parameters),
            ).fetchone()
        return None if row is None else self._record(row)

    def page_records(self, cursor: str | None, limit: int, kind: str | None) -> RuntimePage:
        self._require_operation("search")
        after = decode_cursor(cursor)
        limit = _page_limit(limit)
        if kind is not None:
            kind = _identifier(kind, "record kind")
        scope_sql, scope_parameters = self._scope_sql()
        kind_sql = "" if kind is None else " AND json_extract(r.body, '$.kind')=?"
        parameters: list[object] = [
            self.address.runtime_id,
            after,
            *scope_parameters,
        ]
        if kind is not None:
            parameters.append(kind)
        parameters.append(limit + 1)
        with self._store.transaction() as db:
            rows = db.execute(
                "SELECT h.sequence AS page_sequence, r.*, "
                "a.agent_id, a.invocation_id, a.owner_ref "
                "FROM runtime_heads h "
                "JOIN runtime_records r ON r.id=h.id AND r.revision=h.revision "
                "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
                f"WHERE h.runtime_id=? AND h.sequence>? AND {scope_sql}{kind_sql} "
                "ORDER BY h.sequence, h.id LIMIT ?",
                parameters,
            ).fetchall()
        return _page(rows, limit, self._record, cursor_key="page_sequence")

    def _search_statement(
        self,
        field: str,
        value: str,
        after: int,
        limit: int,
        *,
        explain: bool = False,
    ) -> tuple[str, tuple[object, ...]]:
        """Build the single production exact-search statement and bound parameters."""
        if field not in {"record_id", "semantic_class", "kind"}:
            raise ValueError("Unsupported runtime search field")
        if not isinstance(value, str) or not value or len(value) > 160:
            raise ValueError("Invalid runtime search value")
        scope_sql, scope_parameters = self._scope_sql()
        if field == "record_id":
            predicate = "s.record_id=?"
            index = "sqlite_autoindex_runtime_head_search_1"
        elif field == "semantic_class":
            try:
                SemanticClass(value)
            except ValueError as exc:
                raise ValueError("Invalid semantic class search") from exc
            predicate = "s.semantic_class=?"
            index = "runtime_head_search_by_semantic"
        else:
            _identifier(value, "record kind")
            predicate = "s.kind=?"
            index = "runtime_head_search_by_kind"
        statement = (
            "SELECT s.head_sequence AS page_sequence, r.*, a.agent_id, "
            "a.invocation_id, a.owner_ref FROM runtime_head_search s INDEXED BY "
            f"{index} JOIN runtime_heads h ON h.id=s.record_id AND h.revision=s.revision "
            "JOIN runtime_records r ON r.id=s.record_id AND r.revision=s.revision "
            "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
            f"WHERE s.runtime_id=? AND {predicate} AND s.head_sequence>? AND {scope_sql} "
            "ORDER BY s.head_sequence, s.record_id LIMIT ?"
        )
        return (
            ("EXPLAIN QUERY PLAN " if explain else "") + statement,
            (
                self.address.runtime_id,
                value,
                after,
                *scope_parameters,
                limit + 1,
            ),
        )

    def search_records(
        self,
        field: str,
        value: str,
        cursor: str | None,
        limit: int,
    ) -> RuntimePage:
        """Search current heads through a closed exact-field indexed contract."""
        self._require_operation("search")
        self._store.ensure_projection_schema()
        after = decode_cursor(cursor)
        limit = _page_limit(limit)
        statement, parameters = self._search_statement(field, value, after, limit)
        with self._store.transaction() as database:
            rows = database.execute(statement, parameters).fetchall()
        return _page(rows, limit, self._record, cursor_key="page_sequence")

    def search_query_plan(self, field: str, value: str) -> tuple[str, ...]:
        """Expose SQLite's plan for the exact production statement used above."""
        self._require_operation("search")
        self._store.ensure_projection_schema()
        statement, parameters = self._search_statement(field, value, 0, 1, explain=True)
        with self._store.transaction() as database:
            rows = database.execute(statement, parameters).fetchall()
        return tuple(str(row[3]) for row in rows)

    def page_history(self, record_id: str, cursor: str | None, limit: int) -> RuntimePage:
        self._require_operation("history")
        record_id = _identifier(record_id, "record id")
        after = decode_cursor(cursor)
        limit = _page_limit(limit)
        scope_sql, scope_parameters = self._scope_sql(alias="r")
        with self._store.transaction() as db:
            rows = db.execute(
                "SELECT r.*, a.agent_id, a.invocation_id, a.owner_ref "
                "FROM runtime_records AS r INDEXED BY runtime_history_by_record "
                "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
                f"WHERE r.id=? AND r.runtime_id=? AND r.sequence>? AND {scope_sql} "
                "ORDER BY r.sequence LIMIT ?",
                (
                    record_id,
                    self.address.runtime_id,
                    after,
                    *scope_parameters,
                    limit + 1,
                ),
            ).fetchall()
        return _page(rows, limit, self._record)

    def page_edges(
        self, cursor: str | None, limit: int, kind: str | None = None
    ) -> RuntimePage:
        self._require_operation("relationships")
        after = decode_cursor(cursor)
        limit = _page_limit(limit)
        if kind is not None:
            kind = _identifier(kind, "edge kind")
        kind_sql = "" if kind is None else " AND kind=?"
        parameters: list[object] = [self.address.runtime_id, after]
        if kind is not None:
            parameters.append(kind)
        parameters.append(limit + 1)
        with self._store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM runtime_edges WHERE runtime_id=? AND sequence>?"
                f"{kind_sql} ORDER BY sequence LIMIT ?",
                parameters,
            ).fetchall()

        def decode(row: sqlite3.Row) -> dict[str, Any]:
            return {
                "sequence": row["sequence"],
                "runtime_id": row["runtime_id"],
                "source_ref": row["source_ref"],
                "target_ref": row["target_ref"],
                "kind": row["kind"],
                "body": _decode_body(row["body"]),
                "recorded_at": row["recorded_at"],
            }

        return _page(rows, limit, decode)

    def page_messages(self, cursor: str | None, limit: int) -> RuntimePage:
        after = decode_cursor(cursor)
        limit = _page_limit(limit)
        with self._store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM runtime_messages "
                "WHERE runtime_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (self.address.runtime_id, after, limit + 1),
            ).fetchall()

        def decode(row: sqlite3.Row) -> dict[str, Any]:
            return {
                "sequence": row["sequence"],
                "runtime_id": row["runtime_id"],
                "message_id": row["message_id"],
                "body": _decode_body(row["body"]),
                "recorded_at": row["recorded_at"],
            }

        return _page(rows, limit, decode)

    def _capture_projection_snapshot_in_transaction(
        self, database: sqlite3.Connection
    ) -> dict[str, Any]:
        """Capture candidate membership and its scoped high-water fences."""
        self._store._require_transaction_identity(database)
        scope_sql, scope_parameters = self._scope_sql()
        entity = database.execute(
            "SELECT e.entity_id, e.kind, e.owner_json, e.state, "
            "s.parent_runtime_id, s.revision AS structure_revision, "
            "COALESCE(s.tombstoned, 0) AS tombstoned "
            "FROM runtime_entities AS e LEFT JOIN runtime_structure AS s "
            "ON s.child_runtime_id=e.runtime_id WHERE e.runtime_id=?",
            (self.address.runtime_id,),
        ).fetchone()
        if (
            entity is None
            or entity["state"] not in {"active", "dormant"}
            or entity["tombstoned"]
        ):
            raise ValueError("Projection runtime is unavailable")
        structure_revision = entity["structure_revision"] or 0
        identity = {
            "entity_id": entity["entity_id"],
            "runtime_id": self.address.runtime_id,
            "kind": entity["kind"],
            "owner": _decode_body(entity["owner_json"], "runtime owner"),
            "parent_runtime_id": entity["parent_runtime_id"],
            "structure_revision": structure_revision,
        }
        source_byte_count = 0
        dynamic_candidate_count = 0

        def reserve_candidate() -> None:
            nonlocal dynamic_candidate_count
            if dynamic_candidate_count == _MAX_PROJECTION_CANDIDATES:
                raise ValueError(
                    "Projection dynamic candidate membership exceeds the "
                    f"{_MAX_PROJECTION_CANDIDATES}-item limit"
                )
            dynamic_candidate_count += 1

        def account_source(value: object) -> None:
            nonlocal source_byte_count
            candidate_bytes = len(
                _unbounded_canonical_bytes(value, "projection candidate source")
            )
            if source_byte_count + candidate_bytes > _MAX_PROJECTION_SOURCE_BYTES:
                raise ValueError(
                    "projection operation source-byte limit exceeded; "
                    "this per-operation limit does not reduce project capacity"
                )
            source_byte_count += candidate_bytes

        account_source(identity)
        rows: list[sqlite3.Row] = []
        records: list[dict[str, Any]] = []
        for row in database.execute(
            "SELECT h.sequence AS page_sequence, r.*, a.agent_id, a.invocation_id, "
            "a.owner_ref FROM runtime_heads h INDEXED BY runtime_heads_by_runtime "
            "JOIN runtime_records r ON r.id=h.id AND r.revision=h.revision "
            "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
            f"WHERE h.runtime_id=? AND {scope_sql} ORDER BY h.sequence, h.id LIMIT ?",
            (
                self.address.runtime_id,
                *scope_parameters,
                _MAX_PROJECTION_CANDIDATES + 1,
            ),
        ):
            reserve_candidate()
            record = self._record(row)
            account_source(record)
            rows.append(row)
            records.append(record)
        parent_rows: Sequence[sqlite3.Row] = ()
        parent_records: list[dict[str, Any]] = []
        parent_runtime_id = entity["parent_runtime_id"]
        parent_applicability: dict[str, Any] | None = None
        if parent_runtime_id is not None:
            parent_entity = database.execute(
                "SELECT e.entity_id, e.kind, e.owner_json, e.state, "
                "s.parent_runtime_id, s.revision AS structure_revision, "
                "COALESCE(s.tombstoned, 0) AS tombstoned, "
                "r.state AS registration_state "
                "FROM runtime_entities AS e LEFT JOIN runtime_structure AS s "
                "ON s.child_runtime_id=e.runtime_id "
                "LEFT JOIN runtime_registrations AS r ON r.runtime_id=e.runtime_id "
                "WHERE e.runtime_id=?",
                (parent_runtime_id,),
            ).fetchone()
            if parent_entity is None:
                parent_applicability = {
                    "runtime_id": parent_runtime_id,
                    "present": False,
                }
            else:
                parent_applicability = {
                    "runtime_id": parent_runtime_id,
                    "present": True,
                    "entity_id": parent_entity["entity_id"],
                    "kind": parent_entity["kind"],
                    "owner": _decode_body(parent_entity["owner_json"], "runtime owner"),
                    "state": parent_entity["state"],
                    "registration_state": parent_entity["registration_state"],
                    "parent_runtime_id": parent_entity["parent_runtime_id"],
                    "structure_revision": parent_entity["structure_revision"] or 0,
                    "tombstoned": bool(parent_entity["tombstoned"]),
                }
            parent_is_applicable = bool(
                parent_applicability is not None
                and parent_applicability.get("present")
                and parent_applicability.get("state") in {"active", "dormant"}
                and not parent_applicability.get("tombstoned")
                and (
                    (
                        parent_applicability.get("kind") == "project"
                        and parent_applicability.get("parent_runtime_id") is None
                    )
                    or parent_applicability.get("registration_state")
                    == RegistrationState.RUNTIME_REGISTERED.value
                )
            )
            if parent_is_applicable:
                applicable_rows: list[sqlite3.Row] = []
                for row in database.execute(
                    "SELECT h.sequence AS page_sequence, r.*, a.agent_id, a.invocation_id, "
                    "a.owner_ref FROM runtime_heads h INDEXED BY runtime_heads_by_runtime "
                    "JOIN runtime_records r ON r.id=h.id AND r.revision=h.revision "
                    "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
                    "WHERE h.runtime_id=? "
                    "AND json_extract(r.applicability, '$.projection.category')=? "
                    f"AND {scope_sql} "
                    "ORDER BY h.sequence, h.id LIMIT ?",
                    (
                        parent_runtime_id,
                        "identity-contract",
                        *scope_parameters,
                        _MAX_PROJECTION_CANDIDATES + 1,
                    ),
                ):
                    reserve_candidate()
                    record = self._record(row)
                    account_source(record)
                    applicable_rows.append(row)
                    parent_records.append(record)
                parent_rows = tuple(applicable_rows)
        messages: list[sqlite3.Row] = []
        for row in database.execute(
            "SELECT sequence, message_id, envelope_json, digest, state, updated_at "
            "FROM runtime_mailbox INDEXED BY runtime_mailbox_by_target_state "
            "WHERE target_runtime_id=? AND state IN ('pending', 'processing') "
            "ORDER BY sequence, message_id LIMIT ?",
            (self.address.runtime_id, _MAX_PROJECTION_CANDIDATES + 1),
        ):
            reserve_candidate()
            account_source(
                {
                    "sequence": row["sequence"],
                    "message_id": row["message_id"],
                    "envelope": _decode_body(row["envelope_json"], "message envelope"),
                    "state": row["state"],
                    "updated_at": row["updated_at"],
                }
            )
            messages.append(row)
        contracts: list[sqlite3.Row] = []
        for row in database.execute(
            "SELECT c.rowid AS source_sequence, c.source_kind, c.source_id, c.revision, "
            "c.digest, c.content_text FROM runtime_projection_contract_heads h "
            "JOIN runtime_projection_contracts c ON c.runtime_id=h.runtime_id "
            "AND c.source_kind=h.source_kind AND c.source_id=h.source_id "
            "AND c.revision=h.revision WHERE h.runtime_id=? "
            "ORDER BY c.source_kind, c.source_id",
            (self.address.runtime_id,),
        ):
            reserve_candidate()
            account_source(row["content_text"])
            contracts.append(row)

        def fence_digest(items: object, label: str) -> str:
            return _unbounded_digest(items, label)

        identity_digest = fence_digest(identity, "runtime identity")
        fences = [
            ProjectionSnapshotFence(
                ProjectionFenceKind.STRUCTURE,
                self.address,
                structure_revision,
                identity_digest,
            ),
            ProjectionSnapshotFence(
                ProjectionFenceKind.RECORDS,
                self.address,
                max((row["page_sequence"] for row in rows), default=0),
                fence_digest(
                    [
                        {
                            "id": record["id"],
                            "revision": record["revision"],
                            "digest": self._record_digest(record),
                        }
                        for record in records
                    ],
                    "projection record membership",
                ),
            ),
            ProjectionSnapshotFence(
                ProjectionFenceKind.MESSAGES,
                self.address,
                max((row["sequence"] for row in messages), default=0),
                fence_digest(
                    [
                        {
                            "sequence": row["sequence"],
                            "message_id": row["message_id"],
                            "envelope_json": row["envelope_json"],
                            "state": row["state"],
                            "updated_at": row["updated_at"],
                        }
                        for row in messages
                    ],
                    "projection message membership",
                ),
            ),
            ProjectionSnapshotFence(
                ProjectionFenceKind.CONTRACTS,
                self.address,
                max((row["source_sequence"] for row in contracts), default=0),
                fence_digest(
                    [
                        {
                            "source_kind": row["source_kind"],
                            "source_id": row["source_id"],
                            "revision": row["revision"],
                            "digest": row["digest"],
                        }
                        for row in contracts
                    ],
                    "projection contract membership",
                ),
            ),
        ]
        if parent_runtime_id is not None:
            parent_address = RuntimeAddress(
                self.address.project_id,
                self.address.replica_id,
                parent_runtime_id,
            )
            fences.append(
                ProjectionSnapshotFence(
                    ProjectionFenceKind.PARENT_CONTRACTS,
                    parent_address,
                    max((row["page_sequence"] for row in parent_rows), default=0),
                    fence_digest(
                        {
                            "applicability": parent_applicability,
                            "contracts": [
                                {
                                    "id": record["id"],
                                    "revision": record["revision"],
                                    "digest": self._record_digest(record),
                                }
                                for record in parent_records
                            ],
                        },
                        "projection parent contract membership",
                    ),
                )
            )
        return {
            "identity": identity,
            "identity_digest": identity_digest,
            "source_byte_count": source_byte_count,
            "records": tuple(records),
            "parent_records": tuple(parent_records),
            "messages": tuple(dict(row) for row in messages),
            "contracts": tuple(dict(row) for row in contracts),
            "fences": tuple(fences),
        }

    def capture_projection_snapshot(self) -> dict[str, Any]:
        """Capture filtered current inputs and exact parent applicability atomically."""
        if self.address != self.governing_address:
            raise ValueError("A target read view cannot govern a launch projection")
        self._store.ensure_projection_schema()
        with self._store.transaction() as database:
            return self._capture_projection_snapshot_in_transaction(database)

    def _snapshot_fences_are_current(
        self,
        database: sqlite3.Connection,
        fences: tuple[ProjectionSnapshotFence, ...],
    ) -> bool:
        if not fences:
            return False
        current = self._capture_projection_snapshot_in_transaction(database)["fences"]
        return fences == current

    def _pin_is_current(self, database: sqlite3.Connection, pin: AttributedInputPin) -> bool:
        if pin.source_kind is ProjectionSourceKind.STRUCTURE:
            row = database.execute(
                "SELECT e.entity_id, e.kind, e.owner_json, e.state, "
                "s.parent_runtime_id, s.revision AS structure_revision, "
                "COALESCE(s.tombstoned, 0) AS tombstoned "
                "FROM runtime_entities AS e LEFT JOIN runtime_structure AS s "
                "ON s.child_runtime_id=e.runtime_id WHERE e.runtime_id=?",
                (pin.source_runtime.runtime_id,),
            ).fetchone()
            if row is None:
                return False
            identity = {
                "entity_id": row["entity_id"],
                "runtime_id": pin.source_runtime.runtime_id,
                "kind": row["kind"],
                "owner": _decode_body(row["owner_json"], "runtime owner"),
                "parent_runtime_id": row["parent_runtime_id"],
                "structure_revision": row["structure_revision"] or 0,
            }
            digest = hashlib.sha256(
                _canonical_json(identity, "runtime identity").encode("utf-8")
            ).hexdigest()
            return pin.revision == identity["structure_revision"] and pin.digest == digest
        if pin.source_kind is ProjectionSourceKind.RECORD:
            row = database.execute(
                "SELECT r.*, a.agent_id, a.invocation_id, a.owner_ref "
                "FROM runtime_heads h JOIN runtime_records r "
                "ON r.id=h.id AND r.revision=h.revision "
                "JOIN runtime_record_authority a ON a.id=r.id AND a.revision=r.revision "
                "WHERE h.id=? AND h.runtime_id=?",
                (pin.source_id, pin.source_runtime.runtime_id),
            ).fetchone()
            if row is None:
                return False
            record = self._record(row)
            return pin.revision == row["revision"] and pin.digest == self._record_digest(record)
        if pin.source_kind is ProjectionSourceKind.MESSAGE:
            row = database.execute(
                "SELECT sequence, message_id, envelope_json, digest, state, updated_at "
                "FROM runtime_mailbox WHERE message_id=? AND target_runtime_id=?",
                (pin.source_id, pin.source_runtime.runtime_id),
            ).fetchone()
            if row is None or row["state"] not in {"pending", "processing"}:
                return False
            value = {
                "sequence": row["sequence"],
                "message_id": row["message_id"],
                "envelope": _decode_body(row["envelope_json"], "message envelope"),
                "state": row["state"],
                "updated_at": row["updated_at"],
            }
            digest = hashlib.sha256(
                _canonical_json(value, "message projection input").encode("utf-8")
            ).hexdigest()
            return pin.revision == row["sequence"] and pin.digest == digest
        if pin.source_kind in {
            ProjectionSourceKind.METHOD,
            ProjectionSourceKind.MANIFEST,
        }:
            row = database.execute(
                "SELECT c.revision, c.digest, c.content_text "
                "FROM runtime_projection_contract_heads h "
                "JOIN runtime_projection_contracts c ON c.runtime_id=h.runtime_id "
                "AND c.source_kind=h.source_kind AND c.source_id=h.source_id "
                "AND c.revision=h.revision WHERE h.runtime_id=? "
                "AND h.source_kind=? AND h.source_id=?",
                (
                    pin.source_runtime.runtime_id,
                    pin.source_kind.value,
                    pin.source_id,
                ),
            ).fetchone()
            return bool(
                row is not None
                and row["revision"] == pin.revision
                and row["digest"] == pin.digest
                and hashlib.sha256(row["content_text"].encode("utf-8")).hexdigest()
                == pin.digest
            )
        return False

    def _projection_receipt_in_transaction(
        self,
        database: sqlite3.Connection,
        row: sqlite3.Row,
    ) -> ProjectionReceipt:
        """Reconstruct one exact receipt from its bounded header and normalized rows."""
        input_rows = database.execute(
            "SELECT * FROM runtime_projection_inputs WHERE projection_id=? ORDER BY ordinal",
            (row["projection_id"],),
        ).fetchall()
        inputs: list[ProjectionInput] = []
        for ordinal, input_row in enumerate(input_rows):
            if input_row["ordinal"] != ordinal or input_row["selected"] not in {0, 1}:
                raise ValueError("Stored projection input rows are invalid")
            inputs.append(
                ProjectionInput(
                    pin=AttributedInputPin(
                        RuntimeAddress(
                            input_row["source_project_id"],
                            input_row["source_replica_id"],
                            input_row["source_runtime_id"],
                        ),
                        ProjectionSourceKind(input_row["source_kind"]),
                        input_row["source_id"],
                        input_row["revision"],
                        input_row["digest"],
                    ),
                    boundary=RequirementBoundary(input_row["boundary"]),
                    use_name=input_row["use_name"],
                    selected=bool(input_row["selected"]),
                    reason_code=input_row["reason_code"],
                    reason_text=input_row["reason_text"],
                    relevance=input_row["relevance"],
                )
            )
        skill_rows = database.execute(
            "SELECT * FROM runtime_projection_skills WHERE projection_id=? ORDER BY ordinal",
            (row["projection_id"],),
        ).fetchall()
        skills: list[SkillEvidence] = []
        for ordinal, skill_row in enumerate(skill_rows):
            if skill_row["ordinal"] != ordinal:
                raise ValueError("Stored projection skill rows are invalid")
            skills.append(
                SkillEvidence(
                    skill_id=skill_row["skill_id"],
                    declared=skill_row["declared"],
                    available=skill_row["available"],
                    loaded=skill_row["loaded"],
                    called=skill_row["called"],
                    applied=skill_row["applied"],
                    outcome_observed=skill_row["outcome_observed"],
                )
            )
        stored_skills = _decode_body(row["skill_evidence_json"], "projection skill evidence")
        unknown = _decode_body(row["unknown_surfaces_json"], "unknown surfaces")
        if not isinstance(unknown, list) or any(not isinstance(item, str) for item in unknown):
            raise ValueError("Stored projection receipt detail is invalid")
        header = _decode_body(row["receipt_json"], "projection receipt")
        if not isinstance(header, dict):
            raise ValueError("Stored projection receipt header is invalid")
        storage_schema = header.pop("storage_schema", None)
        input_count = header.pop("input_count", None)
        inputs_digest = header.pop("inputs_digest", None)
        if storage_schema is None:
            legacy = ProjectionReceipt.from_dict(header)
            if legacy.inputs != tuple(inputs):
                raise ValueError("Stored projection input rows do not match legacy receipt")
            if not isinstance(stored_skills, list):
                raise ValueError("Legacy projection skill evidence is invalid")
            legacy_skills = tuple(SkillEvidence.from_dict(item) for item in stored_skills)
            if (
                legacy.skill_evidence != legacy_skills
                or legacy_skills != tuple(skills)
                or legacy.unknown_surfaces != tuple(unknown)
            ):
                raise ValueError("Stored projection skill rows do not match legacy receipt")
        else:
            if (
                storage_schema != _COMPACT_RECEIPT_SCHEMA
                or type(input_count) is not int
                or input_count != len(inputs)
                or inputs_digest
                != _ordered_values_digest(
                    [item.as_dict() for item in inputs], "projection input digest"
                )
                or not isinstance(stored_skills, dict)
                or stored_skills.get("schema") != _NORMALIZED_SKILLS_SCHEMA
                or stored_skills.get("count") != len(skills)
                or stored_skills.get("digest")
                != _ordered_values_digest(
                    [item.as_dict() for item in skills], "projection skill digest"
                )
            ):
                raise ValueError("Stored projection normalized input rows are invalid")
        header.update(
            {
                "record_pins": [
                    {
                        "record_id": item.pin.source_id,
                        "revision": item.pin.revision,
                        "digest": item.pin.digest,
                    }
                    for item in inputs
                    if item.selected and item.pin.source_kind is ProjectionSourceKind.RECORD
                ],
                "inputs": [item.as_dict() for item in inputs],
                "skill_evidence": [item.as_dict() for item in skills],
                "unknown_surfaces": unknown,
            }
        )
        receipt = ProjectionReceipt.from_dict(header)
        request = _decode_body(row["request_json"], "projection request")
        if receipt.request is None:
            raise ValueError("Stored projection request is unavailable")
        saved_invocation = database.execute(
            "SELECT runtime_id, principal_json FROM runtime_invocations WHERE invocation_id=?",
            (row["invocation_id"],),
        ).fetchone()
        if saved_invocation is None or saved_invocation["runtime_id"] != row["runtime_id"]:
            raise ValueError("Stored projection invocation is unavailable")
        principal = InvocationPrincipal.from_dict(
            _decode_body(saved_invocation["principal_json"], "invocation principal")
        )
        expected_v2 = "projection:" + _projection_identity_digest(
            receipt.request,
            principal,
            receipt.status,
            receipt.digest,
            receipt.inputs,
            receipt.snapshot_fences,
            receipt.skill_evidence,
            receipt.unknown_surfaces,
        )
        expected_v1 = "projection:" + _legacy_projection_identity_digest(
            receipt.request,
            principal,
            receipt.status,
            receipt.digest,
            receipt.inputs,
            receipt.snapshot_fences,
        )
        if (
            receipt.projection_id != row["projection_id"]
            or receipt.runtime.runtime_id != row["runtime_id"]
            or receipt.invocation_id != row["invocation_id"]
            or receipt.agent_id != row["agent_id"]
            or receipt.work_ref != row["work_ref"]
            or receipt.input_byte_budget != row["input_byte_budget"]
            or receipt.structural_revision != row["structural_revision"]
            or receipt.status != row["status"]
            or receipt.byte_count != row["byte_count"]
            or receipt.digest != row["digest"]
            or receipt.request is None
            or receipt.request.as_dict() != request
            or receipt.runtime.project_id != self._store.project_id
            or receipt.runtime.replica_id != self._store.replica_id
            or receipt.created_at != row["created_at"]
            or receipt.projection_id not in {expected_v1, expected_v2}
        ):
            raise ValueError("Stored projection receipt header does not match its row")
        return receipt

    def persist_projection(
        self,
        request: ProjectionRequest,
        prompt: str,
        status: str,
        inputs: tuple[ProjectionInput, ...],
        snapshot_fences: tuple[ProjectionSnapshotFence, ...],
        skill_evidence: tuple[SkillEvidence, ...],
        unknown_surfaces: tuple[str, ...],
    ) -> BuiltProjection:
        """Revalidate pins and atomically publish exact immutable prompt bytes."""
        if self.address != self.governing_address:
            raise ValueError("A target read view cannot publish a projection")
        if request.runtime != self.address or request.agent_id != self.principal.agent_id:
            raise ValueError("Projection request does not match saved invocation authority")
        if status not in {"ready", "blocked"}:
            raise ValueError("Invalid projection status")
        if not isinstance(prompt, str):
            raise ValueError("Projection prompt must be text")
        if not isinstance(inputs, tuple) or any(
            not isinstance(item, ProjectionInput) for item in inputs
        ):
            raise ValueError("Projection inputs must be immutable values")
        if not isinstance(snapshot_fences, tuple) or any(
            not isinstance(item, ProjectionSnapshotFence) for item in snapshot_fences
        ):
            raise ValueError("Projection snapshot fences must be immutable values")
        self._store.ensure_projection_schema()
        prompt_bytes = prompt.encode("utf-8")
        digest = hashlib.sha256(prompt_bytes).hexdigest()
        request_json = _canonical_json(request.as_dict(), "projection request")
        projection_id = "projection:" + _projection_identity_digest(
            request,
            self.principal,
            status,
            digest,
            inputs,
            snapshot_fences,
            skill_evidence,
            unknown_surfaces,
        )
        legacy_projection_id = "projection:" + _legacy_projection_identity_digest(
            request,
            self.principal,
            status,
            digest,
            inputs,
            snapshot_fences,
        )
        created_at = now()
        structural_revision = next(
            (
                item.pin.revision
                for item in inputs
                if item.pin.source_kind is ProjectionSourceKind.STRUCTURE
                and item.pin.source_runtime == self.address
            ),
            0,
        )
        record_pins = tuple(
            RecordPin(item.pin.source_id, item.pin.revision, item.pin.digest)
            for item in inputs
            if item.selected and item.pin.source_kind is ProjectionSourceKind.RECORD
        )
        aggregate_boundary = (
            RequirementBoundary.LAUNCH_REQUIRED
            if any(item.boundary is RequirementBoundary.LAUNCH_REQUIRED for item in inputs)
            else RequirementBoundary.USE_REQUIRED
            if any(item.boundary is RequirementBoundary.USE_REQUIRED for item in inputs)
            else RequirementBoundary.OPTIONAL
        )
        receipt = ProjectionReceipt(
            projection_id=projection_id,
            runtime=self.address,
            purpose=request.purpose,
            boundary=aggregate_boundary,
            record_pins=record_pins,
            byte_count=len(prompt_bytes),
            digest=digest,
            invocation_id=self.principal.invocation_id,
            agent_id=self.principal.agent_id,
            work_ref=request.work_ref,
            input_byte_budget=request.input_byte_budget,
            structural_revision=structural_revision,
            status=status,
            request=request,
            inputs=inputs,
            snapshot_fences=snapshot_fences,
            skill_evidence=skill_evidence,
            unknown_surfaces=unknown_surfaces,
            created_at=created_at,
        )
        receipt_header = receipt.as_dict()
        receipt_header.update(
            record_pins=[],
            inputs=[],
            skill_evidence=[],
            storage_schema=_COMPACT_RECEIPT_SCHEMA,
            input_count=len(inputs),
            inputs_digest=_ordered_values_digest(
                [item.as_dict() for item in inputs], "projection input digest"
            ),
        )
        receipt_json = _canonical_json(receipt_header, "projection receipt header")
        skills_json = _canonical_json(
            {
                "schema": _NORMALIZED_SKILLS_SCHEMA,
                "count": len(skill_evidence),
                "digest": _ordered_values_digest(
                    [item.as_dict() for item in skill_evidence],
                    "projection skill digest",
                ),
            },
            "projection skill evidence descriptor",
        )
        unknown_json = _canonical_json(list(unknown_surfaces), "unknown surfaces")
        with self._store.transaction(write=True) as database:
            saved_invocation = database.execute(
                "SELECT runtime_id, principal_json FROM runtime_invocations "
                "WHERE invocation_id=?",
                (self.principal.invocation_id,),
            ).fetchone()
            if (
                saved_invocation is None
                or saved_invocation["runtime_id"] != self.address.runtime_id
                or saved_invocation["principal_json"]
                != _canonical_json(self.principal.as_dict(), "invocation principal")
            ):
                raise ValueError("Projection invocation is no longer bound")
            if any(
                not self._pin_is_current(database, item.pin) for item in inputs
            ) or not self._snapshot_fences_are_current(database, snapshot_fences):
                raise ValueError("Projection input changed before publication")
            prior = database.execute(
                "SELECT * "
                "FROM runtime_projections "
                "WHERE projection_id IN (?, ?) ORDER BY projection_id",
                (projection_id, legacy_projection_id),
            ).fetchall()
            if len(prior) > 1:
                raise ValueError("Projection identity has conflicting legacy and v2 aliases")
            if prior:
                prior_row = prior[0]
                prior_receipt = self._projection_receipt_in_transaction(database, prior_row)
                prior_content = prior_receipt.as_dict()
                intended_content = receipt.as_dict()
                prior_content.pop("created_at")
                intended_content.pop("created_at")
                prior_content.pop("projection_id")
                intended_content.pop("projection_id")
                if (
                    prior_row["prompt_text"] != prompt
                    or prior_row["digest"] != digest
                    or prior_row["request_json"] != request_json
                    or prior_content != intended_content
                ):
                    raise ValueError("Projection identity was already used differently")
                return BuiltProjection(prompt, prior_receipt)
            database.execute(
                "INSERT INTO runtime_projections VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    projection_id,
                    self.address.runtime_id,
                    self.principal.invocation_id,
                    self.principal.agent_id,
                    request.work_ref,
                    request.purpose,
                    request.input_byte_budget,
                    structural_revision,
                    status,
                    prompt,
                    len(prompt_bytes),
                    digest,
                    request_json,
                    receipt_json,
                    skills_json,
                    unknown_json,
                    created_at,
                ),
            )
            for ordinal, item in enumerate(inputs):
                pin = item.pin
                database.execute(
                    "INSERT INTO runtime_projection_inputs VALUES "
                    "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        projection_id,
                        ordinal,
                        pin.source_runtime.project_id,
                        pin.source_runtime.replica_id,
                        pin.source_runtime.runtime_id,
                        pin.source_kind.value,
                        pin.source_id,
                        pin.revision,
                        pin.digest,
                        item.boundary.value,
                        item.use_name,
                        int(item.selected),
                        item.reason_code,
                        item.reason_text,
                        item.relevance,
                    ),
                )
            for ordinal, skill in enumerate(skill_evidence):
                database.execute(
                    "INSERT INTO runtime_projection_skills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        projection_id,
                        ordinal,
                        skill.skill_id,
                        skill.declared,
                        skill.available,
                        skill.loaded,
                        skill.called,
                        skill.applied,
                        skill.outcome_observed,
                    ),
                )
            _projection_checkpoint("after-projection-inputs")
        return BuiltProjection(prompt, receipt)

    def get_projection(self, projection_id: str, digest: str | None = None) -> BuiltProjection:
        self._store.ensure_projection_schema()
        projection_id = _identifier(projection_id, "projection_id")
        if digest is not None and not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid projection digest")
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_projections WHERE projection_id=? AND invocation_id=?",
                (projection_id, self.principal.invocation_id),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown projection receipt")
            prompt = row["prompt_text"]
            prompt_bytes = prompt.encode("utf-8")
            observed = hashlib.sha256(prompt_bytes).hexdigest()
            if (
                observed != row["digest"]
                or len(prompt_bytes) != row["byte_count"]
                or (digest is not None and digest != observed)
            ):
                raise ValueError("Projection prompt digest mismatch")
            receipt = self._projection_receipt_in_transaction(database, row)
        return BuiltProjection(prompt, receipt)

    @contextmanager
    def guard_projection_launch(
        self,
        expected: BuiltProjection,
    ) -> Iterator[BuiltProjection]:
        """Freeze cooperative runtime writes from one exact validation through handoff."""
        if not isinstance(expected, BuiltProjection):
            raise ValueError("Runtime launch guard requires an exact built projection")
        self._store.ensure_projection_schema()
        with state_directory_lock(self._store.path.parent, write=False):
            with self._store.transaction() as database:
                row = database.execute(
                    "SELECT * FROM runtime_projections "
                    "WHERE projection_id=? AND invocation_id=?",
                    (
                        expected.receipt.projection_id,
                        self.principal.invocation_id,
                    ),
                ).fetchone()
                if row is None:
                    raise ValueError("Runtime launch projection is stale or unavailable")
                prompt = row["prompt_text"]
                prompt_bytes = prompt.encode("utf-8")
                if (
                    hashlib.sha256(prompt_bytes).hexdigest() != row["digest"]
                    or len(prompt_bytes) != row["byte_count"]
                    or row["digest"] != expected.receipt.digest
                ):
                    raise ValueError("Runtime launch projection is stale or corrupt")
                persisted = BuiltProjection(
                    prompt,
                    self._projection_receipt_in_transaction(database, row),
                )
                if (
                    persisted != expected
                    or not self._snapshot_fences_are_current(
                        database, persisted.receipt.snapshot_fences
                    )
                    or any(
                        not self._pin_is_current(database, item.pin)
                        for item in persisted.receipt.inputs
                    )
                ):
                    raise ValueError(
                        "Runtime launch projection is stale; build a fresh projection"
                    )
            yield persisted

    def projection_is_fresh(self, projection_id: str) -> bool:
        built = self.get_projection(projection_id)
        with self._store.transaction() as database:
            return self._snapshot_fences_are_current(
                database, built.receipt.snapshot_fences
            ) and all(self._pin_is_current(database, item.pin) for item in built.receipt.inputs)

    def projection_inputs(
        self,
        projection_id: str,
        cursor: str | None,
        limit: int,
        *,
        omitted_only: bool = False,
    ) -> RuntimePage:
        """Page exact normalized receipt inputs without a legacy row-count cap."""
        self._store.ensure_projection_schema()
        projection_id = _identifier(projection_id, "projection_id")
        after = decode_cursor(cursor)
        limit = _page_limit(limit)
        if type(omitted_only) is not bool:
            raise ValueError("omitted_only must be a boolean")
        selected_sql = " AND selected=0" if omitted_only else ""
        with self._store.transaction() as database:
            if (
                database.execute(
                    "SELECT 1 FROM runtime_projections "
                    "WHERE projection_id=? AND invocation_id=?",
                    (projection_id, self.principal.invocation_id),
                ).fetchone()
                is None
            ):
                raise ValueError("Unknown projection receipt")
            rows = database.execute(
                "SELECT * FROM runtime_projection_inputs "
                f"WHERE projection_id=? AND ordinal>=?{selected_sql} "
                "ORDER BY ordinal LIMIT ?",
                (projection_id, after, limit + 1),
            ).fetchall()
        visible = rows[:limit]
        items = tuple(
            ProjectionInput(
                pin=AttributedInputPin(
                    RuntimeAddress(
                        row["source_project_id"],
                        row["source_replica_id"],
                        row["source_runtime_id"],
                    ),
                    ProjectionSourceKind(row["source_kind"]),
                    row["source_id"],
                    row["revision"],
                    row["digest"],
                ),
                boundary=RequirementBoundary(row["boundary"]),
                use_name=row["use_name"],
                selected=bool(row["selected"]),
                reason_code=row["reason_code"],
                reason_text=row["reason_text"],
                relevance=row["relevance"],
            ).as_dict()
            for row in visible
        )
        has_more = len(rows) > limit
        return RuntimePage(
            items=items,
            next_cursor=(encode_cursor(visible[-1]["ordinal"] + 1) if has_more else None),
            complete=not has_more,
        )

    def latest_projection(self, invocation_id: str) -> BuiltProjection:
        self._store.ensure_projection_schema()
        invocation_id = _identifier(invocation_id, "invocation_id")
        if invocation_id != self.principal.invocation_id:
            raise ValueError("Invocation does not match the saved principal")
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT projection_id FROM runtime_projections "
                "WHERE invocation_id=? ORDER BY created_at DESC, projection_id DESC LIMIT 1",
                (invocation_id,),
            ).fetchone()
        if row is None:
            raise ValueError("Invocation has no projection")
        return self.get_projection(row["projection_id"])

    def read_attributed_record(self, pin: AttributedInputPin) -> dict[str, Any]:
        if pin.source_kind is not ProjectionSourceKind.RECORD:
            raise ValueError("Only record pins are retrievable as staged content")
        target_view = (
            self
            if pin.source_runtime == self.address
            else self.for_target(pin.source_runtime, "supplement")
        )
        record = target_view.get_record_head(pin.source_id)
        if (
            record is None
            or record["revision"] != pin.revision
            or self._record_digest(record) != pin.digest
        ):
            raise ValueError("Required staged source is stale")
        return record

    def persist_supplement(
        self,
        projection_id: str,
        use_name: str,
        requirement_set_digest: str,
        pins: tuple[AttributedInputPin, ...],
        content: str,
    ) -> SupplementReceipt:
        self._store.ensure_projection_schema()
        built = self.get_projection(projection_id)
        use_name = _identifier(use_name, "use_name")
        if not re.fullmatch(r"[a-f0-9]{64}", requirement_set_digest):
            raise ValueError("Invalid requirement set digest")
        expected = tuple(
            item.pin
            for item in built.receipt.inputs
            if item.boundary is RequirementBoundary.USE_REQUIRED
            and item.use_name == use_name
            and not item.selected
            and item.reason_code == "omitted-use-required-overflow"
        )
        if pins != expected or not pins:
            raise ValueError("Supplement pins do not match the exact pending requirement set")
        expected_digest = hashlib.sha256(
            _canonical_json(
                [pin.as_dict() for pin in expected], "supplement requirements"
            ).encode("utf-8")
        ).hexdigest()
        if expected_digest != requirement_set_digest:
            raise ValueError("Supplement requirement set digest mismatch")
        content_bytes = content.encode("utf-8")
        digest = hashlib.sha256(content_bytes).hexdigest()
        identity = _canonical_json(
            {
                "projection_id": projection_id,
                "invocation_id": self.principal.invocation_id,
                "use_name": use_name,
                "requirement_set_digest": requirement_set_digest,
                "digest": digest,
            },
            "supplement identity",
        )
        supplement_id = "supplement:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        created_at = now()
        receipt = SupplementReceipt(
            supplement_id,
            projection_id,
            self.principal.invocation_id,
            use_name,
            requirement_set_digest,
            pins,
            len(content_bytes),
            digest,
            created_at,
        )
        revisions_json = _canonical_json(
            [pin.as_dict() for pin in pins], "supplement source revisions"
        )
        with self._store.transaction(write=True) as database:
            if any(not self._pin_is_current(database, pin) for pin in pins):
                raise ValueError("Required staged source changed before supplement publication")
            prior = database.execute(
                "SELECT * FROM runtime_context_supplements WHERE supplement_id=? OR "
                "(invocation_id=? AND projection_id=? AND use_name=? "
                "AND requirement_set_digest=?)",
                (
                    supplement_id,
                    self.principal.invocation_id,
                    projection_id,
                    use_name,
                    requirement_set_digest,
                ),
            ).fetchone()
            if prior is not None:
                if prior["supplement_id"] != supplement_id or prior["digest"] != digest:
                    raise ValueError("Supplement identity was already used differently")
                return SupplementReceipt(
                    prior["supplement_id"],
                    prior["projection_id"],
                    prior["invocation_id"],
                    prior["use_name"],
                    prior["requirement_set_digest"],
                    tuple(
                        AttributedInputPin.from_dict(item)
                        for item in _decode_body(prior["source_revisions_json"])
                    ),
                    prior["byte_count"],
                    prior["digest"],
                    prior["created_at"],
                )
            database.execute(
                "INSERT INTO runtime_context_supplements VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    supplement_id,
                    projection_id,
                    self.principal.invocation_id,
                    use_name,
                    requirement_set_digest,
                    revisions_json,
                    content,
                    len(content_bytes),
                    digest,
                    created_at,
                ),
            )
            _projection_checkpoint("after-supplement")
        return receipt

    def get_supplement(
        self, supplement_id: str, digest: str | None = None
    ) -> SupplementReceipt:
        self._store.ensure_projection_schema()
        supplement_id = _identifier(supplement_id, "supplement_id")
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_context_supplements "
                "WHERE supplement_id=? AND invocation_id=?",
                (supplement_id, self.principal.invocation_id),
            ).fetchone()
        if row is None:
            raise ValueError("Unknown supplement receipt")
        observed = hashlib.sha256(row["content_text"].encode("utf-8")).hexdigest()
        if observed != row["digest"] or (digest is not None and digest != observed):
            raise ValueError("Supplement content digest mismatch")
        pins = _decode_body(row["source_revisions_json"])
        if not isinstance(pins, list):
            raise ValueError("Stored supplement source revisions are invalid")
        return SupplementReceipt(
            row["supplement_id"],
            row["projection_id"],
            row["invocation_id"],
            row["use_name"],
            row["requirement_set_digest"],
            tuple(AttributedInputPin.from_dict(pin) for pin in pins),
            row["byte_count"],
            row["digest"],
            row["created_at"],
        )

    def get_supplement_content(self, supplement_id: str, digest: str) -> str:
        """Return the exact immutable supplied bytes after receipt-bound verification."""
        receipt = self.get_supplement(supplement_id, digest)
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT content_text FROM runtime_context_supplements "
                "WHERE supplement_id=? AND invocation_id=?",
                (receipt.supplement_id, self.principal.invocation_id),
            ).fetchone()
        if row is None:
            raise ValueError("Unknown supplement receipt")
        content = row["content_text"]
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != receipt.digest:
            raise ValueError("Supplement content digest mismatch")
        return content

    def supplement_for_use(
        self,
        projection_id: str,
        use_name: str,
        requirement_set_digest: str,
    ) -> SupplementReceipt | None:
        self._store.ensure_projection_schema()
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT supplement_id FROM runtime_context_supplements "
                "WHERE invocation_id=? AND projection_id=? AND use_name=? "
                "AND requirement_set_digest=? "
                "ORDER BY created_at DESC, supplement_id DESC LIMIT 1",
                (
                    self.principal.invocation_id,
                    _identifier(projection_id, "projection_id"),
                    _identifier(use_name, "use_name"),
                    requirement_set_digest,
                ),
            ).fetchone()
        return None if row is None else self.get_supplement(row["supplement_id"])

    def pins_are_current(self, pins: tuple[AttributedInputPin, ...]) -> bool:
        with self._store.transaction() as database:
            return all(self._pin_is_current(database, pin) for pin in pins)

    def stale_named_use_requirements(
        self,
        projection_id: str,
        use_name: str,
    ) -> tuple[str, ...]:
        """Compare exact applicable named-use membership and pins in one snapshot."""
        projection_id = _identifier(projection_id, "projection_id")
        use_name = _identifier(use_name, "use_name")
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT * FROM runtime_projections WHERE projection_id=? AND invocation_id=?",
                (projection_id, self.principal.invocation_id),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown projection receipt")
            receipt = self._projection_receipt_in_transaction(database, row)
            expected = tuple(
                item.pin
                for item in receipt.inputs
                if item.boundary is RequirementBoundary.USE_REQUIRED
                and item.use_name == use_name
                and item.reason_code != "omitted-not-applicable"
            )
            snapshot = self._capture_projection_snapshot_in_transaction(database)
            current: list[AttributedInputPin] = []
            records = (*snapshot["records"], *snapshot["parent_records"])
            for record in records:
                policy = record.get("applicability", {}).get("projection", {})
                if (
                    policy.get("boundary") != RequirementBoundary.USE_REQUIRED.value
                    or policy.get("use_name") != use_name
                ):
                    continue
                work_refs = policy.get("work_refs", [])
                if work_refs and receipt.work_ref not in work_refs:
                    continue
                current.append(
                    AttributedInputPin(
                        RuntimeAddress(
                            self.address.project_id,
                            self.address.replica_id,
                            record["runtime_id"],
                        ),
                        ProjectionSourceKind.RECORD,
                        record["id"],
                        record["revision"],
                        self._record_digest(record),
                    )
                )

            def key(pin: AttributedInputPin) -> tuple[str, str]:
                return pin.source_runtime.runtime_id, pin.source_id

            expected_by_source = {key(pin): pin for pin in expected}
            current_by_source = {key(pin): pin for pin in current}
            sources = expected_by_source.keys() | current_by_source.keys()
            changed = {
                source[1]
                for source in sources
                if expected_by_source.get(source) != current_by_source.get(source)
            }
            return tuple(sorted(changed))


__all__ = ["RuntimePage", "RuntimeReadView", "RuntimeStore"]
