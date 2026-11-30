from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import counterfoil_session.launch as launch_module
from counterfoil_session import method_upgrade, project
from counterfoil_session.cli import main
from counterfoil_session.launch import launch
from counterfoil_session.primitives import PrimitiveStore
from counterfoil_session.replica import load_or_create_replica
from counterfoil_session.runtime_contracts import InvocationPrincipal, ProjectionSourceKind
from counterfoil_session.runtime_migration import (
    apply_runtime_migration,
    preview_runtime_migration,
)
from counterfoil_session.runtime_records import validate_v2_record
from counterfoil_session.runtime_store import RuntimeStore
from counterfoil_session.store import Store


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

    def test_non_string_json_keys_are_rejected_before_serialization(self) -> None:
        for field, value in (
            ("body", {"nested": {1: "silently-coerced"}}),
            ("applicability", {1: "silently-coerced"}),
            ("legacy", {"nested": {1: "silently-coerced"}}),
        ):
            invalid = self.record()
            invalid[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "strings"):
                validate_v2_record(invalid)


class RuntimeMigrationTests(unittest.TestCase):
    def test_migrated_launch_holds_runtime_read_guard_through_process_creation(
        self,
    ) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])
        state = self.project / ".counterfoil/state"
        observations: list[tuple[str, bool]] = []

        def observe(label: str) -> None:
            directory = os.open(state, os.O_RDONLY | os.O_NOFOLLOW)
            guarded = False
            try:
                try:
                    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    guarded = True
                else:
                    fcntl.flock(directory, fcntl.LOCK_UN)
            finally:
                os.close(directory)
            observations.append((label, guarded))

        original_budget = launch_module._context_budget
        original_snapshot = launch_module._persist_instruction_snapshot
        original_update = self.bound_store.update
        original_popen = launch_module.subprocess.Popen

        def budget(*args: object, **kwargs: object) -> object:
            observe("context")
            return original_budget(*args, **kwargs)

        def snapshot(*args: object, **kwargs: object) -> object:
            observe("snapshot")
            return original_snapshot(*args, **kwargs)

        def update(*args: object, **kwargs: object) -> object:
            observe("session")
            return original_update(*args, **kwargs)

        def popen(*args: object, **kwargs: object) -> object:
            observe("process")
            return original_popen(*args, **kwargs)

        with (
            patch(
                "counterfoil_session.launch._resolved_provider_command",
                return_value=[sys.executable, "-c", "pass"],
            ),
            patch("counterfoil_session.launch._context_budget", side_effect=budget),
            patch(
                "counterfoil_session.launch._persist_instruction_snapshot",
                side_effect=snapshot,
            ),
            patch.object(self.bound_store, "update", side_effect=update),
            patch("counterfoil_session.launch.subprocess.Popen", side_effect=popen),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(launch(self.bound_store, self.bound["id"], "codex"), 0)

        observed: dict[str, bool] = {}
        for label, guarded in observations:
            observed.setdefault(label, guarded)
        self.assertTrue(observed["context"])
        self.assertTrue(observed["snapshot"])
        self.assertTrue(observed["session"])
        self.assertTrue(observed["process"])

    def test_runtime_writer_waits_until_native_process_creation_returns(self) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])
        registry = project.load_runtime_registry(self.project)
        address = registry.project_runtime().address
        attempted = threading.Event()
        completed = threading.Event()
        writer: threading.Thread | None = None

        def write_contract() -> None:
            attempted.set()
            registry.store.save_projection_contract_source(
                address,
                ProjectionSourceKind.METHOD,
                "project-method",
                '{"changed":"after-process-handoff"}',
            )
            completed.set()

        original_budget = launch_module._context_budget

        def budget(*args: object, **kwargs: object) -> object:
            nonlocal writer
            writer = threading.Thread(target=write_contract)
            writer.start()
            return original_budget(*args, **kwargs)

        class Child:
            pid = os.getpid()

            @staticmethod
            def wait() -> int:
                return 0

        def popen(*args: object, **kwargs: object) -> Child:
            self.assertTrue(attempted.wait(2))
            self.assertFalse(completed.is_set())
            return Child()

        with (
            patch(
                "counterfoil_session.launch._resolved_provider_command",
                return_value=[sys.executable, "-c", "pass"],
            ),
            patch("counterfoil_session.launch._context_budget", side_effect=budget),
            patch("counterfoil_session.launch.subprocess.Popen", side_effect=popen),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(launch(self.bound_store, self.bound["id"], "gemini"), 0)

        self.assertIsNotNone(writer)
        writer.join(2)
        self.assertFalse(writer.is_alive())
        self.assertTrue(completed.is_set())
        receipt = self.bound_store.read(self.bound["id"])["launches"][0]
        principal = InvocationPrincipal.from_dict(
            {
                key: self.bound_store.for_launch(self.bound["id"])["runtime_invocation"][key]
                for key in ("agent_id", "invocation_id", "permitted_scopes", "owner_refs")
            }
        )
        view = registry.store.for_invocation(address, principal)
        self.assertFalse(view.projection_is_fresh(receipt["runtime_projection_id"]))

    def test_popen_failure_releases_runtime_guard_and_retains_failed_receipt(self) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])
        registry = project.load_runtime_registry(self.project)
        address = registry.project_runtime().address
        attempted = threading.Event()
        completed = threading.Event()
        writer: threading.Thread | None = None
        original_budget = launch_module._context_budget

        def write_contract() -> None:
            attempted.set()
            registry.store.save_projection_contract_source(
                address,
                ProjectionSourceKind.MANIFEST,
                "project-manifest",
                '{"changed":"after-failed-handoff"}',
            )
            completed.set()

        def budget(*args: object, **kwargs: object) -> object:
            nonlocal writer
            writer = threading.Thread(target=write_contract)
            writer.start()
            return original_budget(*args, **kwargs)

        def popen(*args: object, **kwargs: object) -> object:
            self.assertTrue(attempted.wait(2))
            self.assertFalse(completed.is_set())
            raise OSError("injected process creation failure")

        with (
            patch(
                "counterfoil_session.launch._resolved_provider_command",
                return_value=[sys.executable, "-c", "pass"],
            ),
            patch("counterfoil_session.launch._context_budget", side_effect=budget),
            patch("counterfoil_session.launch.subprocess.Popen", side_effect=popen),
            redirect_stderr(StringIO()),
            self.assertRaisesRegex(OSError, "injected process"),
        ):
            launch(self.bound_store, self.bound["id"], "gemini")

        self.assertIsNotNone(writer)
        writer.join(2)
        self.assertFalse(writer.is_alive())
        self.assertTrue(completed.is_set())
        receipt = self.bound_store.read(self.bound["id"])["launches"][0]
        self.assertEqual(receipt["status"], "launch-failed")
        self.assertTrue(Path(receipt["instruction_snapshot"]).is_file())
        self.assertFalse(receipt["instructions_supplied"])

    def test_projection_stale_before_guard_entry_creates_no_launch_artifacts(self) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])
        registry = project.load_runtime_registry(self.project)
        address = registry.project_runtime().address
        original_build = launch_module.ProjectionBuilder.build
        popen_calls = 0

        def build(*args: object, **kwargs: object) -> object:
            built = original_build(*args, **kwargs)
            registry.store.save_projection_contract_source(
                address,
                ProjectionSourceKind.METHOD,
                "project-method",
                '{"changed":"before-guard-entry"}',
            )
            return built

        def popen(*args: object, **kwargs: object) -> object:
            nonlocal popen_calls
            popen_calls += 1
            raise AssertionError("stale launch must not create a process")

        snapshots = self.bound_store.directory(self.bound["id"]) / "launch-snapshots"
        before = set(snapshots.glob("*")) if snapshots.exists() else set()
        with (
            patch.object(
                launch_module.ProjectionBuilder,
                "build",
                autospec=True,
                side_effect=build,
            ),
            patch(
                "counterfoil_session.launch._resolved_provider_command",
                return_value=[sys.executable, "-c", "pass"],
            ),
            patch("counterfoil_session.launch.subprocess.Popen", side_effect=popen),
            self.assertRaisesRegex(ValueError, "stale"),
        ):
            launch(self.bound_store, self.bound["id"], "gemini")

        after = set(snapshots.glob("*")) if snapshots.exists() else set()
        self.assertEqual(popen_calls, 0)
        self.assertEqual(self.bound_store.read(self.bound["id"])["launches"], [])
        self.assertEqual(after, before)

    def test_first_post_migration_launch_creates_runtime_authority_and_projection(
        self,
    ) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])

        refreshed = self.bound_store.for_launch(self.bound["id"])
        authority = refreshed["runtime_invocation"]
        self.assertEqual(authority["agent_id"], None)
        self.assertEqual(authority["invocation_id"], f"launch:{self.bound['id']}")
        self.assertEqual(
            authority["permitted_scopes"],
            ["entity-specific", "invocation-specific", "project-common"],
        )
        self.assertEqual(authority["input_byte_budget"], 256_000)
        registry = project.load_runtime_registry(self.project)
        principal = InvocationPrincipal.from_dict(
            {
                key: authority[key]
                for key in (
                    "agent_id",
                    "invocation_id",
                    "permitted_scopes",
                    "owner_refs",
                )
            }
        )
        saved = registry.store.for_invocation(registry.project_runtime().address, principal)
        self.assertEqual(saved.principal, principal)
        self.assertEqual(self.bound_store.read(self.bound["id"])["launches"], [])
        with registry.store.transaction() as database:
            self.assertEqual(
                database.execute(
                    "SELECT count(*) FROM runtime_invocations WHERE invocation_id=?",
                    (principal.invocation_id,),
                ).fetchone()[0],
                1,
            )

        with ThreadPoolExecutor(max_workers=4) as executor:
            concurrent = list(
                executor.map(
                    self.bound_store.for_launch,
                    [self.bound["id"]] * 4,
                )
            )
        self.assertTrue(all(item["runtime_invocation"] == authority for item in concurrent))
        with registry.store.transaction() as database:
            self.assertEqual(
                database.execute(
                    "SELECT count(*) FROM runtime_invocations WHERE invocation_id=?",
                    (principal.invocation_id,),
                ).fetchone()[0],
                1,
            )

        with (
            patch(
                "counterfoil_session.launch._resolved_provider_command",
                return_value=[sys.executable, "-c", "pass"],
            ),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(launch(self.bound_store, self.bound["id"], "codex"), 0)

        receipt = self.bound_store.read(self.bound["id"])["launches"][0]
        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text())
        self.assertIsNotNone(receipt["runtime_projection_id"])
        self.assertEqual(
            receipt["runtime_projection_digest"],
            snapshot["runtime_projection"]["digest"],
        )
        self.assertTrue(snapshot["prompt"].startswith("COUNTERFOIL_RUNTIME_PROJECTION_V1\n"))

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state_root = self.root / "sessions"
        prior = os.environ.get("COUNTERFOIL_STATE_DIR")
        os.environ["COUNTERFOIL_STATE_DIR"] = str(self.state_root)
        self.addCleanup(self._restore_environment, prior)
        self.project = self._make_project("project")
        self.bound_store = Store(self.state_root)
        self.bound = self.bound_store.project_session(self.project)
        self.unbound = self.bound_store.create(self.project)

    def _restore_environment(self, prior: str | None) -> None:
        if prior is None:
            os.environ.pop("COUNTERFOIL_STATE_DIR", None)
        else:
            os.environ["COUNTERFOIL_STATE_DIR"] = prior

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
        database = selected / ".counterfoil/state/work.db"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "CREATE TABLE counterfoil_assessments(id TEXT PRIMARY KEY, project_id TEXT, "
                "work_ref TEXT, created_at TEXT, digest TEXT, receipt TEXT)"
            )
            db.execute(
                "CREATE TABLE counterfoil_assessment_reviews(assessment_id TEXT PRIMARY KEY, "
                "project_id TEXT, digest TEXT, receipt TEXT)"
            )
            db.execute(
                "INSERT INTO counterfoil_assessments VALUES (?, ?, ?, ?, ?, ?)",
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
                "INSERT INTO counterfoil_assessment_reviews VALUES (?, ?, ?, ?)",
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
        legacy = self.project / ".counterfoil/state/work.db"
        legacy_bytes = legacy.read_bytes()
        with closing(sqlite3.connect(legacy)) as db:
            exact_body = db.execute(
                "SELECT body FROM records WHERE id='learning-1' AND revision=1"
            ).fetchone()[0]
            exact_record = next(
                row[0]
                for row in db.execute("SELECT result FROM writes")
                if json.loads(row[0])["id"] == "learning-1"
            )
        sources = self._source_digests(Path.cwd())
        preview = preview_runtime_migration(self.project)

        self.assertTrue(preview["ready"], preview)
        self.assertEqual(len(preview["expected_digest"]), 64)
        self.assertEqual(preview["record_revisions"], 3)
        self.assertEqual(len(preview["record_heads"]), 2)
        self.assertEqual(len(preview["planned_records"]), 3)
        self.assertEqual(len(preview["planned_edges"]), 1)
        self.assertIn("edge:learning-1@1:supported-by:evidence-1", preview["publication_order"])
        self.assertIn("cutover-receipt", preview["publication_order"])
        replica_raw = (self.project / ".counterfoil/state/replica.json").read_bytes()
        self.assertEqual(preview["replica"]["bytes"], replica_raw.decode("utf-8"))
        self.assertEqual(preview["replica"]["size"], len(replica_raw))
        self.assertEqual(preview["replica"]["digest"], hashlib.sha256(replica_raw).hexdigest())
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
        self.assertFalse((self.project / ".counterfoil/state/runtime-v2.db").exists())
        self.assertFalse((self.project / ".counterfoil/state/.runtime-migration.json").exists())
        self.assertEqual(legacy.read_bytes(), legacy_bytes)

        with self.assertRaisesRegex(ValueError, "digest"):
            apply_runtime_migration(self.project, "0" * 64)
        result = apply_runtime_migration(self.project, preview["expected_digest"])

        self.assertTrue(result["applied"])
        self.assertEqual(legacy.read_bytes(), legacy_bytes)
        self.assertFalse((self.project / ".counterfoil/state/.runtime-migration.json").exists())
        manifest = project.load_project(self.project)
        self.assertEqual(manifest["runtime_contract"]["schema"], "counterfoil-runtime-v2")
        self.assertEqual(
            manifest["runtime_contract"]["database"], ".counterfoil/state/runtime-v2.db"
        )
        self.assertEqual(manifest["runtime_contract"]["legacy_database"], manifest["database"])
        rebound = self.bound_store.for_launch(self.bound["id"])
        retained = self.bound_store.for_launch(self.unbound["id"])
        self.assertEqual(rebound["runtime_contract"], manifest["runtime_contract"])
        self.assertGreater(rebound["method_revision"], self.bound["method_revision"])
        self.assertNotEqual(rebound["method_digest"], self.bound["method_digest"])
        self.assertNotIn("runtime_contract", retained)
        self.assertEqual(retained["method"], self.unbound["method"])
        self.assertEqual(retained["method_revision"], self.unbound["method_revision"])
        self.assertNotIn(
            "promotion", (self.project / ".counterfoil/METHOD.md").read_text().lower()
        )
        self.assertNotIn(
            "candidate", json.dumps(project.project_context(self.project)["method"]).lower()
        )

        with closing(sqlite3.connect(self.project / ".counterfoil/state/runtime-v2.db")) as db:
            rows = db.execute(
                "SELECT id, revision, semantic_class, provenance, applicability, "
                "uncertainty, corrections, legacy FROM runtime_records "
                "ORDER BY sequence"
            ).fetchall()
            metadata = dict(db.execute("SELECT key, value FROM runtime_meta"))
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
        self.assertEqual(migrated["source_body_bytes"], exact_body)
        self.assertEqual(
            migrated["source_body_digest"], hashlib.sha256(exact_body.encode()).hexdigest()
        )
        self.assertEqual(migrated["source_record_bytes"], exact_record)
        self.assertEqual(
            migrated["source_record_digest"], hashlib.sha256(exact_record.encode()).hexdigest()
        )
        self.assertEqual(rows[-1][2], "knowledge")
        self.assertEqual(json.loads(rows[-1][4]), {})
        self.assertIn("did not establish", json.loads(rows[-1][5])[0])
        self.assertEqual(json.loads(rows[-1][6]), [])
        receipt = json.loads(metadata["migration_receipt"])
        self.assertEqual(receipt["status"], "complete")
        self.assertEqual(receipt["plan_digest"], preview["expected_digest"])
        self.assertEqual(receipt["runtime_id"], preview["runtime_id"])
        self.assertEqual(receipt["record_revisions"], 3)
        self.assertEqual(receipt["edge_count"], 1)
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
            "after-mapped-edge:learning-1@1:supported-by:evidence-1",
            "after-cutover-receipt",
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
                os.environ["COUNTERFOIL_STATE_DIR"] = str(session_store.root)
                preview = preview_runtime_migration(selected)
                before = {
                    name: (selected / name).read_bytes()
                    for name in (
                        ".counterfoil/state/work.db",
                        ".counterfoil/method.json",
                        ".counterfoil/METHOD.md",
                        ".counterfoil/project.json",
                    )
                }

                def interrupt(observed: str, expected: str = boundary) -> None:
                    if observed == expected:
                        raise OSError(f"injected {expected}")

                with (
                    patch(
                        "counterfoil_session.runtime_migration._publication_checkpoint",
                        side_effect=interrupt,
                    ),
                    self.assertRaisesRegex(OSError, "injected"),
                ):
                    apply_runtime_migration(selected, preview["expected_digest"])

                journal_path = selected / ".counterfoil/state/.runtime-migration.json"
                if boundary == "before-journal":
                    self.assertFalse(journal_path.exists())
                    self.assertFalse((selected / ".counterfoil/state/runtime-v2.db").exists())
                    self.assertEqual(
                        {name: (selected / name).read_bytes() for name in before}, before
                    )
                else:
                    self.assertTrue(journal_path.exists())
                    journal = json.loads(journal_path.read_text())
                    self.assertEqual(journal["schema"], "counterfoil-runtime-migration-v2")
                    self.assertEqual(
                        journal["project_id"],
                        json.loads((selected / ".counterfoil/project.json").read_text())[
                            "project_id"
                        ],
                    )
                    self.assertIn("source_versions", journal)
                    self.assertIn("record_heads", journal)
                    self.assertIn("planned_records", journal)
                    self.assertIn("planned_edges", journal)
                    self.assertIn("sessions", journal)
                    self.assertIn("files", journal)
                    self.assertIn("cursor", journal)
                    with closing(
                        sqlite3.connect(selected / ".counterfoil/state/runtime-v2.db")
                    ) as runtime_db:
                        runtime_metadata = dict(
                            runtime_db.execute("SELECT key, value FROM runtime_meta")
                        )
                    if boundary in {
                        "after-runtime-database",
                        "after-mapped-head:evidence-1@1",
                        "after-mapped-head:evidence-1@2",
                        "after-mapped-head:learning-1@1",
                        "after-mapped-edge:learning-1@1:supported-by:evidence-1",
                    }:
                        self.assertNotIn("legacy_writer", runtime_metadata)
                        self.assertNotIn("migration_receipt", runtime_metadata)
                    else:
                        self.assertEqual(
                            runtime_metadata["legacy_writer"],
                            "disabled-by-runtime-v2-cutover",
                        )
                        self.assertEqual(
                            json.loads(runtime_metadata["migration_receipt"])["status"],
                            "complete",
                        )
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
                    (selected / ".counterfoil/state/work.db").read_bytes(),
                    before[".counterfoil/state/work.db"],
                )

    def test_recovery_verifies_published_record_and_edge_prefixes(self) -> None:
        for number, (boundary, mutation) in enumerate(
            (
                (
                    "after-mapped-head:learning-1@1",
                    "UPDATE runtime_records SET body='{}' WHERE id='evidence-1' AND revision=1",
                ),
                (
                    "after-mapped-edge:learning-1@1:supported-by:evidence-1",
                    "UPDATE runtime_edges SET body='{}' WHERE sequence=1",
                ),
                (
                    "after-guide",
                    "DELETE FROM runtime_records WHERE id='evidence-1' AND revision=1",
                ),
                (
                    "after-guide",
                    "UPDATE runtime_retries SET result_json='{}' "
                    "WHERE retry_key=(SELECT retry_key FROM runtime_retries ORDER BY retry_key "
                    "LIMIT 1)",
                ),
            )
        ):
            with self.subTest(boundary=boundary):
                selected = self._make_project(f"target-tamper-{number}")
                session_root = self.root / f"target-tamper-sessions-{number}"
                preview = preview_runtime_migration(selected, session_root=session_root)

                def interrupt(observed: str, expected: str = boundary) -> None:
                    if observed == expected:
                        raise OSError(f"injected {expected}")

                with (
                    patch(
                        "counterfoil_session.runtime_migration._publication_checkpoint",
                        side_effect=interrupt,
                    ),
                    self.assertRaisesRegex(OSError, "injected"),
                ):
                    apply_runtime_migration(
                        selected,
                        preview["expected_digest"],
                        session_root=session_root,
                    )
                with closing(
                    sqlite3.connect(selected / ".counterfoil/state/runtime-v2.db")
                ) as db:
                    db.execute(mutation)
                    db.commit()

                with self.assertRaisesRegex(ValueError, "[Pp]ublished runtime|logical target"):
                    apply_runtime_migration(
                        selected,
                        preview["expected_digest"],
                        session_root=session_root,
                    )

    def test_paired_record_and_retry_timestamp_tampering_fails_closed(self) -> None:
        for number, boundary in enumerate(
            (
                "after-mapped-edge:learning-1@1:supported-by:evidence-1",
                "after-cutover-receipt",
            )
        ):
            with self.subTest(boundary=boundary):
                selected = self._make_project(f"timestamp-tamper-{number}")
                session_root = self.root / f"timestamp-tamper-sessions-{number}"
                preview = preview_runtime_migration(selected, session_root=session_root)

                def interrupt(observed: str, expected: str = boundary) -> None:
                    if observed == expected:
                        raise OSError(f"injected {expected}")

                with (
                    patch(
                        "counterfoil_session.runtime_migration._publication_checkpoint",
                        side_effect=interrupt,
                    ),
                    self.assertRaisesRegex(OSError, "injected"),
                ):
                    apply_runtime_migration(
                        selected,
                        preview["expected_digest"],
                        session_root=session_root,
                    )
                runtime_path = selected / ".counterfoil/state/runtime-v2.db"
                with closing(sqlite3.connect(runtime_path)) as database, database:
                    retry_key, result_json = database.execute(
                        "SELECT retry_key, result_json FROM runtime_retries "
                        "ORDER BY retry_key LIMIT 1"
                    ).fetchone()
                    result = json.loads(result_json)
                    result["recorded_at"] = "2099-01-01T00:00:00+00:00"
                    database.execute(
                        "UPDATE runtime_records SET recorded_at=? WHERE id=? AND revision=?",
                        (result["recorded_at"], result["id"], result["revision"]),
                    )
                    database.execute(
                        "UPDATE runtime_retries SET result_json=? WHERE retry_key=?",
                        (
                            json.dumps(result, separators=(",", ":"), sort_keys=True),
                            retry_key,
                        ),
                    )

                with self.assertRaisesRegex(ValueError, "record|retry|target"):
                    apply_runtime_migration(
                        selected,
                        preview["expected_digest"],
                        session_root=session_root,
                    )

    def test_replica_identity_is_directory_bound_pinned_and_rechecked_pre_manifest(
        self,
    ) -> None:
        identity_path = self.project / ".counterfoil/state/replica.json"
        copied = json.loads(identity_path.read_text())
        copied["directory"]["inode"] += 1
        identity_path.write_text(json.dumps(copied))
        identity_path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "Copied private replica identity"):
            preview_runtime_migration(self.project)

        selected = self._make_project("replica-pre-manifest")
        session_root = self.root / "replica-pre-manifest-sessions"
        preview = preview_runtime_migration(selected, session_root=session_root)
        replica_path = selected / ".counterfoil/state/replica.json"

        def replace_replica(boundary: str) -> None:
            if boundary != "after-guide":
                return
            value = json.loads(replica_path.read_text())
            value["replica_id"] = str(uuid.uuid4())
            replica_path.write_text(json.dumps(value))
            replica_path.chmod(0o600)

        with (
            patch(
                "counterfoil_session.runtime_migration._publication_checkpoint",
                side_effect=replace_replica,
            ),
            self.assertRaisesRegex(ValueError, "Replica identity changed"),
        ):
            apply_runtime_migration(
                selected,
                preview["expected_digest"],
                session_root=session_root,
            )
        self.assertTrue((selected / ".counterfoil/state/.runtime-migration.json").exists())
        self.assertNotIn(
            "runtime_contract", json.loads((selected / ".counterfoil/project.json").read_text())
        )

    def test_recovery_requires_the_exact_pinned_replica_bytes(self) -> None:
        selected = self._make_project("replica-recovery")
        session_root = self.root / "replica-recovery-sessions"
        preview = preview_runtime_migration(selected, session_root=session_root)

        def interrupt(boundary: str) -> None:
            if boundary == "after-runtime-database":
                raise OSError("injected interruption")

        with (
            patch(
                "counterfoil_session.runtime_migration._publication_checkpoint",
                side_effect=interrupt,
            ),
            self.assertRaisesRegex(OSError, "injected"),
        ):
            apply_runtime_migration(
                selected,
                preview["expected_digest"],
                session_root=session_root,
            )
        replica_path = selected / ".counterfoil/state/replica.json"
        replica_path.write_text(
            json.dumps(json.loads(replica_path.read_text()), indent=2) + "\n"
        )
        replica_path.chmod(0o600)

        with self.assertRaisesRegex(ValueError, "Replica identity bytes changed"):
            apply_runtime_migration(
                selected,
                preview["expected_digest"],
                session_root=session_root,
            )

    def test_legacy_writer_fails_closed_when_cutover_manifest_is_corrupt(self) -> None:
        preview = preview_runtime_migration(self.project)
        apply_runtime_migration(self.project, preview["expected_digest"])
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        legacy_writer = PrimitiveStore(
            self.project / ".counterfoil/state/work.db", manifest["project_id"]
        )
        manifest_path.write_text("{not-json")

        with self.assertRaisesRegex(ValueError, "manifest|cutover"):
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

    def test_durable_cutover_marker_blocks_legacy_writes_without_a_manifest(self) -> None:
        for number, replacement in enumerate((None, "symlink", "corrupt")):
            with self.subTest(replacement=replacement):
                selected = self._make_project(f"missing-manifest-{number}")
                session_root = self.root / f"missing-manifest-sessions-{number}"
                preview = preview_runtime_migration(selected, session_root=session_root)
                apply_runtime_migration(
                    selected,
                    preview["expected_digest"],
                    session_root=session_root,
                )
                manifest_path = selected / ".counterfoil/project.json"
                manifest = json.loads(manifest_path.read_text())
                runtime_store = RuntimeStore(
                    selected / ".counterfoil/state/runtime-v2.db",
                    manifest["project_id"],
                    preview["replica_id"],
                )
                with runtime_store.transaction(write=True) as database:
                    database.execute(
                        "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            f"runtime:entity-{number}",
                            f"entity-{number}",
                            "evergreen",
                            '{"owner_ref":"owner:fixture"}',
                            "active",
                            "2026-09-22T12:00:00+00:00",
                        ),
                    )
                    database.execute(
                        "INSERT INTO runtime_structure VALUES (?, ?, ?, ?)",
                        (f"runtime:entity-{number}", preview["runtime_id"], 1, 0),
                    )
                    runtime_store.put_record_in_transaction(
                        database,
                        {
                            "id": f"post-cutover-{number}",
                            "runtime_id": preview["runtime_id"],
                            "expected_revision": 0,
                            "retry_key": f"post-cutover-{number}",
                            "scope": "project-common",
                            "semantic_class": "information",
                            "provenance": [],
                            "applicability": {},
                            "uncertainty": [],
                            "corrections": [],
                            "body": {"kind": "post-cutover"},
                        },
                    )
                manifest_path.unlink()
                if replacement == "symlink":
                    target = self.root / f"foreign-manifest-{number}.json"
                    target.write_text(json.dumps(manifest))
                    manifest_path.symlink_to(target)
                elif replacement == "corrupt":
                    manifest_path.write_text("{not-json")
                legacy_writer = PrimitiveStore(
                    selected / ".counterfoil/state/work.db", manifest["project_id"]
                )

                with self.assertRaisesRegex(ValueError, "cutover|legacy v1"):
                    legacy_writer.put(
                        {
                            "id": "late",
                            "kind": "work",
                            "expected_revision": 0,
                            "write_key": f"late-{number}",
                            "body": {"outcome": "late", "acceptance": []},
                            "links": [],
                        }
                    )

    def test_missing_manifest_without_cutover_marker_does_not_disable_v1(self) -> None:
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest_path.unlink()
        legacy_writer = PrimitiveStore(
            self.project / ".counterfoil/state/work.db", manifest["project_id"]
        )

        saved = legacy_writer.put(
            {
                "id": "still-v1",
                "kind": "work",
                "expected_revision": 0,
                "write_key": "still-v1",
                "body": {"outcome": "legacy", "acceptance": []},
                "links": [],
            }
        )

        self.assertEqual(saved["id"], "still-v1")

    def test_missing_or_mismatched_project_entity_is_not_cutover_proof(self) -> None:
        mutations = (
            "DELETE FROM runtime_entities WHERE kind='project'",
            "UPDATE runtime_entities SET owner_json='{}' WHERE kind='project'",
        )
        for number, mutation in enumerate(mutations):
            with self.subTest(mutation=mutation):
                selected = self._make_project(f"invalid-cutover-entity-{number}")
                session_root = self.root / f"invalid-cutover-entity-sessions-{number}"
                preview = preview_runtime_migration(selected, session_root=session_root)
                apply_runtime_migration(
                    selected,
                    preview["expected_digest"],
                    session_root=session_root,
                )
                manifest_path = selected / ".counterfoil/project.json"
                manifest = json.loads(manifest_path.read_text())
                with (
                    closing(
                        sqlite3.connect(selected / ".counterfoil/state/runtime-v2.db")
                    ) as database,
                    database,
                ):
                    database.execute(mutation)
                manifest_path.unlink()
                legacy_writer = PrimitiveStore(
                    selected / ".counterfoil/state/work.db", manifest["project_id"]
                )

                saved = legacy_writer.put(
                    {
                        "id": f"still-v1-invalid-entity-{number}",
                        "kind": "work",
                        "expected_revision": 0,
                        "write_key": f"still-v1-invalid-entity-{number}",
                        "body": {"outcome": "legacy", "acceptance": []},
                        "links": [],
                    }
                )

                self.assertEqual(saved["id"], f"still-v1-invalid-entity-{number}")

    def test_empty_runtime_schema_and_marker_are_not_durable_cutover_evidence(self) -> None:
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        replica = load_or_create_replica(self.project)
        runtime_path = self.project / ".counterfoil/state/runtime-v2.db"
        RuntimeStore(
            runtime_path,
            manifest["project_id"],
            replica.replica_id,
            migration_owner=True,
        ).initialize_empty_for_migration()
        with closing(sqlite3.connect(runtime_path)) as database:
            with database:
                database.execute(
                    "INSERT INTO runtime_meta(key, value) VALUES (?, ?)",
                    ("legacy_writer", "disabled-by-runtime-v2-cutover"),
                )
        manifest_path.unlink()
        legacy_writer = PrimitiveStore(
            self.project / ".counterfoil/state/work.db", manifest["project_id"]
        )

        saved = legacy_writer.put(
            {
                "id": "still-v1-with-forged-marker",
                "kind": "work",
                "expected_revision": 0,
                "write_key": "still-v1-with-forged-marker",
                "body": {"outcome": "legacy", "acceptance": []},
                "links": [],
            }
        )

        self.assertEqual(saved["id"], "still-v1-with-forged-marker")

    def test_forged_complete_empty_runtime_receipt_does_not_disable_v1(self) -> None:
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        replica = load_or_create_replica(self.project)
        runtime_id = f"runtime:{replica.replica_id}"
        created_at = "2026-09-22T00:00:00+00:00"
        runtime_path = self.project / ".counterfoil/state/runtime-v2.db"
        RuntimeStore(
            runtime_path,
            manifest["project_id"],
            replica.replica_id,
            migration_owner=True,
        ).initialize_empty_for_migration()
        legacy_bytes = (self.project / ".counterfoil/state/work.db").read_bytes()
        empty_digest = hashlib.sha256(b"[]").hexdigest()
        receipt = {
            "schema": "counterfoil-runtime-v2-cutover-receipt",
            "status": "complete",
            "plan_digest": "0" * 64,
            "project_id": manifest["project_id"],
            "replica_id": replica.replica_id,
            "runtime_id": runtime_id,
            "entity_created_at": created_at,
            "record_revisions": 0,
            "edge_count": 0,
            "legacy_database_bytes": len(legacy_bytes),
            "legacy_database_digest": hashlib.sha256(legacy_bytes).hexdigest(),
            "target_evidence": {
                surface: {"count": 0, "digest": empty_digest}
                for surface in (
                    "records",
                    "heads",
                    "authorities",
                    "retries",
                    "edges",
                )
            },
        }
        with closing(sqlite3.connect(runtime_path)) as database, database:
            database.execute(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    runtime_id,
                    manifest["project_id"],
                    "project",
                    '{"manifest":".counterfoil/project.json"}',
                    "active",
                    created_at,
                ),
            )
            database.executemany(
                "INSERT INTO runtime_meta(key, value) VALUES (?, ?)",
                (
                    ("legacy_writer", "disabled-by-runtime-v2-cutover"),
                    (
                        "migration_receipt",
                        json.dumps(receipt, separators=(",", ":"), sort_keys=True),
                    ),
                ),
            )
        manifest_path.unlink()
        legacy_writer = PrimitiveStore(
            self.project / ".counterfoil/state/work.db", manifest["project_id"]
        )

        saved = legacy_writer.put(
            {
                "id": "still-v1-after-complete-forgery",
                "kind": "work",
                "expected_revision": 0,
                "write_key": "still-v1-after-complete-forgery",
                "body": {"outcome": "legacy", "acceptance": []},
                "links": [],
            }
        )

        self.assertEqual(saved["id"], "still-v1-after-complete-forgery")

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
                    "schema": "counterfoil-owners-v1",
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

    def test_malformed_or_unsafe_raw_session_files_block_preview_explicitly(self) -> None:
        malformed = self.state_root / "sessions/malformed/session.json"
        malformed.parent.mkdir(parents=True)
        malformed.write_text("{not-json")
        unsafe = self.state_root / "sessions/unsafe/session.json"
        unsafe.parent.mkdir(parents=True)
        unsafe.symlink_to(malformed)

        preview = preview_runtime_migration(self.project)

        self.assertFalse(preview["ready"])
        session_omissions = [
            omission
            for omission in preview["omissions"]
            if omission["surface"] == "saved-session"
        ]
        self.assertEqual(
            {omission["path"] for omission in session_omissions},
            {
                "sessions/malformed/session.json",
                "sessions/unsafe/session.json",
            },
        )
        self.assertTrue(
            all(omission["reason"] in {"malformed", "unsafe"} for omission in session_omissions)
        )
        self.assertTrue(
            any("saved session" in conflict.lower() for conflict in preview["conflicts"])
        )

    def test_unreadable_raw_session_file_is_an_explicit_blocking_omission(self) -> None:
        unreadable = self.state_root / "sessions/unreadable/session.json"
        unreadable.parent.mkdir(parents=True)
        unreadable.write_text("{}")
        original_read_bytes = Path.read_bytes

        def refuse_selected(path: Path) -> bytes:
            if path == unreadable:
                raise PermissionError("injected unreadable session")
            return original_read_bytes(path)

        with patch("pathlib.Path.read_bytes", new=refuse_selected):
            preview = preview_runtime_migration(self.project)

        self.assertFalse(preview["ready"])
        self.assertIn(
            {
                "surface": "saved-session",
                "path": "sessions/unreadable/session.json",
                "reason": "unreadable",
            },
            preview["omissions"],
        )

    def test_incomplete_and_stale_session_directories_are_blocking_omissions(self) -> None:
        incomplete = self.state_root / "sessions/incomplete"
        incomplete.mkdir(parents=True)
        stale = self.state_root / "sessions/stale/session.json"
        stale.parent.mkdir(parents=True)
        stale.write_text(
            json.dumps(
                {
                    "id": "stale",
                    "project": str(self.root / "deleted-project"),
                    "method_revision": 1,
                }
            )
        )
        not_a_project = self.root / "not-a-project"
        not_a_project.write_text("not a directory")
        invalid = self.state_root / "sessions/not-directory/session.json"
        invalid.parent.mkdir(parents=True)
        invalid.write_text(
            json.dumps(
                {
                    "id": "not-directory",
                    "project": str(not_a_project),
                    "method_revision": 1,
                }
            )
        )
        unrelated_project = self.root / "unrelated-project"
        unrelated_project.mkdir()
        unrelated = self.state_root / "sessions/unrelated/session.json"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text(
            json.dumps(
                {
                    "id": "unrelated",
                    "project": str(unrelated_project),
                    "method_revision": 1,
                }
            )
        )

        preview = preview_runtime_migration(self.project)

        self.assertFalse(preview["ready"])
        session_omissions = {
            (omission["path"], omission["reason"])
            for omission in preview["omissions"]
            if omission["surface"] == "saved-session"
        }
        self.assertEqual(
            session_omissions,
            {
                ("sessions/incomplete/session.json", "incomplete"),
                ("sessions/not-directory/session.json", "unresolved-project"),
                ("sessions/stale/session.json", "unresolved-project"),
            },
        )

    def test_session_mutation_waits_until_manifest_publication_finishes(self) -> None:
        preview = preview_runtime_migration(self.project)
        method_published = threading.Event()
        finish_migration = threading.Event()

        def pause_after_method(boundary: str) -> None:
            if boundary == "after-method":
                method_published.set()
                self.assertTrue(finish_migration.wait(5))

        def revise_session() -> str:
            def change(value: dict) -> str:
                value["concurrent_marker"] = "published-after-cutover"
                return value["concurrent_marker"]

            return self.bound_store.update(self.bound["id"], change)

        with (
            patch(
                "counterfoil_session.runtime_migration._publication_checkpoint",
                side_effect=pause_after_method,
            ),
            ThreadPoolExecutor(max_workers=3) as executor,
        ):
            migration = executor.submit(
                apply_runtime_migration,
                self.project,
                preview["expected_digest"],
            )
            self.assertTrue(method_published.wait(5))
            update = executor.submit(revise_session)
            creation = executor.submit(self.bound_store.create, self.project, "concurrent")
            try:
                with self.assertRaises(TimeoutError):
                    update.result(timeout=0.25)
                with self.assertRaises(TimeoutError):
                    creation.result(timeout=0.25)
            finally:
                finish_migration.set()
            self.assertTrue(migration.result(timeout=5)["applied"])
            self.assertEqual(update.result(timeout=5), "published-after-cutover")
            created = creation.result(timeout=5)
        self.assertEqual(
            self.bound_store.read(self.bound["id"])["concurrent_marker"],
            "published-after-cutover",
        )
        self.assertEqual(self.bound_store.read(created["id"])["purpose"], "concurrent")

    def test_recovery_locks_the_pinned_session_root_not_a_replacement(self) -> None:
        selected = self._make_project("pinned-session-root")
        pinned_root = self.root / "pinned-session-state"
        Store(pinned_root).create(selected)
        preview = preview_runtime_migration(selected, session_root=pinned_root)

        def interrupt(boundary: str) -> None:
            if boundary == "after-runtime-database":
                raise OSError("injected interruption")

        with (
            patch(
                "counterfoil_session.runtime_migration._publication_checkpoint",
                side_effect=interrupt,
            ),
            self.assertRaisesRegex(OSError, "injected"),
        ):
            apply_runtime_migration(
                selected,
                preview["expected_digest"],
                session_root=pinned_root,
            )

        with self.assertRaisesRegex(ValueError, "pinned session root"):
            apply_runtime_migration(
                selected,
                preview["expected_digest"],
                session_root=self.root / "replacement-session-state",
            )

    def test_preview_serializes_with_legacy_writers_on_the_shared_state_lock(self) -> None:
        import counterfoil_session.runtime_migration as migration_module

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
                "counterfoil_session.runtime_migration._publication_checkpoint",
                side_effect=interrupt,
            ),
            self.assertRaisesRegex(OSError, "injected"),
        ):
            apply_runtime_migration(self.project, preview["expected_digest"])

        journal_path = self.project / ".counterfoil/state/.runtime-migration.json"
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
        with closing(sqlite3.connect(selected / ".counterfoil/state/runtime-v2.db")) as db:
            self.assertEqual(
                db.execute("SELECT id FROM runtime_records").fetchone()[0], identity
            )

    def test_cli_is_preview_by_default_and_apply_requires_exact_digest(self) -> None:
        with patch(
            "counterfoil_session.project_cli.current_project", return_value=self.project
        ):
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(["--state-dir", str(self.state_root), "runtime", "migrate"]), 0
                )
            preview = json.loads(output.getvalue())
            self.assertFalse((self.project / ".counterfoil/state/runtime-v2.db").exists())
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
