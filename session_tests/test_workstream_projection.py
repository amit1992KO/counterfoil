"""Scoped workstream pages use explicit owner identity and bounded captures."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.project import initialize, primitive_store_for
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.replica import initialize_project_replica
from counterfoil_session.workstream_projection import (
    CursorCodec,
    ProjectionScope,
    project_workstreams,
)

VALID_BODIES: dict[str, dict[str, object]] = {
    "work": {"outcome": "Work outcome", "acceptance": ["Done"]},
    "evidence": {"source": "source", "observed_at": "2026-09-24", "version": "1"},
    "claim": {
        "statement": "Claim",
        "classification": "reported",
        "evidence": ["source"],
        "warrant": "Source report",
        "limits": [],
    },
    "inquiry": {
        "question": "What changed?",
        "alternatives": ["world", "visibility"],
        "discriminator": "Compare dated counts",
        "stop_condition": "Enough evidence",
    },
    "change": {
        "previous": "before",
        "current": "after",
        "classification": "world",
        "basis": ["source"],
    },
    "handoff": {
        "work_id": "work",
        "next_action": "Continue",
        "read_versions": {},
        "omissions": [],
    },
    "learning": {
        "lesson": "Lesson",
        "scope": "this work",
        "mechanism": "Compare sources",
        "evidence": ["source"],
        "counterexamples": [],
        "status": "candidate",
    },
    "review": {
        "target": "work",
        "verdict": "accepted-with-gaps",
        "reviewer": "reviewer",
        "evidence": ["source"],
    },
    "reuse": {
        "learning_id": "learning",
        "work_id": "work",
        "fit": "fits",
        "result": "applied",
        "evidence": ["source"],
    },
    "resource": {
        "connector": "local",
        "operation": "read",
        "lane": "lane",
        "observed_at": "2026-09-24",
        "outcome": "observed",
    },
}


class WorkstreamProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repository)], check=True)
        self.write("records/placeholder.txt", "")
        owners = self.write(
            "owners.json",
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {
                        kind: {"kind": "files", "path": "records"}
                        for kind in (
                            "work",
                            "evidence",
                            "claim",
                            "inquiry",
                            "change",
                            "handoff",
                            "learning",
                            "review",
                            "reuse",
                            "resource",
                        )
                    },
                    "context": ["shared.md"],
                }
            ),
        )
        self.write("shared.md", "Shared project guidance\n")
        initialize(self.repository, owners=owners)
        self.ref = initialize_project_replica(
            resolve_project(self.repository), "00000000-0000-4000-8000-000000000001"
        )
        self.codec = CursorCodec(b"projection-test-key-that-is-private")

    def write(self, relative: str, text: str) -> Path:
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def record(self, relative: str, kind: str, **body: object) -> Path:
        schema = (
            "counterfoil-handoff-record-v1" if kind == "handoff" else f"counterfoil-{kind}-v1"
        )
        return self.write(
            relative,
            json.dumps({"schema": schema, **VALID_BODIES[kind], **body}),
        )

    def packed_handoff(
        self,
        work_ref: str,
        *,
        evidence: list[dict[str, object]] | None = None,
        omit_optional: bool = False,
    ) -> Path:
        from counterfoil_session.assessment import assess, review_assessment
        from counterfoil_session.handoff import pack_handoff, preview_handoff

        (self.repository / "handoffs").mkdir()
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bindings"]["handoff"] = {"kind": "files", "path": "handoffs"}
        manifest_path.write_text(json.dumps(manifest))
        self.record(
            "records/work.json", "work", outcome="Reviewed work", evidence=evidence or []
        )
        receipt = assess(self.repository, work_ref, sources=[])
        review_assessment(
            self.repository,
            receipt["id"],
            "accepted-with-gaps",
            "Fixture reviewer",
            "Continue with the captured evidence limits",
            expected_digest=receipt["digest"],
        )
        path = self.repository / "handoffs/packet.json"
        budget = (
            preview_handoff(self.repository, work_ref)["required_bytes"]
            if omit_optional
            else 256_000
        )
        pack_handoff(self.repository, work_ref, path, budget=budget)
        return path

    def page(self, work_ref: str, *, cursor: str | None = None, limit: int = 60) -> dict:
        return project_workstreams(
            self.ref,
            [],
            ProjectionScope(scope="work", work_ref=work_ref),
            cursor_codec=self.codec,
            cursor=cursor,
            limit=limit,
        )

    @staticmethod
    def items(page: dict) -> list[dict]:
        return [item for stream in page["workstreams"] for item in stream["items"]]

    def test_work_scope_excludes_other_work_and_keeps_shared_separate(self) -> None:
        a = "file:records/work-a.json"
        b = "file:records/work-b.json"
        self.record(
            "records/work-a.json",
            "work",
            outcome="Alpha outcome",
            evidence=[{"path": "records/a-evidence.json"}],
        )
        self.record("records/work-b.json", "work", outcome="Beta outcome")
        self.record("records/a-evidence.json", "evidence", work_ref=a, source="A_SENTINEL")
        self.record("records/b-evidence.json", "evidence", work_ref=b, source="B_SENTINEL")
        self.record("records/unrelated.json", "evidence", source="UNATTRIBUTED_RECORD")

        first = self.page(a)
        second = self.page(b)
        first_items = json.dumps(self.items(first))
        second_items = json.dumps(self.items(second))
        self.assertIn("A_SENTINEL", first_items)
        self.assertNotIn("B_SENTINEL", first_items)
        self.assertNotIn("UNATTRIBUTED_RECORD", first_items)
        self.assertGreater(first["coverage"]["omitted_by_reason"]["other-work-owner"], 0)
        self.assertGreater(first["coverage"]["omitted_by_reason"]["unattributed-owner"], 0)
        self.assertIn("B_SENTINEL", second_items)
        self.assertNotIn("A_SENTINEL", second_items)
        self.assertEqual(first["scope"]["work_ref"], a)
        self.assertEqual(first["project_id"], self.ref.project_id)
        self.assertEqual(first["replica_id"], self.ref.replica_id)
        self.assertIsInstance(first["method_revision"], int)
        self.assertEqual(len(first["method_digest"]), 64)
        self.assertTrue(first["shared_context"])
        self.assertTrue(all(item["relation"] == "shared" for item in first["shared_context"]))
        overview = project_workstreams(
            self.ref, [], ProjectionScope(scope="project"), cursor_codec=self.codec
        )
        self.assertIn("A_SENTINEL", json.dumps(self.items(overview)))
        self.assertIn("B_SENTINEL", json.dumps(self.items(overview)))

    def test_typed_owner_semantics_and_unsupported_coverage(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Ship", next_action="Write a handoff")
        expected = (
            ("evidence", "WS00"),
            ("claim", "WS00"),
            ("inquiry", "WS02"),
            ("change", "WS03"),
            ("handoff", "WS04"),
            ("learning", "WS05"),
            ("review", "WS01"),
            ("reuse", "WS05"),
            ("resource", "WS03"),
        )
        for kind, _ws in expected:
            self.record(f"records/{kind}.json", kind, work_ref=work, title=f"{kind}-marker")
        self.write("records/wiki.md", "# Handoff and learning are only words here\n")
        self.write("records/untyped.json", json.dumps({"work_ref": work, "title": "not typed"}))
        page = self.page(work)
        by_ws = {stream["id"]: stream["items"] for stream in page["workstreams"]}
        for kind, ws in expected:
            self.assertTrue(any(row["type"] == kind for row in by_ws[ws]))
        self.assertEqual([row["type"] for row in by_ws["WS04"]], ["handoff"])
        self.assertTrue(any(row["type"] == "change" for row in by_ws["WS03"]))
        self.assertTrue(any(row["type"] == "learning" for row in by_ws["WS05"]))
        self.assertEqual(
            [stream["id"] for stream in page["workstreams"]], [f"WS{i:02d}" for i in range(6)]
        )
        self.assertIn("unsupported-owner-format", page["coverage"]["omitted_by_reason"])
        self.assertNotIn("assessment", json.dumps(page))

    def test_shared_jsonl_root_dispatches_rows_by_schema(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Investigate")
        self.write(
            "records/shared.jsonl",
            (
                Path(__file__).parent / "fixtures/workstream_projection/typed_rows.jsonl"
            ).read_text(),
        )
        page = self.page(work)
        by_ws = {stream["id"]: stream["items"] for stream in page["workstreams"]}
        self.assertEqual([item["type"] for item in by_ws["WS03"]], ["change"])
        self.assertEqual([item["type"] for item in by_ws["WS04"]], ["handoff"])
        self.assertEqual([item["type"] for item in by_ws["WS05"]], ["learning"])

    def test_exact_legacy_step_root_preserves_fragment_identity(self) -> None:
        self.write(
            "records/steps.json",
            json.dumps(
                {
                    "steps": [
                        {"sid": "alpha", "outcome": "ALPHA_STEP"},
                        {"sid": "beta", "outcome": "BETA_STEP"},
                    ]
                }
            ),
        )
        page = self.page("file:records/steps.json#alpha")
        rendered = json.dumps(self.items(page))
        self.assertIn("ALPHA_STEP", rendered)
        self.assertNotIn("BETA_STEP", rendered)
        self.assertTrue(
            any(
                item["owner_ref"] == "file:records/steps.json#alpha"
                for item in self.items(page)
            )
        )

    def test_pages_are_fair_duplicate_free_and_stale_on_changed_bytes(self) -> None:
        work = "file:records/work.json"
        self.record(
            "records/work.json",
            "work",
            outcome="Large work",
            evidence=[{"path": "records/direct.json"}],
        )
        self.record("records/direct.json", "evidence", work_ref=work, title="DIRECT_SENTINEL")
        for number in range(520):
            kind = "claim" if number < 500 else "change"
            self.record(
                f"records/item-{number:03d}.json",
                kind,
                work_ref=work,
                title=f"Item {number:03d}",
            )
        page = self.page(work, limit=20)
        first = self.items(page)
        self.assertTrue(any("DIRECT_SENTINEL" in row["label"] for row in first))
        self.assertTrue(any(row["type"] == "change" for row in first))
        all_items = list(first)
        while page["next_cursor"]:
            page = self.page(work, cursor=page["next_cursor"], limit=20)
            all_items.extend(self.items(page))
        ids = [row["id"] for row in all_items]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreater(len(ids), 500)
        self.assertEqual(page["complete"], True)

        initial = self.page(work, limit=10)
        changed = self.repository / "records/item-000.json"
        before = changed.stat()
        raw = changed.read_text()
        changed.write_text(raw.replace("Item 000", "Item 999"))
        import os

        os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "stale-cursor"):
            self.page(work, cursor=initial["next_cursor"], limit=10)

    def test_cursor_rejects_other_scope_key_and_repository(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="A")
        for number in range(5):
            self.record(
                f"records/e-{number}.json", "evidence", work_ref=work, title=str(number)
            )
        page = self.page(work, limit=2)
        cursor = page["next_cursor"]
        self.assertIsNotNone(cursor)
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            project_workstreams(
                self.ref,
                [],
                ProjectionScope(scope="project"),
                cursor_codec=self.codec,
                cursor=cursor,
                limit=2,
            )
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            self.page(work, cursor="A", limit=2)
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            self.page(work, cursor="!" + cursor, limit=2)
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            project_workstreams(
                self.ref,
                [],
                ProjectionScope(scope="work", work_ref=work),
                cursor_codec=CursorCodec(b"another-private-projection-key"),
                cursor=cursor,
                limit=2,
            )
        copy = self.root / "copied"
        shutil.copytree(self.repository, copy, ignore=shutil.ignore_patterns("state"))
        copied_ref = resolve_project(copy)
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            project_workstreams(
                copied_ref,
                [],
                ProjectionScope(scope="work", work_ref=work),
                cursor_codec=self.codec,
                cursor=cursor,
                limit=2,
            )

    def test_native_source_needs_exact_project_replica_and_work_binding(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Source association")
        log = self.root / "source.jsonl"
        log.write_text('{"type":"session_meta"}\n')
        base = {
            "provider": "codex",
            "path": str(log),
            "project_id": self.ref.project_id,
            "work_ref": work,
        }
        unbound = project_workstreams(
            self.ref,
            [base],
            ProjectionScope(scope="work", work_ref=work),
            cursor_codec=self.codec,
        )
        self.assertEqual(
            unbound["source_pins"],
            [pin for pin in unbound["source_pins"] if pin["kind"] != "native"],
        )
        self.assertEqual(unbound["unattributed"][0]["status"], "unattributed")
        bound = project_workstreams(
            self.ref,
            [{**base, "project": str(self.repository), "replica_id": self.ref.replica_id}],
            ProjectionScope(scope="work", work_ref=work),
            cursor_codec=self.codec,
        )
        self.assertTrue(any(pin["kind"] == "native" for pin in bound["source_pins"]))
        other_work = project_workstreams(
            self.ref,
            [
                {
                    **base,
                    "project": str(self.repository),
                    "replica_id": self.ref.replica_id,
                    "work_ref": "file:records/other.json",
                }
            ],
            ProjectionScope(scope="work", work_ref=work),
            cursor_codec=self.codec,
        )
        self.assertFalse(any(pin["kind"] == "native" for pin in other_work["source_pins"]))

    def test_native_bytes_changed_during_capture_are_refused(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Race")
        log = self.root / "source.jsonl"
        log.write_text("one\n")
        source = {
            "provider": "codex",
            "path": str(log),
            "project_id": self.ref.project_id,
            "project": str(self.repository),
            "replica_id": self.ref.replica_id,
            "work_ref": work,
        }
        from counterfoil_session.workstream_projection import _file_capture

        def change_after_native_read(*args: object, **kwargs: object) -> object:
            captured = _file_capture(*args, **kwargs)
            log.write_text("two\n")
            return captured

        with patch(
            "counterfoil_session.workstream_projection._file_capture",
            side_effect=change_after_native_read,
        ):
            with self.assertRaisesRegex(ValueError, "stale-capture"):
                project_workstreams(
                    self.ref,
                    [source],
                    ProjectionScope(scope="work", work_ref=work),
                    cursor_codec=self.codec,
                )

    def test_workstream_filter_keeps_six_streams_and_binds_cursor(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Filtered")
        for number in range(3):
            self.record(f"records/c-{number}.json", "change", work_ref=work, title=str(number))
        self.record(
            "records/evidence.json", "evidence", work_ref=work, title="HIDDEN_BY_FILTER"
        )
        scope = ProjectionScope(scope="work", work_ref=work, filters=("WS03",))
        page = project_workstreams(self.ref, [], scope, cursor_codec=self.codec, limit=2)
        self.assertEqual(
            [stream["id"] for stream in page["workstreams"]],
            [f"WS{number:02d}" for number in range(6)],
        )
        self.assertEqual({row["workstream"] for row in self.items(page)}, {"WS03"})
        self.assertIn("filter-excluded", page["coverage"]["omitted_by_reason"])
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            self.page(work, cursor=page["next_cursor"], limit=2)

    def test_sqlite_heads_over_old_cap_and_direct_source_project_gate(self) -> None:
        store = primitive_store_for(self.ref)
        store.initialize()
        work_id = "selected-work"
        store.put(
            {
                "id": work_id,
                "kind": "work",
                "expected_revision": 0,
                "write_key": "work-write",
                "body": {"outcome": "Selected", "acceptance": ["done"]},
                "links": [],
            }
        )
        for number in range(90):
            store.put(
                {
                    "id": f"ev-{number:03d}",
                    "kind": "evidence",
                    "expected_revision": 0,
                    "write_key": f"ev-write-{number:03d}",
                    "body": {
                        "source": f"S{number}",
                        "observed_at": "2026-09-24",
                        "version": "1",
                        "work_ref": f"record:{work_id}",
                    },
                    "links": [],
                }
            )
        # The work file binding is external, so a separately declared SQLite owner is needed.
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bindings"]["work"] = {"kind": "sqlite", "path": ".counterfoil/state/work.db"}
        manifest["bindings"]["evidence"] = {
            "kind": "sqlite",
            "path": ".counterfoil/state/work.db",
        }
        manifest_path.write_text(json.dumps(manifest))
        self.ref = resolve_project(self.repository)
        page = self.page(f"record:{work_id}", limit=12)
        self.assertTrue(page["next_cursor"])
        self.assertTrue(
            any(row["owner_ref"] == f"record:{work_id}" for row in self.items(page))
        )
        with self.assertRaisesRegex(ValueError, "source-project-mismatch"):
            project_workstreams(
                self.ref,
                [
                    {
                        "provider": "codex",
                        "path": str(self.root / "other.jsonl"),
                        "project_id": "other-project",
                        "work_ref": f"record:{work_id}",
                    }
                ],
                ProjectionScope(scope="work", work_ref=f"record:{work_id}"),
                cursor_codec=self.codec,
            )

    def test_selected_and_direct_sqlite_heads_survive_enumeration_ceiling(self) -> None:
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bindings"]["work"] = {"kind": "sqlite", "path": ".counterfoil/state/work.db"}
        manifest["bindings"]["evidence"] = {
            "kind": "sqlite",
            "path": ".counterfoil/state/work.db",
        }
        manifest_path.write_text(json.dumps(manifest))
        self.ref = resolve_project(self.repository)
        store = primitive_store_for(self.ref)
        store.initialize()
        ordinary = [
            (
                f"a-{number:04d}",
                1,
                "evidence",
                json.dumps({"source": "bulk", "work_ref": "record:zzz-work"}),
                "[]",
                "now",
            )
            for number in range(2050)
        ]
        selected = (
            "zzz-work",
            1,
            "work",
            json.dumps(
                {
                    "outcome": "SELECTED_ROOT",
                    "acceptance": ["done"],
                    "evidence": ["record:zzzy-direct"],
                }
            ),
            "[]",
            "now",
        )
        direct = (
            "zzzy-direct",
            1,
            "evidence",
            json.dumps({"source": "DIRECT_SQLITE"}),
            "[]",
            "now",
        )
        with sqlite3.connect(store.path) as db:
            db.executemany(
                "INSERT INTO records VALUES (?,?,?,?,?,?)", [*ordinary, selected, direct]
            )
        page = self.page("record:zzz-work", limit=10)
        labels = json.dumps(self.items(page))
        self.assertIn("SELECTED_ROOT", labels)
        self.assertIn("DIRECT_SQLITE", labels)
        self.assertFalse(page["coverage"]["total_known"])
        self.assertTrue(page["coverage"]["record_membership_partial"])

    def test_file_byte_ceiling_keeps_selected_root_and_unknown_total(self) -> None:
        for number in range(12):
            self.record(f"records/a-{number:02d}.json", "evidence", source="x" * 900_000)
        self.record("records/zzz-work.json", "work", outcome="ROOT_AFTER_BYTE_CAP")
        page = self.page("file:records/zzz-work.json", limit=5)
        self.assertIn("ROOT_AFTER_BYTE_CAP", json.dumps(self.items(page)))
        self.assertTrue(page["coverage"]["file_membership_partial"])
        self.assertFalse(page["coverage"]["total_known"])
        self.assertIn("owner-enumeration-cap", page["coverage"]["omitted_by_reason"])

    def test_direct_typed_file_beyond_ceiling_keeps_its_owner_semantics(self) -> None:
        for number in range(12):
            self.record(f"records/a-{number:02d}.json", "evidence", source="x" * 900_000)
        direct = "file:records/zz-direct.json"
        self.record("records/zz-direct.json", "change", title="DIRECT_CHANGE")
        self.record("records/zzz-work.json", "work", outcome="Root", dependencies=[direct])
        page = self.page("file:records/zzz-work.json", limit=5)
        ws03 = next(stream for stream in page["workstreams"] if stream["id"] == "WS03")
        self.assertTrue(
            any(
                item["type"] == "change" and "DIRECT_CHANGE" in item["label"]
                for item in ws03["items"]
            )
        )

    def test_cursor_stales_on_file_insertion_deletion_and_record_revision(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="One")
        for number in range(5):
            self.record(
                f"records/e-{number}.json", "evidence", work_ref=work, title=str(number)
            )
        first = self.page(work, limit=2)
        added = self.record("records/new.json", "evidence", work_ref=work, title="new")
        with self.assertRaisesRegex(ValueError, "stale-cursor"):
            self.page(work, cursor=first["next_cursor"], limit=2)
        added.unlink()
        victim = self.repository / "records/e-4.json"
        first = self.page(work, limit=2)
        victim.unlink()
        with self.assertRaisesRegex(ValueError, "stale-cursor"):
            self.page(work, cursor=first["next_cursor"], limit=2)

        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bindings"]["work"] = {"kind": "sqlite", "path": ".counterfoil/state/work.db"}
        manifest["bindings"]["evidence"] = {
            "kind": "sqlite",
            "path": ".counterfoil/state/work.db",
        }
        manifest_path.write_text(json.dumps(manifest))
        self.ref = resolve_project(self.repository)
        store = primitive_store_for(self.ref)
        store.initialize()
        store.put(
            {
                "id": "work",
                "kind": "work",
                "expected_revision": 0,
                "write_key": "work-1",
                "body": {"outcome": "SQL work", "acceptance": ["yes"]},
                "links": [],
            }
        )
        for number in range(4):
            store.put(
                {
                    "id": f"e-{number}",
                    "kind": "evidence",
                    "expected_revision": 0,
                    "write_key": f"e-{number}-1",
                    "body": {
                        "source": str(number),
                        "observed_at": "2026-09-24",
                        "version": "1",
                        "work_ref": "record:work",
                    },
                    "links": [],
                }
            )
        first = self.page("record:work", limit=2)
        store.put(
            {
                "id": "e-3",
                "kind": "evidence",
                "expected_revision": 1,
                "write_key": "e-3-2",
                "body": {
                    "source": "revised",
                    "observed_at": "2026-09-24",
                    "version": "2",
                    "work_ref": "record:work",
                },
                "links": [],
            }
        )
        with self.assertRaisesRegex(ValueError, "stale-cursor"):
            self.page("record:work", cursor=first["next_cursor"], limit=2)

    def test_file_capture_fairness_reaches_later_change_and_learning_owners(self) -> None:
        for number in range(2050):
            self.write(f"a-busy/a-{number:04d}.txt", "ordinary\n")
        self.write("z-changes/placeholder.txt", "")
        self.write("zz-learnings/placeholder.txt", "")
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        for kind in ("work", "claim"):
            manifest["bindings"][kind] = {"kind": "files", "path": "a-busy"}
        manifest["bindings"]["change"] = {"kind": "files", "path": "z-changes"}
        manifest["bindings"]["learning"] = {"kind": "files", "path": "zz-learnings"}
        manifest_path.write_text(json.dumps(manifest))
        work = "file:a-busy/work.json"
        self.record("a-busy/work.json", "work", outcome="Selected")
        self.record("z-changes/change.json", "change", work_ref=work, title="LATE_CHANGE")
        self.record(
            "zz-learnings/learning.json", "learning", work_ref=work, title="LATE_LEARNING"
        )
        page = self.page(work, limit=10)
        labels = json.dumps(self.items(page))
        self.assertIn("LATE_CHANGE", labels)
        self.assertIn("LATE_LEARNING", labels)
        self.assertTrue(page["coverage"]["file_membership_partial"])

    def test_sqlite_capture_fairness_reaches_later_change_and_learning_kinds(self) -> None:
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        for kind in ("work", "claim", "change", "learning"):
            manifest["bindings"][kind] = {
                "kind": "sqlite",
                "path": ".counterfoil/state/work.db",
            }
        manifest_path.write_text(json.dumps(manifest))
        self.ref = resolve_project(self.repository)
        store = primitive_store_for(self.ref)
        store.initialize()
        work = "record:zzz-work"
        rows = [
            (
                f"a-{number:04d}",
                1,
                "claim",
                json.dumps({**VALID_BODIES["claim"], "work_ref": work}),
                "[]",
                "now",
            )
            for number in range(2050)
        ]
        rows.extend(
            (
                ("zzz-work", 1, "work", json.dumps(VALID_BODIES["work"]), "[]", "now"),
                (
                    "zz-change",
                    1,
                    "change",
                    json.dumps(
                        {**VALID_BODIES["change"], "work_ref": work, "title": "LATE_SQL_CHANGE"}
                    ),
                    "[]",
                    "now",
                ),
                (
                    "zz-learning",
                    1,
                    "learning",
                    json.dumps(
                        {
                            **VALID_BODIES["learning"],
                            "work_ref": work,
                            "title": "LATE_SQL_LEARNING",
                        }
                    ),
                    "[]",
                    "now",
                ),
            )
        )
        with sqlite3.connect(store.path) as db:
            db.executemany("INSERT INTO records VALUES (?,?,?,?,?,?)", rows)
        page = self.page(work, limit=10)
        labels = json.dumps(self.items(page))
        self.assertIn("LATE_SQL_CHANGE", labels)
        self.assertIn("LATE_SQL_LEARNING", labels)
        self.assertTrue(page["coverage"]["record_membership_partial"])

    def test_bare_or_malformed_typed_schema_is_omitted_not_projected(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Valid root")
        for kind in ("change", "handoff", "learning"):
            self.write(
                f"records/bare-{kind}.json",
                json.dumps({"schema": f"counterfoil-{kind}-v1", "work_ref": work}),
            )
        self.write(
            "records/malformed-change.json",
            json.dumps(
                {
                    "schema": "counterfoil-change-v1",
                    "work_ref": work,
                    "previous": "before",
                    "current": "after",
                    "classification": "world",
                    "basis": "wrong-shape",
                }
            ),
        )
        page = self.page(work)
        self.assertFalse(
            any(item["type"] in {"change", "handoff", "learning"} for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 4
        )

    def test_cross_work_direct_file_keeps_owner_and_declared_relation(self) -> None:
        a = "file:records/work-a.json"
        b = "file:records/work-b.json"
        dependent = "file:records/b-evidence.json"
        self.record("records/work-a.json", "work", outcome="A", dependencies=[dependent])
        self.record("records/work-b.json", "work", outcome="B")
        self.record("records/b-evidence.json", "evidence", work_ref=b, title="B_OWNED_DIRECT")
        page = self.page(a)
        item = next(item for item in self.items(page) if item["owner_ref"] == dependent)
        self.assertEqual(
            (item["ownership"], item["relation"]), ("other-work", "declared-dependency")
        )

    def test_cross_work_direct_sqlite_keeps_owner_and_declared_relation(self) -> None:
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        for kind in ("work", "evidence"):
            manifest["bindings"][kind] = {
                "kind": "sqlite",
                "path": ".counterfoil/state/work.db",
            }
        manifest_path.write_text(json.dumps(manifest))
        self.ref = resolve_project(self.repository)
        store = primitive_store_for(self.ref)
        store.initialize()
        for record_id, body in (
            (
                "work-a",
                {"outcome": "A", "acceptance": ["Done"], "dependencies": ["record:b-evidence"]},
            ),
            ("work-b", {"outcome": "B", "acceptance": ["Done"]}),
        ):
            store.put(
                {
                    "id": record_id,
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": record_id,
                    "body": body,
                    "links": [],
                }
            )
        store.put(
            {
                "id": "b-evidence",
                "kind": "evidence",
                "expected_revision": 0,
                "write_key": "b-evidence",
                "body": {**VALID_BODIES["evidence"], "work_ref": "record:work-b"},
                "links": [],
            }
        )
        page = self.page("record:work-a")
        item = next(
            item for item in self.items(page) if item["owner_ref"] == "record:b-evidence"
        )
        self.assertEqual(
            (item["ownership"], item["relation"]), ("other-work", "declared-dependency")
        )

    def test_direct_shared_source_keeps_project_ownership(self) -> None:
        work = "file:records/work.json"
        shared = "file:records/shared.json"
        self.record("records/work.json", "work", dependencies=[shared])
        self.record("records/shared.json", "evidence", shared=True, title="SHARED_POLICY")
        item = next(item for item in self.items(self.page(work)) if item["owner_ref"] == shared)
        self.assertEqual(
            (item["ownership"], item["relation"]), ("project", "declared-dependency")
        )

    def test_direct_unattributed_source_keeps_unknown_ownership(self) -> None:
        work = "file:records/work.json"
        source = "file:records/unattributed.json"
        self.record("records/work.json", "work", dependencies=[source])
        self.record("records/unattributed.json", "evidence", title="UNATTRIBUTED_SOURCE")
        item = next(item for item in self.items(self.page(work)) if item["owner_ref"] == source)
        self.assertEqual(
            (item["ownership"], item["relation"]), ("unknown", "declared-dependency")
        )

    def test_direct_untyped_source_does_not_gain_synthetic_work_ownership(self) -> None:
        work = "file:records/work.json"
        source = "file:notes/policy.md"
        self.record("records/work.json", "work", dependencies=[source])
        self.write("notes/policy.md", "# Cited policy\n")
        item = next(item for item in self.items(self.page(work)) if item["owner_ref"] == source)
        self.assertEqual(
            (item["ownership"], item["relation"]), ("unknown", "declared-dependency")
        )

    def test_generated_review_bound_handoff_envelope_projects_to_ws04(self) -> None:
        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        self.assertEqual(json.loads(packet.read_text())["schema"], "counterfoil-handoff-v1")
        matches = [
            item
            for item in self.items(self.page(work))
            if item["owner_ref"] == "file:handoffs/packet.json"
        ]
        self.assertEqual(len(matches), 1)
        item = matches[0]
        self.assertEqual((item["workstream"], item["type"]), ("WS04", "handoff"))
        self.assertEqual(
            (item["ownership"], item["relation"]),
            ("selected-work", "transitive-dependency"),
        )

    def test_tampered_review_bound_handoff_envelope_is_omitted(self) -> None:
        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        changed = json.loads(packet.read_text())
        rationale = changed["review"]["rationale"]
        changed["review"]["rationale"] = "X" + rationale[1:]
        packet.write_text(
            json.dumps(changed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_foreign_project_handoff_envelope_is_not_relabelled(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        foreign = json.loads(packet.read_text())
        other_project_id = "00000000-0000-4000-8000-000000000099"
        foreign["project_id"] = other_project_id
        foreign["review"]["project_id"] = other_project_id
        foreign["metadata"]["project_id"] = other_project_id
        packet.write_bytes(_seal(foreign))
        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["owner-identity-mismatch"], 1
        )

    def test_resealed_handoff_with_different_snapshot_work_is_not_selected_work(self) -> None:
        from counterfoil_session.handoff import _seal, verify_handoff

        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        changed = json.loads(packet.read_text())
        changed["metadata"]["work_ref"] = "file:records/other.json"
        packet.write_bytes(_seal(changed))

        with self.assertRaises(ValueError):
            verify_handoff(self.repository, packet, work)
        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_resealed_handoff_repeated_identity_and_versions_must_agree(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        original = json.loads(packet.read_text())
        mismatches = (
            (("metadata", "work", "work_ref"), "file:records/other.json"),
            (("metadata", "method_digest"), "0" * 64),
            (("review", "method_digest"), "0" * 64),
            (("metadata", "method_revision"), original["method_revision"] + 1),
            (("review", "method_revision"), original["method_revision"] + 1),
            (("metadata", "source_versions"), []),
            (("review", "source_versions"), []),
        )
        for path, replacement in mismatches:
            with self.subTest(path=path):
                changed = json.loads(json.dumps(original))
                target = changed
                for field in path[:-1]:
                    target = target[field]
                self.assertNotEqual(target[path[-1]], replacement)
                target[path[-1]] = replacement
                packet.write_bytes(_seal(changed))
                page = self.page(work)
                self.assertFalse(
                    any(
                        item["owner_ref"] == "file:handoffs/packet.json"
                        for item in self.items(page)
                    )
                )
                self.assertGreaterEqual(
                    page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
                )

    def test_resealed_handoff_work_body_cannot_name_another_work(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        changed = json.loads(packet.read_text())
        changed["metadata"]["work"]["body"]["work_ref"] = "file:records/other.json"
        packet.write_bytes(_seal(changed))

        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_resealed_handoff_evidence_pin_must_match_captured_source(self) -> None:
        from counterfoil_session.handoff import _seal, verify_handoff

        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        changed = json.loads(packet.read_text())
        self.assertTrue(changed["evidence"])
        self.assertEqual(
            changed["evidence"][0]["source_version"], changed["source_versions"][0]
        )
        changed["evidence"][0]["source_version"]["sha256"] = "0" * 64
        packet.write_bytes(_seal(changed))

        with self.assertRaises(ValueError):
            verify_handoff(self.repository, packet, work)
        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_resealed_handoff_evidence_cannot_borrow_another_valid_pin(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        self.write("records/support.txt", "Deciding support\n")
        packet = self.packed_handoff(work, evidence=[{"path": "records/support.txt"}])
        changed = json.loads(packet.read_text())
        support = next(
            item for item in changed["evidence"] if item["ref"] == "records/support.txt"
        )
        work_pin = next(
            pin for pin in changed["source_versions"] if pin.get("path") == "records/work.json"
        )
        support["source_version"] = work_pin
        packet.write_bytes(_seal(changed))

        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )

    def test_resealed_handoff_omission_digest_must_match_captured_source(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        self.write("records/optional.txt", "Optional evidence\n" * 500)
        packet = self.packed_handoff(
            work,
            evidence=[{"path": "records/optional.txt", "mandatory": False}],
            omit_optional=True,
        )
        changed = json.loads(packet.read_text())
        self.assertEqual(len(changed["omissions"]), 1)
        omitted = changed["omissions"][0]
        source_pin = next(
            pin for pin in changed["source_versions"] if pin.get("path") == omitted["path"]
        )
        self.assertEqual(omitted["sha256"], source_pin["sha256"])
        omitted["sha256"] = "0" * 64
        packet.write_bytes(_seal(changed))

        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_resealed_handoff_cannot_hide_an_omitted_source_pin(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        self.write("records/optional.txt", "Optional evidence\n" * 500)
        packet = self.packed_handoff(
            work,
            evidence=[{"path": "records/optional.txt", "mandatory": False}],
            omit_optional=True,
        )
        changed = json.loads(packet.read_text())
        self.assertEqual(len(changed["omissions"]), 1)
        changed["omissions"] = []
        packet.write_bytes(_seal(changed))

        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )

    def test_resealed_handoff_unhashable_source_kind_is_an_omission(self) -> None:
        from counterfoil_session.handoff import _seal

        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        changed = json.loads(packet.read_text())
        changed["source_versions"][0]["kind"] = []
        changed["review"]["source_versions"] = changed["source_versions"]
        changed["metadata"]["source_versions"] = changed["source_versions"]
        packet.write_bytes(_seal(changed))

        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_noncanonical_handoff_packet_is_not_typed_as_valid_envelope(self) -> None:
        work = "file:records/work.json"
        packet = self.packed_handoff(work)
        packet.write_text(json.dumps(json.loads(packet.read_text()), indent=2))
        page = self.page(work)
        self.assertFalse(
            any(item["owner_ref"] == "file:handoffs/packet.json" for item in self.items(page))
        )
        self.assertGreaterEqual(
            page["coverage"]["omitted_by_reason"]["unsupported-owner-format"], 1
        )

    def test_primitive_handoff_uses_distinct_record_schema(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Distinct schemas")
        primitive = {
            "schema": "counterfoil-handoff-record-v1",
            **VALID_BODIES["handoff"],
            "work_ref": work,
        }
        self.write("records/handoff-record.json", json.dumps(primitive))
        self.write(
            "records/old-collision.json",
            json.dumps(
                {
                    "schema": "counterfoil-handoff-v1",
                    **VALID_BODIES["handoff"],
                    "work_ref": work,
                }
            ),
        )
        refs = {
            item["owner_ref"]
            for item in self.items(self.page(work))
            if item["type"] == "handoff"
        }
        self.assertIn("file:records/handoff-record.json", refs)
        self.assertNotIn("file:records/old-collision.json", refs)

    def test_invalid_direct_fragments_are_omitted_without_duplicate_items(self) -> None:
        work = "file:records/work.json"
        self.record(
            "records/work.json",
            "work",
            outcome="Exact dependencies",
            dependencies=[
                "file:records/change.json",
                "file:records/change.json#fake",
                "file:records/note.md#missing",
            ],
        )
        self.record("records/change.json", "change", work_ref=work, title="VALID_CHANGE")
        self.write("records/note.md", "# Note\n")
        page = self.page(work)
        items = self.items(page)
        self.assertEqual(len([item for item in items if item["type"] == "change"]), 1)
        self.assertEqual(len({item["id"] for item in items}), len(items))
        self.assertFalse(
            any(item["owner_ref"].endswith(("#fake", "#missing")) for item in items)
        )
        self.assertGreaterEqual(page["coverage"]["omitted_by_reason"]["invalid-direct-ref"], 2)

    def test_fifo_owner_file_is_omitted_without_blocking_projection(self) -> None:
        self.record("records/work.json", "work", outcome="Regular root")
        os.mkfifo(self.repository / "records/trap.json")
        program = "\n".join(
            (
                "import json, sys",
                "from pathlib import Path",
                "from counterfoil_session.project_scope import resolve_project",
                "from counterfoil_session.workstream_projection import "
                "CursorCodec, ProjectionScope, project_workstreams",
                "ref = resolve_project(Path(sys.argv[1]))",
                "result = project_workstreams(ref, [], "
                "ProjectionScope(scope='work', work_ref='file:records/work.json'), "
                "cursor_codec=CursorCodec(b'fifo-test-private-key'))",
                "print(json.dumps(result['coverage']))",
            )
        )
        completed = subprocess.run(
            [sys.executable, "-c", program, str(self.repository)],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
        coverage = json.loads(completed.stdout)
        self.assertGreaterEqual(coverage["omitted_by_reason"]["nonregular-owner-file"], 1)

    def test_disappearing_nonregular_head_stales_the_membership_fence(self) -> None:
        work = "file:records/work.json"
        self.record("records/work.json", "work", outcome="Regular root")
        trap = self.repository / "records/trap.json"
        os.mkfifo(trap)
        from counterfoil_session.workstream_projection import _file_capture

        def remove_after_capture(*args: object, **kwargs: object) -> object:
            captured = _file_capture(*args, **kwargs)
            trap.unlink()
            return captured

        with patch(
            "counterfoil_session.workstream_projection._file_capture",
            side_effect=remove_after_capture,
        ):
            with self.assertRaisesRegex(ValueError, "stale-capture"):
                self.page(work)


class InternalProjectionIsolationTests(unittest.TestCase):
    def test_main_alpha_beta_private_heads_and_cursors_do_not_cross(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        repository = Path(temporary.name).resolve() / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        initialize(repository)
        for slug in ("alpha", "beta"):
            (repository / "content" / slug).mkdir(parents=True)
            directory = repository / ".counterfoil/projects" / slug
            directory.mkdir(parents=True)
            (directory / "METHOD.md").write_text(slug)
            (directory / "method.json").write_bytes(
                (repository / ".counterfoil/method.json").read_bytes()
            )
            (directory / "project.json").write_text(
                json.dumps(
                    {
                        "schema": "counterfoil-internal-project-v1",
                        "project_id": f"project-{slug}",
                        "slug": slug,
                        "display_name": slug,
                        "content_scope": [f"content/{slug}"],
                        "method_file": f".counterfoil/projects/{slug}/method.json",
                        "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                        "bindings": {},
                        "context_packages": {},
                        "loadouts": {},
                        "default_loadout_id": None,
                    }
                )
            )
        refs = [
            initialize_project_replica(resolve_project(repository, project_id), replica)
            for project_id, replica in (
                (None, "00000000-0000-4000-8000-000000000011"),
                ("project-alpha", "00000000-0000-4000-8000-000000000012"),
                ("project-beta", "00000000-0000-4000-8000-000000000013"),
            )
        ]
        for ref, label in zip(
            refs, ("MAIN_SENTINEL", "ALPHA_SENTINEL", "BETA_SENTINEL"), strict=True
        ):
            store = primitive_store_for(ref)
            store.initialize()
            store.put(
                {
                    "id": "same-work",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": f"work-{label}",
                    "body": {"outcome": label, "acceptance": ["done"]},
                    "links": [],
                }
            )
            for number in range(3):
                store.put(
                    {
                        "id": f"e-{number}",
                        "kind": "evidence",
                        "expected_revision": 0,
                        "write_key": f"e-{label}-{number}",
                        "body": {
                            "source": label,
                            "observed_at": "2026-09-24",
                            "version": "1",
                            "work_ref": "record:same-work",
                        },
                        "links": [],
                    }
                )
        codec = CursorCodec(b"private-project-cursor-test-key")
        pages = [
            project_workstreams(
                ref,
                [],
                ProjectionScope(scope="work", work_ref="record:same-work"),
                cursor_codec=codec,
                limit=2,
            )
            for ref in refs
        ]
        for number, label in enumerate(("MAIN_SENTINEL", "ALPHA_SENTINEL", "BETA_SENTINEL")):
            rendered = json.dumps(pages[number]["workstreams"])
            self.assertIn(label, rendered)
            for other in ("MAIN_SENTINEL", "ALPHA_SENTINEL", "BETA_SENTINEL"):
                if other != label:
                    self.assertNotIn(other, rendered)
        with self.assertRaisesRegex(ValueError, "invalid-cursor"):
            project_workstreams(
                refs[2],
                [],
                ProjectionScope(scope="work", work_ref="record:same-work"),
                cursor_codec=codec,
                cursor=pages[1]["next_cursor"],
                limit=2,
            )


if __name__ == "__main__":
    unittest.main()
