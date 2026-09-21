from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from astra_session.runtime_contracts import (
    InvocationPrincipal,
    RecordScope,
    RuntimeAddress,
    SemanticClass,
)
from astra_session.runtime_store import RuntimeStore


class RuntimeStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "runtime-v2.db"
        self.store = RuntimeStore(
            self.path,
            project_id="project-one",
            replica_id="replica-one",
        )
        self.store.initialize_empty_for_migration()
        self.address = RuntimeAddress("project-one", "replica-one", "runtime-one")
        self.principal = InvocationPrincipal(
            agent_id="agent-one",
            invocation_id="invocation-one",
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one",),
        )
        with self.store.transaction(write=True) as db:
            self.store.save_invocation_in_transaction(db, self.address, self.principal)

    def record(
        self,
        number: int,
        *,
        expected_revision: int = 0,
        retry_key: str | None = None,
        scope: RecordScope = RecordScope.ENTITY_SPECIFIC,
        agent_id: str | None = None,
        invocation_id: str | None = None,
    ) -> dict[str, object]:
        return {
            "id": f"record-{number:04d}",
            "runtime_id": self.address.runtime_id,
            "expected_revision": expected_revision,
            "retry_key": retry_key or f"retry-{number}-{expected_revision}",
            "scope": scope.value,
            "semantic_class": SemanticClass.INFORMATION.value,
            "agent_id": agent_id,
            "invocation_id": invocation_id,
            "owner_ref": "owner:one",
            "body": {"kind": "note", "value": number},
        }

    def put(self, record: dict[str, object]) -> dict[str, object]:
        with self.store.transaction(write=True) as db:
            return self.store.put_record_in_transaction(db, record)

    def test_exact_head_immutable_history_and_retry_content_conflict(self) -> None:
        first = self.put(self.record(1))
        second_input = self.record(1, expected_revision=1, retry_key="retry-second")
        second_input["body"] = {"kind": "note", "value": "revised"}
        second = self.put(second_input)
        view = self.store.for_invocation(self.address, self.principal)

        self.assertEqual(view.get_record_head("record-0001"), second)
        history = view.page_history("record-0001", cursor=None, limit=100)
        self.assertEqual([item["revision"] for item in history.items], [1, 2])
        self.assertEqual(history.items[0], first)

        self.assertEqual(self.put(second_input), second)
        conflicting = dict(second_input)
        conflicting["body"] = {"kind": "note", "value": "different"}
        with self.assertRaisesRegex(ValueError, "retry_key"):
            self.put(conflicting)

        first_with_extension = self.record(2, retry_key="retry-extension")
        first_with_extension["provenance"] = ["source@1"]
        self.put(first_with_extension)
        changed_extension = dict(first_with_extension)
        changed_extension["provenance"] = ["source@2"]
        with self.assertRaisesRegex(ValueError, "retry_key"):
            self.put(changed_extension)

    def test_stable_cursor_pages_and_more_than_five_hundred_heads(self) -> None:
        with self.store.transaction(write=True) as db:
            for number in range(650):
                self.store.put_record_in_transaction(db, self.record(number))

        view = self.store.for_invocation(self.address, self.principal)
        first = view.page_records(cursor=None, limit=100, kind=None)
        second = view.page_records(cursor=first.next_cursor, limit=100, kind=None)
        self.assertEqual(len(first.items), 100)
        self.assertIsNotNone(first.next_cursor)
        self.assertEqual(first.items[0]["id"], "record-0000")
        self.assertEqual(second.items[0]["id"], "record-0100")

        seen = list(first.items)
        page = second
        while True:
            seen.extend(page.items)
            if page.next_cursor is None:
                break
            page = view.page_records(cursor=page.next_cursor, limit=100, kind=None)
        self.assertEqual(len(seen), 650)
        self.assertEqual(len({item["id"] for item in seen}), 650)

    def test_saved_invocation_principal_cannot_be_broadened_by_caller(self) -> None:
        self.put(
            self.record(
                1,
                scope=RecordScope.AGENT_SPECIFIC,
                agent_id="agent-one",
            )
        )
        self.put(
            self.record(
                2,
                scope=RecordScope.AGENT_SPECIFIC,
                agent_id="agent-two",
            )
        )
        supplied = InvocationPrincipal(
            agent_id="agent-two",
            invocation_id=self.principal.invocation_id,
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one", "owner:two"),
        )
        view = self.store.for_invocation(self.address, supplied)
        self.assertEqual(
            [item["id"] for item in view.page_records(None, 100, None).items],
            ["record-0001"],
        )

    def test_transaction_rolls_back_all_helper_writes(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with self.store.transaction(write=True) as db:
                self.store.put_record_in_transaction(db, self.record(1))
                raise RuntimeError("rollback")
        view = self.store.for_invocation(self.address, self.principal)
        self.assertIsNone(view.get_record_head("record-0001"))

    def test_wrong_store_or_runtime_identity_refuses_before_read_or_write(self) -> None:
        with self.assertRaisesRegex(ValueError, "write must be a boolean"):
            with self.store.transaction(write=1):  # type: ignore[arg-type]
                pass
        wrong_store = RuntimeStore(self.path, "project-two", "replica-one")
        with self.assertRaisesRegex(ValueError, "identity"):
            with wrong_store.transaction():
                pass
        wrong_address = RuntimeAddress("project-one", "replica-one", "runtime-two")
        with self.assertRaisesRegex(ValueError, "invocation.*runtime"):
            self.store.for_invocation(wrong_address, self.principal)

        other = RuntimeStore(self.root / "other.db", "project-one", "replica-two")
        other.initialize_empty_for_migration()
        with other.transaction(write=True) as foreign_db:
            with self.assertRaisesRegex(ValueError, "identity"):
                self.store.put_record_in_transaction(foreign_db, self.record(3))

        self.put(self.record(4))
        moved = self.record(4, expected_revision=1, retry_key="move-record")
        moved["runtime_id"] = "runtime-two"
        with self.assertRaisesRegex(ValueError, "another runtime"):
            self.put(moved)

    def test_pages_are_bounded_and_edges_and_messages_are_runtime_scoped(self) -> None:
        with self.store.transaction(write=True) as db:
            for number in range(3):
                self.store.append_edge_in_transaction(
                    db,
                    runtime_id="runtime-one",
                    source_ref="record-0001",
                    target_ref=f"record-{number + 2:04d}",
                    kind="related",
                    body={"distance": number + 1},
                )
                self.store.append_message_in_transaction(
                    db,
                    runtime_id="runtime-one",
                    message_id=f"message-{number}",
                    body={"state": "pending", "number": number},
                )
        view = self.store.for_invocation(self.address, self.principal)
        edges = view.page_edges(cursor=None, limit=2, kind="related")
        messages = view.page_messages(cursor=None, limit=2)
        self.assertEqual(len(edges.items), 2)
        self.assertFalse(edges.complete)
        self.assertEqual(len(messages.items), 2)
        self.assertFalse(messages.complete)
        with self.assertRaisesRegex(ValueError, "limit"):
            view.page_edges(cursor=None, limit=10_001, kind=None)

    def test_named_indexes_cover_head_history_runtime_and_scope_queries(self) -> None:
        self.put(self.record(1))
        with self.store.transaction() as db:
            plans = {
                "head": db.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM runtime_heads "
                    "WHERE id=? AND runtime_id=?",
                    ("record-0001", "runtime-one"),
                ).fetchall(),
                "history": db.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM runtime_records "
                    "WHERE id=? AND sequence>? ORDER BY sequence LIMIT ?",
                    ("record-0001", 0, 100),
                ).fetchall(),
                "runtime": db.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM runtime_heads "
                    "WHERE runtime_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                    ("runtime-one", 0, 100),
                ).fetchall(),
                "scope": db.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM runtime_heads "
                    "WHERE runtime_id=? AND scope=? AND sequence>? "
                    "ORDER BY sequence LIMIT ?",
                    ("runtime-one", "entity-specific", 0, 100),
                ).fetchall(),
            }
        details = {name: " ".join(str(row[3]) for row in rows) for name, rows in plans.items()}
        self.assertIn("runtime_history_by_record", details["history"])
        self.assertIn("runtime_heads_by_runtime", details["runtime"])
        self.assertIn("runtime_heads_by_scope", details["scope"])
        self.assertNotIn("SCAN runtime_records", details["history"])
        self.assertNotIn("SCAN runtime_heads", details["runtime"])

    def test_store_is_explicitly_initialized_and_does_not_touch_legacy_database(self) -> None:
        absent = RuntimeStore(self.root / "absent.db", "project-one", "replica-one")
        with self.assertRaisesRegex(ValueError, "explicit migration"):
            with absent.transaction():
                pass
        self.assertFalse(absent.path.exists())

        legacy = self.root / "work.db"
        legacy.write_bytes(b"legacy bytes")
        before = legacy.read_bytes()
        self.store.initialize_empty_for_migration()
        self.assertEqual(legacy.read_bytes(), before)
        with closing(sqlite3.connect(self.path)) as db:
            metadata = dict(db.execute("SELECT key, value FROM runtime_meta"))
        self.assertEqual(metadata["schema"], "2")
        self.assertEqual(metadata["project_id"], "project-one")
        self.assertEqual(metadata["replica_id"], "replica-one")

    def test_database_schema_rejects_silent_identity_repair(self) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE runtime_meta SET value='other' WHERE key='replica_id'")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "identity"):
            self.store.initialize_empty_for_migration()
        self.assertEqual(self.path.read_bytes(), before)

    def test_body_storage_is_canonical_json(self) -> None:
        self.put(self.record(1))
        with self.store.transaction() as db:
            stored = db.execute(
                "SELECT body FROM runtime_records WHERE id='record-0001'"
            ).fetchone()[0]
        self.assertEqual(
            stored,
            json.dumps({"kind": "note", "value": 1}, separators=(",", ":"), sort_keys=True),
        )


if __name__ == "__main__":
    unittest.main()
