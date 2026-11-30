from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from counterfoil_session.primitives import PrimitiveStore


class PrimitiveTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "work.db"
        self.store = PrimitiveStore(self.path, "project-one")
        self.store.initialize()

    def work(self, key: str = "first", expected: int = 0) -> dict:
        return {
            "id": "task-one",
            "kind": "work",
            "expected_revision": expected,
            "write_key": key,
            "body": {"outcome": "Check a claim", "acceptance": ["Evidence supports it"]},
            "links": [],
        }

    def test_retry_is_idempotent_and_stale_write_does_not_overwrite(self) -> None:
        first = self.store.put(self.work())
        self.assertEqual(self.store.put(self.work()), first)
        with self.assertRaises(ValueError):
            self.store.put(self.work("different"))
        self.assertEqual(self.store.put(self.work("second", 1))["revision"], 2)
        self.assertEqual(self.store.list_records()[0]["revision"], 2)
        with self.assertRaises(ValueError):
            PrimitiveStore(self.path, "project-two").initialize()

    def test_graph_links_require_existing_targets_and_preserve_direction(self) -> None:
        self.store.put(self.work())
        record = {
            "id": "question-one",
            "kind": "inquiry",
            "expected_revision": 0,
            "write_key": "q1",
            "body": {
                "question": "Did interpretation change?",
                "alternatives": ["World changed", "Coverage changed"],
                "discriminator": "Compare identical windows",
                "stop_condition": "One alternative distinguished",
            },
            "links": [{"relation": "investigates", "target": "task-one"}],
        }
        self.store.put(record)
        self.assertEqual(self.store.graph()["edges"][0]["target"], "task-one")
        record["id"] = "question-two"
        record["write_key"] = "q2"
        record["links"][0]["target"] = "missing"
        with self.assertRaises(ValueError):
            self.store.put(record)

    def test_invalid_claim_or_learning_cannot_be_recorded_as_complete(self) -> None:
        for kind, body in [
            ("claim", {"statement": "Good"}),
            ("learning", {"lesson": "Always do this", "status": "promoted"}),
        ]:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.store.put(
                    {
                        "id": "invalid",
                        "kind": kind,
                        "expected_revision": 0,
                        "write_key": kind,
                        "body": body,
                        "links": [],
                    }
                )
        self.assertEqual(self.store.list_records(), [])

    def test_existing_table_shape_is_validated_on_init_read_and_write(self) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("DROP TABLE records; CREATE TABLE records (wrong_column TEXT);")
        for operation in (
            self.store.initialize,
            self.store.list_records,
            lambda: self.store.put(self.work()),
        ):
            with self.assertRaisesRegex(ValueError, "table schema: records"):
                operation()

    def test_missing_metadata_is_rejected_without_implicit_repair(self) -> None:
        for key in ("schema", "project_id"):
            with self.subTest(key=key):
                with closing(sqlite3.connect(self.path)) as db, db:
                    prior = db.execute(
                        "SELECT value FROM counterfoil_meta WHERE key=?", (key,)
                    ).fetchone()[0]
                    db.execute("DELETE FROM counterfoil_meta WHERE key=?", (key,))
                with self.assertRaises(ValueError):
                    self.store.initialize()
                with closing(sqlite3.connect(self.path)) as db, db:
                    self.assertIsNone(
                        db.execute(
                            "SELECT value FROM counterfoil_meta WHERE key=?", (key,)
                        ).fetchone()
                    )
                    db.execute("INSERT INTO counterfoil_meta VALUES (?, ?)", (key, prior))

    def test_unreadable_database_schema_has_friendly_error(self) -> None:
        self.path.write_bytes(b"not a database")
        with self.assertRaisesRegex(ValueError, "database unavailable or invalid"):
            self.store.initialize()


if __name__ == "__main__":
    unittest.main()
