"""Deterministic, offline runtime scale fixture and bounded benchmark.

The fixture uses the same indexed identity/head/history shapes as runtime-v2 but never
creates a provider, session, process, or network record.  ``--fixture-only`` is the cheap
documentation and unit-test path; the larger benchmark is explicit because it writes a
substantial SQLite database.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Any

SCHEMA = (
    "CREATE TABLE runtime_entities("
    "runtime_id TEXT PRIMARY KEY, entity_id TEXT UNIQUE NOT NULL, "
    "kind TEXT NOT NULL, state TEXT NOT NULL)",
    "CREATE TABLE runtime_structure("
    "child_runtime_id TEXT PRIMARY KEY, parent_runtime_id TEXT NOT NULL, "
    "revision INTEGER NOT NULL)",
    "CREATE TABLE runtime_heads("
    "id TEXT PRIMARY KEY, revision INTEGER NOT NULL, runtime_id TEXT NOT NULL, "
    "sequence INTEGER NOT NULL)",
    "CREATE TABLE runtime_records("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, "
    "revision INTEGER NOT NULL, runtime_id TEXT NOT NULL, body TEXT NOT NULL, "
    "UNIQUE(id, revision))",
    "CREATE TABLE runtime_edges("
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT, runtime_id TEXT NOT NULL, "
    "source_ref TEXT NOT NULL, target_ref TEXT NOT NULL)",
    "CREATE INDEX runtime_heads_by_runtime ON runtime_heads(runtime_id, sequence, id)",
    "CREATE INDEX runtime_history_by_record ON runtime_records(id, sequence)",
    "CREATE INDEX runtime_history_by_runtime ON runtime_records(runtime_id, sequence)",
    "CREATE INDEX runtime_edges_by_runtime ON runtime_edges(runtime_id, sequence)",
)


def build_fixture(
    database: Path, *, entities: int, heads_per_entity: int = 10, revisions_per_head: int = 5
) -> dict[str, int]:
    if type(entities) is not int or entities < 1:
        raise ValueError("entities must be a positive integer")
    if database.exists():
        raise FileExistsError(f"refusing to replace existing database: {database}")
    database.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as connection:
        connection.executescript(";".join(SCHEMA))
        connection.execute(
            "INSERT INTO runtime_entities VALUES (?, ?, ?, ?)",
            ("runtime:replica-1", "project", "project", "active"),
        )
        connection.execute(
            "INSERT INTO runtime_structure VALUES (?, ?, ?)",
            ("runtime:replica-1", "runtime:replica-1", 0),
        )
        entity_rows: list[tuple[str, str, str, str]] = []
        structure_rows: list[tuple[str, str, int]] = []
        head_rows: list[tuple[str, int, str, int]] = []
        record_rows: list[tuple[str, int, str, str]] = []
        edge_rows: list[tuple[str, str, str]] = []
        for entity_index in range(entities):
            runtime_id = f"runtime:entity-{entity_index:06d}"
            entity_id = f"entity-{entity_index:06d}"
            entity_rows.append((runtime_id, entity_id, "evergreen", "active"))
            parent = (
                "runtime:replica-1"
                if entity_index < 20
                else f"runtime:entity-{(entity_index - 1):06d}"
            )
            structure_rows.append((runtime_id, parent, entity_index + 1))
            edge_rows.append((runtime_id, parent, runtime_id))
            for head_index in range(heads_per_entity):
                head_id = f"head-{entity_index:06d}-{head_index:02d}"
                head_rows.append((head_id, revisions_per_head, runtime_id, head_index))
                for revision in range(1, revisions_per_head + 1):
                    record_rows.append(
                        (
                            head_id,
                            revision,
                            runtime_id,
                            f'{{"kind":"experience","entity":"{entity_id}"}}',
                        )
                    )
            if len(entity_rows) >= 1_000:
                connection.executemany(
                    "INSERT INTO runtime_entities VALUES (?, ?, ?, ?)", entity_rows
                )
                connection.executemany(
                    "INSERT INTO runtime_structure VALUES (?, ?, ?)", structure_rows
                )
                connection.executemany(
                    "INSERT INTO runtime_heads VALUES (?, ?, ?, ?)", head_rows
                )
                connection.executemany(
                    "INSERT INTO runtime_records("
                    "id, revision, runtime_id, body) VALUES (?, ?, ?, ?)",
                    record_rows,
                )
                connection.executemany(
                    "INSERT INTO runtime_edges("
                    "runtime_id, source_ref, target_ref) VALUES (?, ?, ?)",
                    edge_rows,
                )
                entity_rows.clear()
                structure_rows.clear()
                head_rows.clear()
                record_rows.clear()
                edge_rows.clear()
        if entity_rows:
            connection.executemany(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?)", entity_rows
            )
            connection.executemany(
                "INSERT INTO runtime_structure VALUES (?, ?, ?)", structure_rows
            )
            connection.executemany("INSERT INTO runtime_heads VALUES (?, ?, ?, ?)", head_rows)
            connection.executemany(
                "INSERT INTO runtime_records("
                "id, revision, runtime_id, body) VALUES (?, ?, ?, ?)",
                record_rows,
            )
            connection.executemany(
                "INSERT INTO runtime_edges("
                "runtime_id, source_ref, target_ref) VALUES (?, ?, ?)",
                edge_rows,
            )
        connection.commit()
        counts = {
            "entities": connection.execute(
                "SELECT COUNT(*) FROM runtime_entities WHERE kind='evergreen'"
            ).fetchone()[0],
            "heads": connection.execute("SELECT COUNT(*) FROM runtime_heads").fetchone()[0],
            "revisions": connection.execute("SELECT COUNT(*) FROM runtime_records").fetchone()[
                0
            ],
            "edges": connection.execute("SELECT COUNT(*) FROM runtime_edges").fetchone()[0],
        }
        return {key: int(value) for key, value in counts.items()}


def _sample(
    connection: sqlite3.Connection, statement: str, parameters: tuple[Any, ...] = ()
) -> float:
    start = time.perf_counter_ns()
    connection.execute(statement, parameters).fetchall()
    return (time.perf_counter_ns() - start) / 1_000_000


def benchmark(database: Path, *, fixture_only: bool, samples: int = 30) -> dict[str, object]:
    counts = build_fixture(database, entities=1_000 if fixture_only else 100_000)
    with sqlite3.connect(database) as connection:
        warmups = (
            (
                "SELECT * FROM runtime_heads WHERE runtime_id=? ORDER BY sequence LIMIT 1",
                ("runtime:entity-000000",),
            ),
            (
                "SELECT * FROM runtime_records WHERE id=? ORDER BY sequence LIMIT 100",
                ("head-000000-00",),
            ),
            (
                "SELECT * FROM runtime_edges WHERE runtime_id=? ORDER BY sequence LIMIT 100",
                ("runtime:entity-000000",),
            ),
        )
        for statement, parameters in warmups:
            connection.execute(
                statement,
                parameters,
            ).fetchall()
        samples_by_query = {
            "exact_head_ms": [
                _sample(
                    connection,
                    "SELECT * FROM runtime_heads WHERE runtime_id=? ORDER BY sequence LIMIT 1",
                    ("runtime:entity-000000",),
                )
                for _ in range(samples)
            ],
            "history_100_ms": [
                _sample(
                    connection,
                    "SELECT * FROM runtime_records WHERE id=? ORDER BY sequence LIMIT 100",
                    ("head-000000-00",),
                )
                for _ in range(samples)
            ],
            "edge_100_ms": [
                _sample(
                    connection,
                    "SELECT * FROM runtime_edges WHERE runtime_id=? "
                    "ORDER BY sequence LIMIT 100",
                    ("runtime:entity-000000",),
                )
                for _ in range(samples)
            ],
        }
        plans = [
            connection.execute("EXPLAIN QUERY PLAN " + statement, params).fetchall()
            for statement, params in (
                (
                    "SELECT * FROM runtime_heads WHERE runtime_id=? ORDER BY sequence LIMIT 1",
                    ("runtime:entity-000000",),
                ),
                (
                    "SELECT * FROM runtime_records WHERE id=? ORDER BY sequence LIMIT 100",
                    ("head-000000-00",),
                ),
                (
                    "SELECT * FROM runtime_edges WHERE runtime_id=? "
                    "ORDER BY sequence LIMIT 100",
                    ("runtime:entity-000000",),
                ),
            )
        ]
    receipt: dict[str, object] = {
        "schema": "counterfoil-runtime-scale-receipt-v1",
        "fixture_only": fixture_only,
        "database": str(database),
        "counts": counts,
        "samples": samples,
        "machine": {"platform": os.uname().sysname, "python": os.sys.version.split()[0]},
        "query_plans": [[list(row) for row in plan] for plan in plans],
    }
    receipt["latency_ms"] = {
        name: {
            "p50": statistics.median(values),
            "p95": sorted(values)[max(0, int(len(values) * 0.95) - 1)],
        }
        for name, values in samples_by_query.items()
    }
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build an offline Evergreen runtime scale fixture"
    )
    parser.add_argument(
        "--database", type=Path, default=Path("/tmp/counterfoil-runtime-scale.db")
    )
    parser.add_argument("--json", type=Path)
    parser.add_argument("--fixture-only", action="store_true")
    parser.add_argument("--samples", type=int, default=30)
    args = parser.parse_args()
    receipt = benchmark(args.database, fixture_only=args.fixture_only, samples=args.samples)
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
