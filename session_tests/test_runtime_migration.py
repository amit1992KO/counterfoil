from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from astra_session import method_upgrade, project
from astra_session.cli import main
from astra_session.primitives import PrimitiveStore
from astra_session.replica import load_or_create_replica
from astra_session.runtime_migration import (
    apply_runtime_migration,
    preview_runtime_migration,
)
from astra_session.runtime_records import validate_v2_record
from astra_session.store import Store


class RuntimeV2ValidationTests(unittest.TestCase):
    def record(self) -> dict[str, object]:
        return {
            "id": "lesson-1",
            "runtime_id": "entity-1",
            "scope": "entity-specific",
            "semantic_class": "knowledge",
            "provenance": ["incident-1@1"],
            "applicability": {"entity_types": ["campaign"]},
            "uncertainty": ["Only observed once"],
            "corrections": [],
            "body": {"statement": "Check attribution lag before pausing"},
        }

    def test_explicit_v2_envelope_is_copied_and_classification_grants_no_authority(
        self,
    ) -> None:
        supplied = self.record()

        validated = validate_v2_record(supplied)

        self.assertEqual(validated, supplied)
        self.assertIsNot(validated, supplied)
        self.assertNotIn("authority", validated)
        supplied["applicability"]["entity_types"].append("changed")  # type: ignore[index]
        self.assertEqual(validated["applicability"], {"entity_types": ["campaign"]})

    def test_each_policy_field_is_required_even_when_empty(self) -> None:
        for field in (
            "runtime_id",
            "scope",
            "semantic_class",
            "provenance",
            "applicability",
            "uncertainty",
            "corrections",
        ):
            invalid = self.record()
            del invalid[field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                validate_v2_record(invalid)

    def test_promotion_lifecycle_and_authority_fields_are_rejected(self) -> None:
        for field, value in (
            ("candidate", True),
            ("promoted", True),
            ("retired", False),
            ("authority", "owner:campaigns"),
        ):
            invalid = self.record()
            invalid[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                validate_v2_record(invalid)
        for container in ("body", "applicability"):
            for field in ("candidate", "promoted", "retired"):
                invalid = self.record()
                invalid[container] = {"nested": {field: True}}
                with (
                    self.subTest(container=container, nested=field),
                    self.assertRaisesRegex(ValueError, field),
                ):
                    validate_v2_record(invalid)

    def test_fact_collections_and_json_boundaries_are_strict(self) -> None:
        invalid_values = {
            "provenance": "incident-1@1",
            "applicability": [],
            "uncertainty": [""],
            "corrections": [{"id": "correction-1"}],
            "body": ["not", "an", "object"],
        }
        for field, value in invalid_values.items():
            invalid = copy.deepcopy(self.record())
            invalid[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                validate_v2_record(invalid)


class RuntimeMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state_root = self.root / "sessions"
        prior = os.environ.get("ASTRA_STATE_DIR")
        os.environ["ASTRA_STATE_DIR"] = str(self.state_root)
        self.addCleanup(self._restore_environment, prior)
        self.project = self._make_project("project")
        self.bound_store = Store(self.state_root)
        self.bound = self.bound_store.project_session(self.project)
        self.unbound = self.bound_store.create(self.project)

    def _restore_environment(self, prior: str | None) -> None:
        if prior is None:
            os.environ.pop("ASTRA_STATE_DIR", None)
        else:
            os.environ["ASTRA_STATE_DIR"] = prior

    def _make_project(self, name: str) -> Path:
        selected = self.root / name
        selected.mkdir()
        project.initialize(selected)
        load_or_create_replica(selected)
        store = project.primitive_store(selected)
        store.put(
            {
                "id": "evidence-1",
                "kind": "evidence",
                "expected_revision": 0,
                "write_key": "evidence-1-v1",
                "body": {
                    "source": "fixture",
                    "observed_at": "2026-09-21T00:00:00+00:00",
                    "version": "one",
                },
                "links": [],
            }
        )
        store.put(
            {
                "id": "evidence-1",
                "kind": "evidence",
                "expected_revision": 1,
                "write_key": "evidence-1-v2",
                "body": {
                    "source": "fixture",
                    "observed_at": "2026-09-22T00:00:00+00:00",
                    "version": "two",
                },
                "links": [],
            }
        )
        store.put(
            {
                "id": "learning-1",
                "kind": "learning",
                "expected_revision": 0,
                "write_key": "learning-1-v1",
                "body": {
                    "lesson": "Check attribution lag",
                    "scope": "campaign",
                    "mechanism": "Delayed reporting",
                    "evidence": ["evidence-1@2"],
                    "counterexamples": [],
                    "status": "promoted",
                    "review_ref": "review-1@1",
                },
                "links": [{"relation": "supported-by", "target": "evidence-1"}],
            }
        )
        database = selected / ".astra/state/work.db"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "CREATE TABLE astra_assessments(id TEXT PRIMARY KEY, project_id TEXT, "
                "work_ref TEXT, created_at TEXT, digest TEXT, receipt TEXT)"
            )
            db.execute(
                "CREATE TABLE astra_assessment_reviews(assessment_id TEXT PRIMARY KEY, "
                "project_id TEXT, digest TEXT, receipt TEXT)"
            )
            db.execute(
                "INSERT INTO astra_assessments VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "assessment:fixture",
                    project.load_project(selected)["project_id"],
                    "work:fixture",
                    "2026-09-21T00:00:00+00:00",
                    "assessment-digest",
                    "{}",
                ),
            )
            db.execute(
                "INSERT INTO astra_assessment_reviews VALUES (?, ?, ?, ?)",
                (
                    "assessment:fixture",
                    project.load_project(selected)["project_id"],
                    "review-digest",
                    "{}",
                ),
            )
        return selected

    @staticmethod
    def _source_digests(selected: Path) -> dict[str, str]:
        return {
            str(path.relative_to(selected)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((selected / "sources").rglob("*"))
            if path.is_file()
        }

    def test_preview_is_read_only_and_apply_cuts_over_in_required_order(self) -> None:
        legacy = self.project / ".astra/state/work.db"
        legacy_bytes = legacy.read_bytes()
        sources = self._source_digests(Path.cwd())
        preview = preview_runtime_migration(self.project)

        self.assertTrue(preview["ready"], preview)
        self.assertEqual(len(preview["expected_digest"]), 64)
        self.assertEqual(preview["record_revisions"], 3)
        self.assertEqual(len(preview["record_heads"]), 2)
        self.assertEqual(
            preview["assessments"],
            {
                "assessments": [{"id": "assessment:fixture", "digest": "assessment-digest"}],
                "reviews": [{"assessment_id": "assessment:fixture", "digest": "review-digest"}],
            },
        )
        self.assertEqual(
            {row["binding"] for row in preview["sessions"]}, {"project", "legacy-session"}
        )
        self.assertFalse((self.project / ".astra/state/runtime-v2.db").exists())
        self.assertFalse((self.project / ".astra/state/.runtime-migration.json").exists())
        self.assertEqual(legacy.read_bytes(), legacy_bytes)

        with self.assertRaisesRegex(ValueError, "digest"):
            apply_runtime_migration(self.project, "0" * 64)
        result = apply_runtime_migration(self.project, preview["expected_digest"])

        self.assertTrue(result["applied"])
        self.assertEqual(legacy.read_bytes(), legacy_bytes)
        self.assertFalse((self.project / ".astra/state/.runtime-migration.json").exists())
        manifest = project.load_project(self.project)
        self.assertEqual(manifest["runtime_contract"]["schema"], "astra-runtime-v2")
        self.assertEqual(manifest["runtime_contract"]["database"], ".astra/state/runtime-v2.db")
        self.assertEqual(manifest["runtime_contract"]["legacy_database"], manifest["database"])
        rebound = self.bound_store.for_launch(self.bound["id"])
        retained = self.bound_store.for_launch(self.unbound["id"])
        self.assertEqual(rebound["runtime_contract"], manifest["runtime_contract"])
        self.assertGreater(rebound["method_revision"], self.bound["method_revision"])
        self.assertNotEqual(rebound["method_digest"], self.bound["method_digest"])
        self.assertNotIn("runtime_contract", retained)
        self.assertEqual(retained["method"], self.unbound["method"])
        self.assertEqual(retained["method_revision"], self.unbound["method_revision"])
        self.assertNotIn("promotion", (self.project / ".astra/METHOD.md").read_text().lower())
        self.assertNotIn(
            "candidate", json.dumps(project.project_context(self.project)["method"]).lower()
        )

        with closing(sqlite3.connect(self.project / ".astra/state/runtime-v2.db")) as db:
            rows = db.execute(
                "SELECT id, revision, semantic_class, provenance, applicability, "
                "uncertainty, corrections, legacy FROM runtime_records "
                "ORDER BY sequence"
            ).fetchall()
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [
                ("evidence-1", 1),
                ("evidence-1", 2),
                ("learning-1", 1),
            ],
        )
        migrated = json.loads(rows[-1][-1])
        self.assertEqual(migrated["schema"], "v1")
        self.assertEqual(migrated["status"], "promoted")
        self.assertEqual(migrated["body"]["lesson"], "Check attribution lag")
        self.assertEqual(rows[-1][2], "knowledge")
        self.assertEqual(json.loads(rows[-1][4]), {})
        self.assertIn("did not establish", json.loads(rows[-1][5])[0])
        self.assertEqual(json.loads(rows[-1][6]), [])
        self.assertEqual(self._source_digests(Path.cwd()), sources)
        upgrade = method_upgrade.preview_upgrade(self.project)
        self.assertFalse(upgrade["ready"])
        self.assertIn("runtime v2", upgrade["conflicts"][0].lower())

        legacy_reader = PrimitiveStore(legacy, manifest["project_id"])
        self.assertEqual(len(legacy_reader.list_records()), 2)
        with self.assertRaisesRegex(ValueError, "legacy|v2"):
            legacy_reader.put(
                {
                    "id": "late",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": "late",
                    "body": {"outcome": "late", "acceptance": []},
                    "links": [],
                }
            )

    def test_journal_pins_inventory_and_every_publication_boundary_recovers(self) -> None:
        boundaries = (
            "before-journal",
            "after-runtime-database",
            "after-mapped-head:evidence-1@1",
            "after-mapped-head:evidence-1@2",
            "after-mapped-head:learning-1@1",
            "after-method",
            "after-guide",
            "after-manifest",
            "before-journal-removal",
        )
        for number, boundary in enumerate(boundaries):
            with self.subTest(boundary=boundary):
                selected = self._make_project(f"failure-{number}")
                session_store = Store(self.root / f"state-{number}")
                bound = session_store.project_session(selected)
                unbound = session_store.create(selected)
                os.environ["ASTRA_STATE_DIR"] = str(session_store.root)
                preview = preview_runtime_migration(selected)
                before = {
                    name: (selected / name).read_bytes()
                    for name in (
                        ".astra/state/work.db",
                        ".astra/method.json",
                        ".astra/METHOD.md",
                        ".astra/project.json",
                    )
                }

                def interrupt(observed: str, expected: str = boundary) -> None:
                    if observed == expected:
                        raise OSError(f"injected {expected}")

                with (
                    patch(
                        "astra_session.runtime_migration._publication_checkpoint",
                        side_effect=interrupt,
                    ),
                    self.assertRaisesRegex(OSError, "injected"),
                ):
                    apply_runtime_migration(selected, preview["expected_digest"])

                journal_path = selected / ".astra/state/.runtime-migration.json"
                if boundary == "before-journal":
                    self.assertFalse(journal_path.exists())
                    self.assertFalse((selected / ".astra/state/runtime-v2.db").exists())
                    self.assertEqual(
                        {name: (selected / name).read_bytes() for name in before}, before
                    )
                else:
                    self.assertTrue(journal_path.exists())
                    journal = json.loads(journal_path.read_text())
                    self.assertEqual(journal["schema"], "astra-runtime-migration-v2")
                    self.assertEqual(
                        journal["project_id"],
                        json.loads((selected / ".astra/project.json").read_text())[
                            "project_id"
                        ],
                    )
                    self.assertIn("source_versions", journal)
                    self.assertIn("record_heads", journal)
                    self.assertIn("sessions", journal)
                    self.assertIn("files", journal)
                    self.assertIn("cursor", journal)
                    with self.assertRaisesRegex(ValueError, "migration"):
                        project.load_project(selected)
                    with self.assertRaisesRegex(ValueError, "migration"):
                        session_store.for_launch(bound["id"])
                    self.assertEqual(
                        session_store.for_launch(unbound["id"])["method"], unbound["method"]
                    )
                recovered = apply_runtime_migration(selected, preview["expected_digest"])
                self.assertTrue(recovered["applied"])
                self.assertFalse(journal_path.exists())
                self.assertEqual(
                    (selected / ".astra/state/work.db").read_bytes(),
                    before[".astra/state/work.db"],
                )

    def test_legacy_writer_fails_closed_when_cutover_manifest_is_corrupt(self) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])
        manifest_path = self.project / ".astra/project.json"
        manifest = json.loads(manifest_path.read_text())
        legacy_writer = PrimitiveStore(
            self.project / ".astra/state/work.db", manifest["project_id"]
        )
        manifest_path.write_text("{not-json")

        with self.assertRaisesRegex(ValueError, "manifest"):
            legacy_writer.put(
                {
                    "id": "late",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": "late-after-corruption",
                    "body": {"outcome": "late", "acceptance": []},
                    "links": [],
                }
            )

    def test_primitive_store_refuses_v2_envelopes_before_cutover(self) -> None:
        v2_record = RuntimeV2ValidationTests().record()
        v2_record.update(expected_revision=0, retry_key="wrong-store")

        with self.assertRaisesRegex(ValueError, "legacy v1 contract"):
            project.primitive_store(self.project).put(v2_record)

    def test_external_owners_and_custom_policy_block_automatic_cutover(self) -> None:
        selected = self.root / "external"
        selected.mkdir()
        (selected / "learning-owner.json").write_text("{}")
        owners = selected / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "astra-owners-v1",
                    "bindings": {
                        "learning": {
                            "kind": "files",
                            "path": "learning-owner.json",
                        }
                    },
                }
            )
        )
        project.initialize(selected, owners=owners)
        load_or_create_replica(selected)

        preview = preview_runtime_migration(selected)

        self.assertFalse(preview["ready"])
        self.assertIn("learning", preview["conflicts"][0])
        self.assertEqual(
            preview["omissions"],
            [
                {
                    "surface": "external-owner",
                    "owner": "learning",
                    "reason": "unsupported-v2-owner-mapping",
                }
            ],
        )
        context = project.project_context(self.project)
        project.revise_method(
            self.project,
            context["method_revision"],
            dict(context["method"], WS05=context["method"]["WS05"] + " Custom rule."),
            "Custom v1 policy",
        )
        customized = preview_runtime_migration(self.project)
        self.assertFalse(customized["ready"])
        self.assertIn("operator-reviewed", customized["conflicts"][0])

    def test_preview_serializes_with_legacy_writers_on_the_shared_state_lock(self) -> None:
        import astra_session.runtime_migration as migration_module

        writer_entered = threading.Event()
        release_writer = threading.Event()
        preview_reached_database = threading.Event()
        store = project.primitive_store(self.project)
        real_legacy_rows = migration_module._legacy_rows

        def hold_writer() -> None:
            with store._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                writer_entered.set()
                self.assertTrue(release_writer.wait(5))

        def observed_legacy_rows(database: Path, project_id: str) -> list[dict]:
            preview_reached_database.set()
            return real_legacy_rows(database, project_id)

        with (
            patch.object(migration_module, "_legacy_rows", side_effect=observed_legacy_rows),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            writer = executor.submit(hold_writer)
            self.assertTrue(writer_entered.wait(5))
            preview = executor.submit(preview_runtime_migration, self.project)
            try:
                self.assertFalse(preview_reached_database.wait(0.25))
            finally:
                release_writer.set()
            writer.result(timeout=5)
            self.assertTrue(preview.result(timeout=5)["ready"])

    def test_tampered_recovery_journal_is_not_executable(self) -> None:
        preview = preview_runtime_migration(self.project)

        def interrupt(boundary: str) -> None:
            if boundary == "after-runtime-database":
                raise OSError("injected interruption")

        with (
            patch(
                "astra_session.runtime_migration._publication_checkpoint",
                side_effect=interrupt,
            ),
            self.assertRaisesRegex(OSError, "injected"),
        ):
            apply_runtime_migration(self.project, preview["expected_digest"])

        journal_path = self.project / ".astra/state/.runtime-migration.json"
        journal = json.loads(journal_path.read_text())
        journal["omissions"].append(
            {"surface": "tampered", "owner": "attacker", "reason": "changed"}
        )
        journal_path.write_text(json.dumps(journal))

        with self.assertRaisesRegex(ValueError, "integrity"):
            apply_runtime_migration(self.project, preview["expected_digest"])
        self.assertTrue(journal_path.exists())

    def test_maximum_legacy_identifier_has_a_bounded_migration_retry_key(self) -> None:
        selected = self.root / "maximum-id"
        selected.mkdir()
        project.initialize(selected)
        load_or_create_replica(selected)
        identity = "a" * 160
        project.primitive_store(selected).put(
            {
                "id": identity,
                "kind": "work",
                "expected_revision": 0,
                "write_key": "maximum-id",
                "body": {"outcome": "migrate", "acceptance": []},
                "links": [],
            }
        )
        preview = preview_runtime_migration(selected)

        result = apply_runtime_migration(selected, preview["expected_digest"])

        self.assertTrue(result["applied"])
        with closing(sqlite3.connect(selected / ".astra/state/runtime-v2.db")) as db:
            self.assertEqual(
                db.execute("SELECT id FROM runtime_records").fetchone()[0], identity
            )

    def test_cli_is_preview_by_default_and_apply_requires_exact_digest(self) -> None:
        with patch("astra_session.project_cli.current_project", return_value=self.project):
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(["--state-dir", str(self.state_root), "runtime", "migrate"]), 0
                )
            preview = json.loads(output.getvalue())
            self.assertFalse((self.project / ".astra/state/runtime-v2.db").exists())
            self.assertEqual(
                main(
                    [
                        "--state-dir",
                        str(self.state_root),
                        "runtime",
                        "migrate",
                        "--apply",
                    ]
                ),
                1,
            )
            with redirect_stdout(StringIO()):
                self.assertEqual(
                    main(
                        [
                            "--state-dir",
                            str(self.state_root),
                            "runtime",
                            "migrate",
                            "--apply",
                            "--expected-digest",
                            preview["expected_digest"],
                        ]
                    ),
                    0,
                )


if __name__ == "__main__":
    unittest.main()
