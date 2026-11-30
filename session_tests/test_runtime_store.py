from __future__ import annotations

import concurrent.futures
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.runtime_contracts import (
    InvocationPrincipal,
    RecordScope,
    RuntimeAddress,
    SemanticClass,
)
from counterfoil_session.runtime_store import RuntimeStore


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
            "provenance": ["fixture@1"],
            "applicability": {},
            "uncertainty": [],
            "corrections": [],
            "agent_id": agent_id,
            "invocation_id": invocation_id,
            "owner_ref": "owner:one",
            "body": {"kind": "note", "value": number},
        }

    def put(self, record: dict[str, object]) -> dict[str, object]:
        with self.store.transaction(write=True) as db:
            return self.store.put_record_in_transaction(db, record)

    def test_v2_policy_facts_are_required_and_round_trip_independently(self) -> None:
        record = self.record(1)
        record["applicability"] = {"entity_type": ["campaign"]}
        record["uncertainty"] = ["Observed once"]
        record["corrections"] = ["correction-1@1"]

        saved = self.put(record)

        self.assertEqual(saved["provenance"], ["fixture@1"])
        self.assertEqual(saved["applicability"], {"entity_type": ["campaign"]})
        self.assertEqual(saved["uncertainty"], ["Observed once"])
        self.assertEqual(saved["corrections"], ["correction-1@1"])
        missing = self.record(2)
        del missing["provenance"]
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.put(missing)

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

    def test_head_revision_between_pages_does_not_duplicate_or_starve_rows(self) -> None:
        with self.store.transaction(write=True) as db:
            for number in range(250):
                self.store.put_record_in_transaction(db, self.record(number))
        view = self.store.for_invocation(self.address, self.principal)
        first = view.page_records(cursor=None, limit=100, kind=None)

        for number in (0, 199):
            revised = self.record(
                number,
                expected_revision=1,
                retry_key=f"revise-after-page-{number}",
            )
            revised["body"] = {
                "kind": "note",
                "value": f"revised after first page {number}",
            }
            self.put(revised)

        second = view.page_records(cursor=first.next_cursor, limit=100, kind=None)
        self.assertEqual(
            [item["id"] for item in second.items],
            [f"record-{number:04d}" for number in range(100, 200)],
        )
        self.assertFalse(second.complete)
        third = view.page_records(cursor=second.next_cursor, limit=100, kind=None)
        self.assertEqual(
            [item["id"] for item in third.items],
            [f"record-{number:04d}" for number in range(200, 250)],
        )
        self.assertTrue(third.complete)
        self.assertIsNone(third.next_cursor)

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

    def test_actual_history_query_uses_record_index_before_analyze(self) -> None:
        with self.store.transaction(write=True) as db:
            for number in range(40):
                self.store.put_record_in_transaction(db, self.record(number))
                for revision in range(1, 5):
                    updated = self.record(
                        number,
                        expected_revision=revision,
                        retry_key=f"history-{number}-{revision}",
                    )
                    updated["body"] = {"kind": "note", "value": revision}
                    self.store.put_record_in_transaction(db, updated)
        with self.store.transaction() as db:
            self.assertIsNone(
                db.execute(
                    "SELECT name FROM sqlite_master WHERE name='sqlite_stat1'"
                ).fetchone()
            )

        statements: list[str] = []
        real_connect = sqlite3.connect

        def tracing_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection

        view = self.store.for_invocation(self.address, self.principal)
        with patch("counterfoil_session.runtime_store.sqlite3.connect", tracing_connect):
            view.page_history("record-0020", cursor=None, limit=100)
        production_query = next(
            statement
            for statement in statements
            if statement.startswith("SELECT r.*") and "runtime_records" in statement
        )
        with self.store.transaction() as db:
            plan = " ".join(
                str(row[3])
                for row in db.execute(f"EXPLAIN QUERY PLAN {production_query}").fetchall()
            )
        self.assertIn("runtime_history_by_record", plan)
        self.assertNotIn("runtime_history_by_runtime", plan)

    def test_concurrent_initialization_cannot_clobber_winner_writes(self) -> None:
        path = self.root / "concurrent-runtime-v2.db"
        winner = RuntimeStore(path, "project-one", "replica-one")
        loser = RuntimeStore(path, "project-one", "replica-two")
        real_link = os.link
        winner_published = threading.Event()
        release_winner = threading.Event()
        guard = threading.Lock()
        link_outcomes: list[str] = []

        def observed_link(source, target, *args, **kwargs):
            if Path(target) != path:
                return real_link(source, target, *args, **kwargs)
            try:
                result = real_link(source, target, *args, **kwargs)
            except FileExistsError:
                with guard:
                    link_outcomes.append("file-exists")
                raise
            with guard:
                link_outcomes.append("published")
            winner_published.set()
            if not release_winner.wait(timeout=5):
                raise RuntimeError("test did not release winning initializer")
            return result

        def initialize_winner_and_write() -> None:
            winner.initialize_empty_for_migration()
            with winner.transaction(write=True) as db:
                db.execute(
                    "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                    ("runtime-winner", "entity-winner", "test", "{}", "active", "now"),
                )

        with (
            patch("counterfoil_session.runtime_store.os.link", observed_link),
            concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool,
        ):
            winner_future = pool.submit(initialize_winner_and_write)
            self.assertTrue(winner_published.wait(timeout=5))
            loser_future = pool.submit(loser.initialize_empty_for_migration)
            release_winner.set()
            winner_future.result(timeout=5)
            with self.assertRaisesRegex(ValueError, "identity"):
                loser_future.result(timeout=5)

        self.assertEqual(link_outcomes, ["published", "file-exists"])
        with winner.transaction() as db:
            runtime_ids = {
                row[0] for row in db.execute("SELECT runtime_id FROM runtime_entities")
            }
        self.assertEqual(runtime_ids, {"runtime-winner"})

    def test_database_replacement_with_symlink_during_open_is_refused(self) -> None:
        replacement_path = self.root / "replacement-runtime-v2.db"
        replacement = RuntimeStore(replacement_path, "project-one", "replica-one")
        replacement.initialize_empty_for_migration()
        real_connect = sqlite3.connect
        replaced = False

        def replacing_connect(*args, **kwargs):
            nonlocal replaced
            if not replaced and str(args[0]).startswith(self.path.as_uri()):
                self.path.unlink()
                self.path.symlink_to(replacement_path)
                replaced = True
            return real_connect(*args, **kwargs)

        with patch("counterfoil_session.runtime_store.sqlite3.connect", replacing_connect):
            with self.assertRaisesRegex(ValueError, "changed|Symlink|regular file"):
                with self.store.transaction():
                    pass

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

    def test_journal_is_rechecked_after_waiting_for_the_shared_state_lock(self) -> None:
        import counterfoil_session.runtime_store as runtime_store_module

        real_lock = runtime_store_module.state_directory_lock
        waiting = threading.Event()
        release = threading.Event()

        @contextmanager
        def paused_lock(state: Path, *, write: bool = True):
            waiting.set()
            self.assertTrue(release.wait(5))
            with real_lock(state, write=write):
                yield

        def open_transaction() -> None:
            with self.store.transaction():
                pass

        with (
            patch.object(runtime_store_module, "state_directory_lock", paused_lock),
            concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool,
        ):
            opened = pool.submit(open_transaction)
            self.assertTrue(waiting.wait(5))
            (self.root / ".runtime-migration.json").write_text("{}")
            release.set()
            with self.assertRaisesRegex(ValueError, "migration"):
                opened.result(timeout=5)

    def test_broken_journal_symlink_also_fails_closed(self) -> None:
        (self.root / ".runtime-migration.json").symlink_to(
            self.root / "missing-runtime-migration-journal.json"
        )

        with self.assertRaisesRegex(ValueError, "migration"):
            with self.store.transaction():
                pass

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
