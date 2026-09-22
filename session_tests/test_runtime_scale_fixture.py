from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path


def _module():
    path = Path(__file__).parents[1] / "examples/runtime-scale/benchmark.py"
    spec = importlib.util.spec_from_file_location("runtime_scale_benchmark", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RuntimeScaleFixtureTests(unittest.TestCase):
    def test_deterministic_unit_fixture_has_indexed_heads_and_no_provider_rows(self) -> None:
        benchmark = _module()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "scale.db"
            self.assertEqual(
                benchmark.build_fixture(database, entities=1_000),
                {"entities": 1_000, "heads": 10_000, "revisions": 50_000, "edges": 1_000},
            )
            with sqlite3.connect(database) as connection:
                names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
                self.assertNotIn("runtime_provider_work", names)
                self.assertNotIn("runtime_sessions", names)
                plan = connection.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM runtime_heads "
                    "WHERE runtime_id=? ORDER BY sequence LIMIT 1",
                    ("runtime:entity-000000",),
                ).fetchone()[3]
                self.assertIn("runtime_heads_by_runtime", plan)


if __name__ == "__main__":
    unittest.main()
