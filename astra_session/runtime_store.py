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
    InvocationPrincipal,
    RecordScope,
    RuntimeAddress,
    SemanticClass,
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

    def _refuse_pending_migration(self) -> None:
        journal = self.path.parent / ".runtime-migration.json"
        if (journal.exists() or journal.is_symlink()) and not self._migration_owner:
            raise ValueError(
                "Runtime migration is incomplete; rerun astra runtime migrate --apply "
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
        if len(mailbox) <= pending_limit and remaining:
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
        self._address(address)
        message_id = _identifier(message_id, "message_id")
        encoded = _canonical_json(body, "provider-required work")
        timestamp = now()
        with self.transaction(write=True) as database:
            prior = database.execute(
                "SELECT * FROM runtime_provider_work WHERE message_id=?",
                (message_id,),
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
            "SELECT revision, runtime_id FROM runtime_heads WHERE id=?", (record_id,)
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
    ) -> None:
        self._store = store
        self.address = address
        self.principal = principal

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

    def get_record_head(self, record_id: str) -> dict[str, Any] | None:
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

    def page_history(self, record_id: str, cursor: str | None, limit: int) -> RuntimePage:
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


__all__ = ["RuntimePage", "RuntimeReadView", "RuntimeStore"]
