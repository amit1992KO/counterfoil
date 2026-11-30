"""Legacy v1 project primitives retained for compatibility and migration reads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .runtime_cutover import (
    CUTOVER_META_KEY,
    CUTOVER_META_VALUE,
    CUTOVER_RECEIPT_KEY,
    CUTOVER_RECEIPT_SCHEMA,
    digest_bytes,
    planned_target_from_legacy,
    target_evidence_from_plan,
    target_evidence_from_runtime,
    valid_target_evidence,
)
from .store import now

FIELDS = {
    "work": {"outcome": str, "acceptance": list},
    "evidence": {"source": str, "observed_at": str, "version": str},
    "claim": {
        "statement": str,
        "classification": str,
        "evidence": list,
        "warrant": str,
        "limits": list,
    },
    "inquiry": {
        "question": str,
        "alternatives": list,
        "discriminator": str,
        "stop_condition": str,
    },
    "change": {"previous": str, "current": str, "classification": str, "basis": list},
    "handoff": {"work_id": str, "next_action": str, "read_versions": dict, "omissions": list},
    "learning": {
        "lesson": str,
        "scope": str,
        "mechanism": str,
        "evidence": list,
        "counterexamples": list,
        "status": str,
    },
    "review": {"target": str, "verdict": str, "reviewer": str, "evidence": list},
    "reuse": {"learning_id": str, "work_id": str, "fit": str, "result": str, "evidence": list},
    "resource": {
        "connector": str,
        "operation": str,
        "lane": str,
        "observed_at": str,
        "outcome": str,
    },
}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
_RUNTIME_V2_TABLES = frozenset(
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
_RUNTIME_V2_INDEXES = frozenset(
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
_CUTOVER_META_KEYS = {
    "schema",
    "project_id",
    "replica_id",
    "legacy_writer",
    "migration_receipt",
}


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def validate_record(record: dict) -> None:
    if not isinstance(record, dict) or set(record) != {
        "id",
        "kind",
        "expected_revision",
        "write_key",
        "body",
        "links",
    }:
        raise ValueError(
            "Record requires id, kind, expected_revision, write_key, body and links"
        )
    for key in ("id", "write_key"):
        if not isinstance(record[key], str) or not IDENTIFIER.fullmatch(record[key]):
            raise ValueError(f"Invalid {key}")
    if type(record["expected_revision"]) is not int or record["expected_revision"] < 0:
        raise ValueError("expected_revision must be a nonnegative integer")
    kind, body = record["kind"], record["body"]
    if not isinstance(kind, str) or kind not in FIELDS or not isinstance(body, dict):
        raise ValueError("Unknown primitive kind or invalid body")
    for key, expected in FIELDS[kind].items():
        value = body.get(key)
        if not isinstance(value, expected) or (expected is str and not value.strip()):
            raise ValueError(f"{kind}.{key} must be a nonempty {expected.__name__}")
        if expected is list and (
            len(value) > 100 or any(not isinstance(v, str) or not v.strip() for v in value)
        ):
            raise ValueError(f"{kind}.{key} must contain up to 100 nonempty strings")
    choices = {
        "claim": (
            "classification",
            {"observed", "reported", "computed", "inferred", "hypothesis"},
        ),
        "change": (
            "classification",
            {"world", "visibility", "measurement", "interpretation", "unknown"},
        ),
        "learning": ("status", {"candidate", "promoted", "retired"}),
        "review": ("verdict", {"accepted", "accepted-with-gaps", "returned", "rejected"}),
    }
    if kind in choices:
        key, allowed = choices[kind]
        if body[key] not in allowed:
            raise ValueError(f"Invalid {kind}.{key}")
    if kind in {"claim", "review", "reuse", "learning"} and not body["evidence"]:
        raise ValueError(f"{kind} needs explicit evidence references")
    if kind == "learning" and body["status"] == "promoted" and not body.get("review_ref"):
        raise ValueError("A promoted learning requires its owning review_ref")
    if kind == "inquiry" and len(body["alternatives"]) < 2:
        raise ValueError("An inquiry must distinguish at least two alternatives")
    links = record["links"]
    if not isinstance(links, list) or len(links) > 100:
        raise ValueError("links must be a bounded list")
    for link in links:
        if not isinstance(link, dict) or set(link) != {"relation", "target"}:
            raise ValueError("Each link needs relation and target")
        if any(not isinstance(v, str) or not IDENTIFIER.fullmatch(v) for v in link.values()):
            raise ValueError("Invalid graph relation or target")
    if len(json.dumps(record, allow_nan=False).encode()) > 256_000:
        raise ValueError("Record exceeds the 256000-byte limit")


class PrimitiveStore:
    """Legacy v1 reader/writer; v2 writes belong only to ``RuntimeStore``."""

    def __init__(self, path: Path, project_id: str):
        self.path = path
        self.project_id = project_id

    @contextmanager
    def _connect(self, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        lock = nullcontext()
        if self.path.parent.name == "state" and self.path.parent.parent.name == ".counterfoil":
            from .project import state_directory_lock

            lock = state_directory_lock(self.path.parent, write=not readonly)
        with lock:
            if not readonly:
                self._refuse_after_v2_cutover()
            if self.path.is_symlink():
                raise ValueError("Symlink database refused")
            uri = self.path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
            connection = None
            try:
                connection = sqlite3.connect(uri, uri=True, timeout=10)
                connection.row_factory = sqlite3.Row
                with connection:
                    yield connection
            except sqlite3.DatabaseError as exc:
                raise ValueError(f"Primitive database unavailable or invalid: {exc}") from exc
            finally:
                if connection is not None:
                    connection.close()

    def _refuse_after_v2_cutover(self) -> None:
        if self.path.parent.name != "state" or self.path.parent.parent.name != ".counterfoil":
            return
        pending = self.path.parent / ".runtime-migration.json"
        if pending.exists() or pending.is_symlink():
            raise ValueError(
                "Runtime migration is incomplete; legacy writes are disabled until recovery"
            )
        if self.has_durable_v2_cutover():
            raise ValueError(
                "Runtime v2 cutover is durable; PrimitiveStore remains legacy read-only"
            )
        manifest_path = self.path.parent.parent / "project.json"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            return
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(
                "Project manifest is unreadable; legacy writes are disabled until recovery"
            ) from exc
        contract = manifest.get("runtime_contract") if isinstance(manifest, dict) else None
        if isinstance(contract, dict) and contract.get("schema") == "counterfoil-runtime-v2":
            raise ValueError(
                "PrimitiveStore is the legacy v1 contract; v2 writes require RuntimeStore"
            )

    def _legacy_cutover_evidence(
        self, runtime_id: str
    ) -> tuple[int, str, dict[str, dict[str, object]], tuple[str, ...]]:
        if self.path.is_symlink():
            raise ValueError("Symlink legacy database refused")
        expected = self.path.stat(follow_symlinks=False)
        if not stat.S_ISREG(expected.st_mode) or stat.S_IMODE(expected.st_mode) != 0o600:
            raise ValueError("Legacy database identity is invalid")
        before = self.path.read_bytes()
        connection = None
        try:
            connection = sqlite3.connect(
                self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=10
            )
            connection.row_factory = sqlite3.Row
            self._identity(connection)
            database_path = Path(connection.execute("PRAGMA database_list").fetchone()[2])
            opened = database_path.stat(follow_symlinks=False)
            if (expected.st_dev, expected.st_ino) != (opened.st_dev, opened.st_ino):
                raise ValueError("Legacy database identity changed")
            records, edges = planned_target_from_legacy(connection, runtime_id)
            target = target_evidence_from_plan(records, edges)
            retry_keys = tuple(record["retry_key"] for record in records)
        finally:
            if connection is not None:
                connection.close()
        after = self.path.read_bytes()
        current = self.path.stat(follow_symlinks=False)
        if (expected.st_dev, expected.st_ino) != (
            current.st_dev,
            current.st_ino,
        ) or before != after:
            raise ValueError("Legacy database bytes changed during cutover verification")
        return len(after), digest_bytes(after), target, retry_keys

    @staticmethod
    def _runtime_heads_cover_cutover(database: sqlite3.Connection, record_count: int) -> bool:
        migrated = [
            tuple(row)
            for row in database.execute(
                "SELECT sequence, id, revision, runtime_id "
                "FROM runtime_records WHERE sequence <= ? ORDER BY sequence",
                (record_count,),
            )
        ]
        expected: dict[str, tuple[int, str, int]] = {}
        for sequence, record_id, revision, runtime_id in migrated:
            first_sequence = expected.get(record_id, (0, "", sequence))[2]
            expected[record_id] = (revision, runtime_id, first_sequence)
        if not expected:
            return True
        placeholders = ",".join("?" for _ in expected)
        heads = [
            tuple(row)
            for row in database.execute(
                "SELECT id, revision, runtime_id, scope, semantic_class, sequence "
                f"FROM runtime_heads WHERE id IN ({placeholders}) ORDER BY id",
                tuple(sorted(expected)),
            )
        ]
        if [row[0] for row in heads] != sorted(expected):
            return False
        for record_id, revision, runtime_id, scope, semantic_class, sequence in heads:
            migrated_revision, migrated_runtime, first_sequence = expected[record_id]
            if (
                revision < migrated_revision
                or runtime_id != migrated_runtime
                or sequence != first_sequence
            ):
                return False
            record = database.execute(
                "SELECT runtime_id, scope, semantic_class FROM runtime_records "
                "WHERE id=? AND revision=?",
                (record_id, revision),
            ).fetchone()
            if record is None or tuple(record) != (runtime_id, scope, semantic_class):
                return False
        return True

    def has_durable_v2_cutover(self) -> bool:
        """Verify the exact durable v2 receipt while permitting later valid growth."""
        runtime = self.path.parent / "runtime-v2.db"
        if not runtime.exists() or runtime.is_symlink() or not runtime.is_file():
            return False
        connection = None
        try:
            expected = runtime.stat(follow_symlinks=False)
            if not stat.S_ISREG(expected.st_mode) or stat.S_IMODE(expected.st_mode) != 0o600:
                return False
            uri = runtime.absolute().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=10)
            metadata = dict(connection.execute("SELECT key, value FROM runtime_meta"))
            database_path = connection.execute("PRAGMA database_list").fetchone()[2]
            opened = Path(database_path).stat(follow_symlinks=False)
            current = runtime.stat(follow_symlinks=False)
            if (expected.st_dev, expected.st_ino) != (opened.st_dev, opened.st_ino) or (
                expected.st_dev,
                expected.st_ino,
            ) != (current.st_dev, current.st_ino):
                return False
            objects = {
                (row[0], row[1])
                for row in connection.execute(
                    "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index')"
                )
            }
            if not all(("table", name) in objects for name in _RUNTIME_V2_TABLES):
                return False
            if not all(("index", name) in objects for name in _RUNTIME_V2_INDEXES):
                return False
            receipt_raw = metadata.get("migration_receipt")
            if not isinstance(receipt_raw, str):
                return False
            receipt = json.loads(receipt_raw)
            receipt_fields = {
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
                or set(receipt) != receipt_fields
                or _canonical_json(receipt) != receipt_raw
                or receipt.get("schema") != CUTOVER_RECEIPT_SCHEMA
                or receipt.get("status") != "complete"
                or receipt.get("project_id") != self.project_id
                or receipt.get("replica_id") != metadata.get("replica_id")
                or receipt.get("runtime_id") != f"runtime:{metadata.get('replica_id')}"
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
            ):
                return False
            entities = [
                tuple(row)
                for row in connection.execute(
                    "SELECT runtime_id, entity_id, kind, owner_json, state, created_at "
                    "FROM runtime_entities ORDER BY runtime_id"
                )
            ]
            expected_entity = (
                receipt["runtime_id"],
                self.project_id,
                "project",
                json.dumps(
                    {"manifest": ".counterfoil/project.json"},
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                "active",
                receipt["entity_created_at"],
            )
            record_count = connection.execute(
                "SELECT COUNT(*) FROM runtime_records"
            ).fetchone()[0]
            edge_count = connection.execute("SELECT COUNT(*) FROM runtime_edges").fetchone()[0]
            retry_count = connection.execute("SELECT COUNT(*) FROM runtime_retries").fetchone()[
                0
            ]
            authority_count = connection.execute(
                "SELECT COUNT(*) FROM runtime_record_authority"
            ).fetchone()[0]
            legacy_bytes, legacy_digest, expected_target, retry_keys = (
                self._legacy_cutover_evidence(receipt["runtime_id"])
            )
            actual_target = target_evidence_from_runtime(
                connection,
                record_count=receipt["record_revisions"],
                edge_count=receipt["edge_count"],
                retry_keys=retry_keys,
            )
            heads_cover_cutover = self._runtime_heads_cover_cutover(
                connection, receipt["record_revisions"]
            )
        except (
            OSError,
            sqlite3.DatabaseError,
            json.JSONDecodeError,
            UnicodeError,
            ValueError,
        ):
            return False
        finally:
            if connection is not None:
                connection.close()
        return (
            metadata.get("schema") == "2"
            and metadata.get("project_id") == self.project_id
            and isinstance(metadata.get("replica_id"), str)
            and bool(IDENTIFIER.fullmatch(metadata["replica_id"]))
            and metadata.get(CUTOVER_META_KEY) == CUTOVER_META_VALUE
            and set(metadata) == _CUTOVER_META_KEYS
            and metadata.get(CUTOVER_RECEIPT_KEY) == receipt_raw
            and expected_entity in entities
            and receipt["legacy_database_bytes"] == legacy_bytes
            and receipt["legacy_database_digest"] == legacy_digest
            and receipt["target_evidence"] == expected_target
            and receipt["target_evidence"] == actual_target
            and heads_cover_cutover
            and record_count >= receipt["record_revisions"]
            and edge_count >= receipt["edge_count"]
            and retry_count >= receipt["record_revisions"]
            and authority_count >= receipt["record_revisions"]
        )

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        created = False
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            created = True
        except FileExistsError:
            pass
        if not created:
            self.validate()
            return
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS counterfoil_meta "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            prior = db.execute(
                "SELECT value FROM counterfoil_meta WHERE key='project_id'"
            ).fetchone()
            if prior and prior[0] != self.project_id:
                raise ValueError("Database belongs to another project")
            version = db.execute(
                "SELECT value FROM counterfoil_meta WHERE key='schema'"
            ).fetchone()
            if version and version[0] != "1":
                raise ValueError("Unsupported primitive database schema")
            db.executemany(
                "INSERT OR IGNORE INTO counterfoil_meta VALUES (?, ?)",
                [("project_id", self.project_id), ("schema", "1")],
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS records (id TEXT NOT NULL, "
                "revision INTEGER NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, "
                "links TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(id, revision))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS writes (write_key TEXT PRIMARY KEY, "
                "digest TEXT NOT NULL, result TEXT NOT NULL)"
            )

    def validate(self) -> None:
        with self._connect(readonly=True) as db:
            self._identity(db)

    def _identity(self, db: sqlite3.Connection) -> None:
        schemas = {
            "counterfoil_meta": [("key", "TEXT", 0, 1), ("value", "TEXT", 1, 0)],
            "records": [
                ("id", "TEXT", 1, 1),
                ("revision", "INTEGER", 1, 2),
                ("kind", "TEXT", 1, 0),
                ("body", "TEXT", 1, 0),
                ("links", "TEXT", 1, 0),
                ("created_at", "TEXT", 1, 0),
            ],
            "writes": [
                ("write_key", "TEXT", 0, 1),
                ("digest", "TEXT", 1, 0),
                ("result", "TEXT", 1, 0),
            ],
        }
        tables = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not set(schemas).issubset(tables):
            raise ValueError("Incomplete primitive database tables")
        for table, expected in schemas.items():
            actual = [
                (row["name"], row["type"].upper(), row["notnull"], row["pk"])
                for row in db.execute(f"PRAGMA table_info({table})")
            ]
            if actual != expected:
                raise ValueError(f"Invalid primitive database table schema: {table}")
        meta = dict(db.execute("SELECT key, value FROM counterfoil_meta"))
        if meta.get("project_id") != self.project_id:
            raise ValueError("Database project identity mismatch")
        if meta.get("schema") != "1":
            raise ValueError("Unsupported or missing primitive database schema")

    def put(self, record: dict) -> dict:
        if isinstance(record, dict) and any(
            field in record
            for field in ("runtime_id", "semantic_class", "applicability", "corrections")
        ):
            raise ValueError(
                "PrimitiveStore is the legacy v1 contract and refuses runtime v2 writes"
            )
        validate_record(record)
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._identity(db)
            prior = db.execute(
                "SELECT digest, result FROM writes WHERE write_key=?", (record["write_key"],)
            ).fetchone()
            if prior:
                if prior["digest"] != digest:
                    raise ValueError("write_key was already used for different content")
                return json.loads(prior["result"])
            previous = db.execute(
                "SELECT revision, kind FROM records WHERE id=? ORDER BY revision DESC LIMIT 1",
                (record["id"],),
            ).fetchone()
            revision = previous["revision"] if previous else 0
            if revision != record["expected_revision"]:
                raise ValueError(f"Stale record revision: expected {revision}")
            if previous and previous["kind"] != record["kind"]:
                raise ValueError("A primitive cannot change kind")
            for link in record["links"]:
                if not db.execute(
                    "SELECT 1 FROM records WHERE id=?", (link["target"],)
                ).fetchone():
                    raise ValueError(f"Unknown graph target: {link['target']}")
            result = {
                "id": record["id"],
                "revision": revision + 1,
                "kind": record["kind"],
                "body": record["body"],
                "links": record["links"],
                "created_at": now(),
            }
            db.execute(
                "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?)",
                (
                    result["id"],
                    result["revision"],
                    result["kind"],
                    json.dumps(result["body"]),
                    json.dumps(result["links"]),
                    result["created_at"],
                ),
            )
            db.execute(
                "INSERT INTO writes VALUES (?, ?, ?)",
                (record["write_key"], digest, json.dumps(result)),
            )
            return result

    def list_records(self, kind: str | None = None) -> list[dict]:
        if kind is not None and kind not in FIELDS:
            raise ValueError("Unknown primitive kind")
        with self._connect(readonly=True) as db:
            self._identity(db)
            rows = db.execute(
                "SELECT r.* FROM records r JOIN (SELECT id, MAX(revision) revision "
                "FROM records GROUP BY id) h ON r.id=h.id AND r.revision=h.revision "
                "WHERE (? IS NULL OR r.kind=?) ORDER BY r.created_at DESC LIMIT 501",
                (kind, kind),
            ).fetchall()
            if len(rows) > 500:
                raise ValueError("More than 500 records; select a narrower primitive kind")
            return [
                dict(
                    id=row["id"],
                    revision=row["revision"],
                    kind=row["kind"],
                    body=json.loads(row["body"]),
                    links=json.loads(row["links"]),
                    created_at=row["created_at"],
                )
                for row in rows
            ]

    def bounded_record_heads(
        self, *, ceiling: int = 2048, priority_ids: tuple[str, ...] = ()
    ) -> tuple[list[dict], bool]:
        """Read a bounded, revision-pinned head set in one SQLite snapshot.

        This is a projection reader. The legacy ``list_records`` whole-owner
        safeguard remains unchanged for its existing callers.
        """
        if not 1 <= ceiling <= 4096:
            raise ValueError("Invalid record enumeration ceiling")
        if len(priority_ids) > 100 or any(
            not isinstance(value, str) or IDENTIFIER.fullmatch(value) is None
            for value in priority_ids
        ):
            raise ValueError("Invalid prioritized record IDs")
        if not self.path.exists():
            return [], False
        with self._connect(readonly=True) as db:
            db.execute("BEGIN")
            self._identity(db)
            query = (
                "SELECT r.* FROM records r JOIN (SELECT id, MAX(revision) revision "
                "FROM records GROUP BY id) h ON r.id=h.id AND r.revision=h.revision "
            )
            prioritized = []
            for record_id in dict.fromkeys(priority_ids):
                row = db.execute(query + "WHERE r.id=?", (record_id,)).fetchone()
                if row is not None:
                    prioritized.append(row)
            overflow = False
            seen = {row["id"] for row in prioritized}
            result = []
            total_bytes = 0

            def add(row: sqlite3.Row) -> bool:
                nonlocal total_bytes
                size = len(row["body"].encode()) + len(row["links"].encode())
                if total_bytes + size > 16_000_000:
                    return False
                total_bytes += size
                if size > 256_000:
                    result.append(
                        {
                            "id": row["id"],
                            "revision": row["revision"],
                            "kind": row["kind"],
                            "body": None,
                            "links": None,
                            "created_at": row["created_at"],
                            "sha256": None,
                        }
                    )
                    return True
                result.append(
                    {
                        "id": row["id"],
                        "revision": row["revision"],
                        "kind": row["kind"],
                        "body": json.loads(row["body"]),
                        "links": json.loads(row["links"]),
                        "created_at": row["created_at"],
                        "sha256": hashlib.sha256(
                            (row["body"] + "\0" + row["links"]).encode()
                        ).hexdigest(),
                    }
                )
                return True

            for row in prioritized:
                if len(result) >= ceiling:
                    overflow = True
                    break
                if not add(row):
                    overflow = True
                    break
            if not overflow:
                # A global ORDER BY/LIMIT can spend the whole capture budget on
                # one primitive kind. Keep one lookahead head per kind and admit
                # them round-robin inside this same SQLite snapshot.
                active: deque[tuple[sqlite3.Row, sqlite3.Cursor]] = deque()

                def next_unseen(cursor: sqlite3.Cursor) -> sqlite3.Row | None:
                    row = cursor.fetchone()
                    while row is not None and row["id"] in seen:
                        row = cursor.fetchone()
                    return row

                for kind in sorted(FIELDS):
                    cursor = db.execute(
                        query + "WHERE r.kind=? ORDER BY r.id LIMIT ?",
                        (kind, ceiling + len(seen) + 1),
                    )
                    row = next_unseen(cursor)
                    if row is not None:
                        active.append((row, cursor))
                while active and len(result) < ceiling:
                    row, cursor = active.popleft()
                    seen.add(row["id"])
                    if not add(row):
                        overflow = True
                        break
                    following = next_unseen(cursor)
                    if following is not None:
                        active.append((following, cursor))
                if active:
                    overflow = True
            return result, overflow

    def record_head(self, record_id: str) -> dict | None:
        """Read one exact head for a directly declared dependency beyond a page ceiling."""
        if not isinstance(record_id, str) or IDENTIFIER.fullmatch(record_id) is None:
            raise ValueError("Invalid record ID")
        if not self.path.exists():
            return None
        with self._connect(readonly=True) as db:
            db.execute("BEGIN")
            self._identity(db)
            row = db.execute(
                "SELECT * FROM records WHERE id=? ORDER BY revision DESC LIMIT 1", (record_id,)
            ).fetchone()
            if row is None:
                return None
            raw = (row["body"] + "\0" + row["links"]).encode()
            if len(raw) > 256_000:
                return {
                    "id": row["id"],
                    "revision": row["revision"],
                    "kind": row["kind"],
                    "body": None,
                    "links": None,
                    "created_at": row["created_at"],
                    "sha256": None,
                }
            return {
                "id": row["id"],
                "revision": row["revision"],
                "kind": row["kind"],
                "body": json.loads(row["body"]),
                "links": json.loads(row["links"]),
                "created_at": row["created_at"],
                "sha256": hashlib.sha256(raw).hexdigest(),
            }

    def graph(self) -> dict:
        records = self.list_records()
        return {
            "nodes": [
                {"id": row["id"], "kind": row["kind"], "revision": row["revision"]}
                for row in records
            ],
            "edges": [
                {"source": row["id"], **link} for row in records for link in row["links"]
            ],
        }
