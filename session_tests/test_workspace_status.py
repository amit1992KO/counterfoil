"""Read-only workspace status and per-project failure containment."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from counterfoil_session.git_workspace import inspect_git_identity
from counterfoil_session.primitives import PrimitiveStore
from counterfoil_session.project import initialize, load_project
from counterfoil_session.work_session import WorkSessionIdentity
from counterfoil_session.work_session_store import WorkSessionStore
from counterfoil_session.workspace_registry import (
    apply_registry_change,
    preview_registry_change,
)
from counterfoil_session.workspace_status import workspace_status


class WorkspaceStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.state = root / "private-state"
        self.entry = root / "entry"
        self.entry.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            ["git", "symbolic-ref", "HEAD", "refs/heads/main"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self.main_id = initialize(self.entry)["project_id"]
        manifest_path = self.entry / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["work_session"] = {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {"id": "truth", "argv": ["git", "status", "--porcelain"], "timeout_seconds": 10}
            ],
        }
        manifest_path.write_text(json.dumps(manifest))

    def _snapshot(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.entry)): path.read_bytes()
            for path in self.entry.rglob("*")
            if path.is_file() and not path.is_symlink()
        }

    def _internal(
        self, slug: str, *, corrupt: bool = False, missing_required: bool = False
    ) -> None:
        content = self.entry / "content" / slug
        content.mkdir(parents=True)
        directory = self.entry / ".counterfoil/projects" / slug
        directory.mkdir(parents=True)
        (directory / "METHOD.md").write_text("Method\n")
        (directory / "method.json").write_bytes(
            (self.entry / ".counterfoil/method.json").read_bytes()
        )
        manifest = {
            "schema": "counterfoil-internal-project-v1",
            "project_id": f"project-{slug}",
            "slug": slug,
            "display_name": slug.title(),
            "content_scope": [f"content/{slug}"],
            "method_file": f".counterfoil/projects/{slug}/method.json",
            "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
            "bindings": {},
            "context_packages": (
                {
                    "required": {
                        "display_name": "Required",
                        "purpose": "Required project source",
                        "revision": 1,
                        "sources": [
                            {
                                "source_id": "required-source",
                                "path": f"content/{slug}/missing.md",
                                "required": True,
                                "transport": "supplied",
                            }
                        ],
                    }
                }
                if missing_required
                else {}
            ),
            "loadouts": {
                "default": {
                    "display_name": "Default",
                    "purpose": "Use project context",
                    "revision": 1,
                    "package_ids": ["required"] if missing_required else [],
                    "requested_skill_ids": [],
                }
            },
            "default_loadout_id": "default",
        }
        (directory / "project.json").write_text("{broken" if corrupt else json.dumps(manifest))

    def test_status_is_byte_preserving_and_empty_valid_database_has_no_timestamp(self) -> None:
        database = self.entry / ".counterfoil/state/work.db"
        PrimitiveStore(database, self.main_id).initialize()
        before = self._snapshot()
        view = workspace_status(self.state, self.entry)
        self.assertEqual(self._snapshot(), before)
        self.assertFalse(self.state.exists())
        main = view.project(self.main_id)
        self.assertEqual(main.availability, "available")
        self.assertEqual(main.database_state, "valid")
        self.assertIsNone(main.last_updated_at)

    def test_wal_database_status_does_not_create_sidecars(self) -> None:
        database = self.entry / ".counterfoil/state/work.db"
        PrimitiveStore(database, self.main_id).initialize()
        connection = sqlite3.connect(database)
        try:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        finally:
            connection.close()
        self.assertFalse(Path(f"{database}-wal").exists())
        self.assertFalse(Path(f"{database}-shm").exists())
        before = self._snapshot()
        status = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(status.database_state, "valid")
        self.assertEqual(self._snapshot(), before)
        self.assertFalse(Path(f"{database}-wal").exists())
        self.assertFalse(Path(f"{database}-shm").exists())

    def test_live_wal_is_reported_unobserved_without_stale_revision_claim(self) -> None:
        database = self.entry / ".counterfoil/state/work.db"
        PrimitiveStore(database, self.main_id).initialize()
        writer = sqlite3.connect(database)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute(
                "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?)",
                ("wal-only", 1, "work", "{}", "[]", "2026-09-24T00:00:00+00:00"),
            )
            writer.commit()
            self.assertTrue(Path(f"{database}-wal").exists())
            before = self._snapshot()
            status = workspace_status(self.state, self.entry).project(self.main_id)
            self.assertEqual(status.database_state, "wal-unobserved")
            self.assertIsNone(status.last_revision)
            self.assertIn("database-wal-unobserved", {reason.code for reason in status.reasons})
            self.assertEqual(self._snapshot(), before)
        finally:
            writer.close()

    def test_linked_checkout_has_distinct_key_and_no_duplicate_session_count(self) -> None:
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "base",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        linked = self.entry.parent / "linked"
        subprocess.run(
            ["git", "worktree", "add", "-q", "-b", "linked", str(linked)],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        plan = preview_registry_change(self.state, "register", linked)
        apply_registry_change(plan, expected_digest=plan.digest, retry_key="linked")
        work_id = "00000000-0000-4000-8000-000000000099"
        identity = WorkSessionIdentity(
            work_id,
            self.main_id,
            str(self.entry),
            "file:work/item.json",
            "refs/heads/main",
            "local-only",
        )
        WorkSessionStore(self.state).create(
            identity, request_digest="a" * 64, retry_key="planned"
        )
        view = workspace_status(self.state, self.entry)
        self.assertEqual(len(view.repositories), 2)
        main = view.repositories[0].projects[0]
        sibling = view.repositories[1].projects[0]
        self.assertNotEqual(main.key, sibling.key)
        self.assertEqual(view.project(main.key), main)
        self.assertEqual(view.project(sibling.key), sibling)
        self.assertEqual(dict(main.lifecycle_counts)["starting"], 1)
        self.assertEqual(dict(sibling.lifecycle_counts)["starting"], 0)

    def test_corrupt_project_does_not_hide_healthy_project(self) -> None:
        self._internal("good")
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "add",
                ".",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "good",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self._internal("bad", corrupt=True)
        view = workspace_status(self.state, self.entry)
        self.assertEqual(view.project("project-good").availability, "available")
        bad = next(project for project in view.projects if project.slug == "bad")
        self.assertEqual(bad.availability, "unavailable")
        self.assertIn("declaration-invalid", {reason.code for reason in bad.reasons})

    def test_corrupt_internal_project_cannot_replace_repository_display_label(self) -> None:
        self._internal("bad", corrupt=True)
        view = workspace_status(self.state, self.entry)
        self.assertEqual(view.repositories[0].display_label, "entry")
        bad = next(project for project in view.projects if project.slug == "bad")
        self.assertEqual(bad.display_label, "bad")

    def test_corrupt_main_declaration_does_not_hide_healthy_internal_project(self) -> None:
        self._internal("good")
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "good",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        (self.entry / ".counterfoil/project.json").write_text("{broken")
        view = workspace_status(self.state, self.entry)
        self.assertEqual(view.project("project-good").availability, "degraded")
        self.assertEqual(view.project("project-good").default_loadout_state, "available")
        self.assertEqual(view.project("invalid:main").availability, "unavailable")

    def test_latest_durable_record_revision_wins_over_mtime(self) -> None:
        database = self.entry / ".counterfoil/state/work.db"
        store = PrimitiveStore(database, self.main_id)
        store.initialize()
        store.put(
            {
                "id": "example",
                "kind": "work",
                "expected_revision": 0,
                "write_key": "first",
                "body": {"outcome": "done", "acceptance": ["checked"]},
                "links": [],
            }
        )
        view = workspace_status(self.state, self.entry)
        status = view.project(self.main_id)
        self.assertIsNotNone(status.last_updated_at)
        self.assertEqual(status.last_revision, "record:example:1")
        self.assertEqual(status.last_revision_replica_id, "unknown")
        os.utime(database, (1, 1))
        self.assertEqual(
            workspace_status(self.state, self.entry).project(self.main_id).last_updated_at,
            status.last_updated_at,
        )

    def test_corrupt_database_is_typed_and_does_not_mutate(self) -> None:
        database = self.entry / ".counterfoil/state/work.db"
        database.write_bytes(b"not sqlite")
        before = database.read_bytes()
        status = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(status.availability, "unavailable")
        self.assertIn("database-invalid", {reason.code for reason in status.reasons})
        self.assertEqual(database.read_bytes(), before)

    def test_planned_lifecycle_is_starting_and_event_is_latest_revision(self) -> None:
        identity = WorkSessionIdentity(
            "00000000-0000-4000-8000-000000000001",
            self.main_id,
            str(self.entry),
            "file:work/item.json",
            "refs/heads/main",
            "local-only",
        )
        event = WorkSessionStore(self.state).create(
            identity, request_digest="a" * 64, retry_key="created"
        )
        status = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(dict(status.lifecycle_counts)["starting"], 1)
        self.assertEqual(status.last_revision, f"event:{identity.work_session_id}:1")
        self.assertEqual(status.last_updated_at, event.at)

    def test_every_lifecycle_state_maps_to_its_documented_bucket(self) -> None:
        cases = (
            ("planned", (), "starting"),
            ("provisioning", ("provisioning",), "starting"),
            ("active", ("provisioning", "active"), "active"),
            ("quiescing", ("provisioning", "active", "quiescing"), "active"),
            ("ready", ("provisioning", "active", "quiescing", "ready"), "active"),
            (
                "integrating",
                ("provisioning", "active", "quiescing", "ready", "integrating"),
                "finishing",
            ),
            (
                "candidate-ready",
                (
                    "provisioning",
                    "active",
                    "quiescing",
                    "ready",
                    "integrating",
                    "candidate-ready",
                ),
                "finishing",
            ),
            (
                "publishing",
                (
                    "provisioning",
                    "active",
                    "quiescing",
                    "ready",
                    "integrating",
                    "candidate-ready",
                    "publishing",
                ),
                "finishing",
            ),
            (
                "integrated-local",
                (
                    "provisioning",
                    "active",
                    "quiescing",
                    "ready",
                    "integrating",
                    "candidate-ready",
                    "integrated-local",
                ),
                "finishing",
            ),
            (
                "finished",
                (
                    "provisioning",
                    "active",
                    "quiescing",
                    "ready",
                    "integrating",
                    "candidate-ready",
                    "integrated-local",
                    "finished",
                ),
                "finished",
            ),
            ("abandoned", ("abandoned",), "abandoned"),
        )
        for number, (state, sequence, bucket) in enumerate(cases, 1):
            with self.subTest(state=state):
                root = self.state.parent / f"state-{number}"
                work_id = f"00000000-0000-4000-8000-{number:012x}"
                remote = "origin" if state == "publishing" else None
                identity = WorkSessionIdentity(
                    work_id,
                    self.main_id,
                    str(self.entry),
                    "file:work/item.json",
                    "refs/heads/main",
                    "remote-required" if remote else "local-only",
                    remote,
                )
                store = WorkSessionStore(root)
                store.create(identity, request_digest="a" * 64, retry_key="create")
                for revision, kind in enumerate(sequence, 1):
                    store.append(
                        work_id,
                        expected_revision=revision,
                        kind=kind,
                        request_digest="a" * 64,
                        retry_key=f"event-{revision}",
                    )
                project = workspace_status(root, self.entry).project(self.main_id)
                self.assertEqual(dict(project.lifecycle_counts)[bucket], 1)
                self.assertEqual(project.provider_health, "unknown")
                self.assertEqual(project.external_health, "unknown")

    def test_blocker_and_recovery_override_state_bucket(self) -> None:
        work_id = "00000000-0000-4000-8000-000000000005"
        identity = WorkSessionIdentity(
            work_id,
            self.main_id,
            str(self.entry),
            "file:work/item.json",
            "refs/heads/main",
            "local-only",
        )
        store = WorkSessionStore(self.state)
        store.create(identity, request_digest="a" * 64, retry_key="create")
        store.append(
            work_id,
            expected_revision=1,
            kind="stale",
            request_digest="a" * 64,
            retry_key="block",
        )
        blocked = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(dict(blocked.lifecycle_counts)["blocked"], 1)
        store.append(
            work_id,
            expected_revision=2,
            kind="recovery-required",
            request_digest="a" * 64,
            retry_key="recover",
        )
        recovery = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(dict(recovery.lifecycle_counts)["recovery-required"], 1)

    def test_corrupt_lifecycle_does_not_hide_healthy_session(self) -> None:
        store = WorkSessionStore(self.state)
        for number in (1, 2):
            identity = WorkSessionIdentity(
                f"00000000-0000-4000-8000-{number:012x}",
                self.main_id,
                str(self.entry),
                "file:work/item.json",
                "refs/heads/main",
                "local-only",
            )
            store.create(identity, request_digest="a" * 64, retry_key=f"create-{number}")
        broken = (
            self.state
            / "work-sessions/00000000-0000-4000-8000-000000000002/events/00000001.json"
        )
        broken.write_bytes(b"broken")
        view = workspace_status(self.state, self.entry)
        self.assertEqual(dict(view.project(self.main_id).lifecycle_counts)["starting"], 1)
        self.assertIn("work-session-invalid", {reason.code for reason in view.reasons})

    def test_runtime_contract_and_pending_internal_declaration_are_typed(self) -> None:
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "base",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self._internal("holiday")
        status = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertIn("pending-integration", {reason.code for reason in status.reasons})
        manifest_path = self.entry / ".counterfoil/project.json"
        manifest = load_project(self.entry)
        manifest["runtime_contract"] = {
            "schema": "counterfoil-runtime-v2",
            "record_schema": 2,
            "replica_id": "00000000-0000-4000-8000-000000000000",
            "runtime_id": "runtime:00000000-0000-4000-8000-000000000000",
            "database": ".counterfoil/state/runtime-v2.db",
            "legacy_database": manifest["database"],
        }
        manifest_path.write_text(json.dumps(manifest))
        status = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertIn(
            "runtime-v2-worktree-unsupported", {reason.code for reason in status.reasons}
        )

    def test_cloned_repository_keeps_separate_identity_and_freshness(self) -> None:
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "base",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        clone = self.entry.parent / "clone"
        subprocess.run(
            ["git", "clone", "-q", str(self.entry), str(clone)],
            check=True,
            capture_output=True,
        )
        database = self.entry / ".counterfoil/state/work.db"
        store = PrimitiveStore(database, self.main_id)
        store.initialize()
        store.put(
            {
                "id": "original-only",
                "kind": "work",
                "expected_revision": 0,
                "write_key": "first",
                "body": {"outcome": "kept", "acceptance": ["checked"]},
                "links": [],
            }
        )
        plan = preview_registry_change(self.state, "register", clone)
        apply_registry_change(plan, expected_digest=plan.digest, retry_key="clone")
        view = workspace_status(self.state, self.entry)
        rows = [project for project in view.projects if project.key.project_id == self.main_id]
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0].key.repository_id, rows[1].key.repository_id)
        self.assertEqual(rows[0].last_revision, "record:original-only:1")
        self.assertIsNone(rows[1].last_revision)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            view.project(self.main_id)

    def test_session_counts_identify_contributing_replica(self) -> None:
        repository = inspect_git_identity(self.entry)
        work_id = "00000000-0000-4000-8000-000000000006"
        replica_id = "00000000-0000-4000-8000-000000000007"
        identity = WorkSessionIdentity(
            work_id,
            self.main_id,
            str(self.entry),
            "file:work/item.json",
            "refs/heads/main",
            "local-only",
        )
        store = WorkSessionStore(self.state)
        store.create(identity, request_digest="a" * 64, retry_key="create")
        store.append(
            work_id,
            expected_revision=1,
            kind="provisioning",
            request_digest="a" * 64,
            retry_key="provisioning",
        )
        store.append(
            work_id,
            expected_revision=2,
            kind="active",
            request_digest="a" * 64,
            retry_key="active",
            payload={
                "receipt": {
                    "schema": "counterfoil-work-session-start-receipt-v1",
                    "work_session_id": work_id,
                    "saved_session_id": "saved-example",
                    "project_id": self.main_id,
                    "work_ref": "file:work/item.json",
                    "worktree_path": str(self.entry),
                    "checkout_device": repository.device,
                    "checkout_inode": repository.inode,
                    "common_dir": str(repository.common_dir),
                    "common_device": repository.common_device,
                    "common_inode": repository.common_inode,
                    "branch_ref": "refs/heads/main",
                    "base_oid": "a" * 40,
                    "head_oid": "a" * 40,
                    "replica_id": replica_id,
                    "policy_digest": "a" * 64,
                    "publication": "local-only",
                    "remote": None,
                    "plan_digest": "a" * 64,
                }
            },
        )
        status = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(dict(status.lifecycle_counts)["active"], 1)
        self.assertEqual(dict(dict(status.lifecycle_by_replica)[replica_id])["active"], 1)
        self.assertEqual(status.last_revision_replica_id, replica_id)

    def test_feature_commit_is_pending_until_integration_ref_contains_it(self) -> None:
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "base",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-qb", "feature"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self._internal("holiday")
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "feature",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        pending = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(pending.declaration_state, "pending-integration")
        self.assertIn("pending-integration", {reason.code for reason in pending.reasons})
        subprocess.run(
            ["git", "update-ref", "refs/heads/main", "HEAD"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        integrated = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(integrated.declaration_state, "valid")
        self.assertNotIn("pending-integration", {reason.code for reason in integrated.reasons})

    def test_uncommitted_policy_retarget_cannot_mark_feature_integrated(self) -> None:
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "base",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-qb", "feature"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self._internal("holiday")
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "feature",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self.assertEqual(
            workspace_status(self.state, self.entry)
            .project("project-holiday")
            .declaration_state,
            "pending-integration",
        )
        path = self.entry / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        manifest["work_session"]["integration_ref"] = "refs/heads/feature"
        path.write_text(json.dumps(manifest))
        status = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(status.declaration_state, "unknown")
        self.assertIn("policy-uncommitted", {reason.code for reason in status.reasons})

    def test_duplicate_integration_root_policy_cannot_authorize_declaration(self) -> None:
        self._internal("holiday")
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "integrated",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-qb", "feature"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        self.assertEqual(
            workspace_status(self.state, self.entry)
            .project("project-holiday")
            .declaration_state,
            "valid",
        )
        integrated = self.entry.parent / "integration"
        subprocess.run(
            ["git", "worktree", "add", "-q", str(integrated), "main"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        manifest_path = integrated / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        encoded = json.dumps(manifest)
        manifest_path.write_text(
            encoded[:-1] + ', "work_session":' + json.dumps(manifest["work_session"]) + "}"
        )
        subprocess.run(
            ["git", "add", ".counterfoil/project.json"],
            cwd=integrated,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "duplicate policy",
            ],
            cwd=integrated,
            check=True,
            capture_output=True,
        )
        with self.assertRaisesRegex(ValueError, "Duplicate configuration field"):
            load_project(integrated)
        status = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(status.declaration_state, "unknown")
        self.assertIn("policy-unverified", {reason.code for reason in status.reasons})

    def test_feature_only_owner_cannot_validate_integration_root(self) -> None:
        self._internal("holiday")
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "integrated",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-qb", "feature"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        integration = self.entry.parent / "integration"
        subprocess.run(
            ["git", "worktree", "add", "-q", str(integration), "main"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        (self.entry / "feature-only-owner").mkdir()
        (self.entry / "feature-only-owner/work.json").write_text("{}\n")
        manifest_path = integration / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bindings"]["work"] = {"kind": "files", "path": "feature-only-owner"}
        manifest_path.write_text(json.dumps(manifest))
        subprocess.run(
            ["git", "add", ".counterfoil/project.json"],
            cwd=integration,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "invalid owner",
            ],
            cwd=integration,
            check=True,
            capture_output=True,
        )
        with self.assertRaisesRegex(ValueError, "Existing primitive owner is missing"):
            load_project(integration)
        status = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(status.declaration_state, "unknown")
        self.assertIn("policy-unverified", {reason.code for reason in status.reasons})

    def test_integration_only_owner_can_validate_integration_root(self) -> None:
        self._internal("holiday")
        subprocess.run(["git", "add", "."], cwd=self.entry, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "integrated",
            ],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-qb", "feature"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        integration = self.entry.parent / "integration"
        subprocess.run(
            ["git", "worktree", "add", "-q", str(integration), "main"],
            cwd=self.entry,
            check=True,
            capture_output=True,
        )
        owner = integration / "integration-only-owner"
        owner.mkdir()
        (owner / "work.json").write_text("{}\n")
        manifest_path = integration / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bindings"]["work"] = {"kind": "files", "path": "integration-only-owner"}
        manifest_path.write_text(json.dumps(manifest))
        subprocess.run(
            ["git", "add", ".counterfoil/project.json", "integration-only-owner/work.json"],
            cwd=integration,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "valid owner",
            ],
            cwd=integration,
            check=True,
            capture_output=True,
        )
        load_project(integration)
        status = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(status.declaration_state, "valid")
        self.assertNotIn("policy-unverified", {reason.code for reason in status.reasons})

    def test_missing_policy_keeps_internal_integration_unknown(self) -> None:
        path = self.entry / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        del manifest["work_session"]
        path.write_text(json.dumps(manifest))
        self._internal("holiday")
        status = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(status.declaration_state, "unknown")
        self.assertIn("policy-required", {reason.code for reason in status.reasons})

    def test_missing_required_default_context_is_unavailable_until_restored(self) -> None:
        self._internal("holiday", missing_required=True)
        unavailable = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(unavailable.default_loadout_state, "unavailable")
        self.assertIn(
            "required-context-unavailable", {reason.code for reason in unavailable.reasons}
        )
        (self.entry / "content/holiday/missing.md").write_text("Ready\n")
        available = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(available.default_loadout_state, "available")
        source = self.entry / "content/holiday/missing.md"
        source.write_bytes(b"x" * 16_001)
        unsafe = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(unsafe.default_loadout_state, "unavailable")

    def test_existing_invalid_optional_context_is_not_omitted(self) -> None:
        self._internal("holiday")
        manifest_path = self.entry / ".counterfoil/projects/holiday/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["context_packages"] = {
            "optional": {
                "display_name": "Optional",
                "purpose": "Optional project source",
                "revision": 1,
                "sources": [
                    {
                        "source_id": "optional-source",
                        "path": "content/holiday/optional.md",
                        "required": False,
                        "transport": "supplied",
                    }
                ],
            }
        }
        manifest["loadouts"]["default"]["package_ids"] = ["optional"]
        manifest_path.write_text(json.dumps(manifest))
        source = self.entry / "content/holiday/optional.md"
        for bytes_content in (b"\xff", b"x" * 16_001):
            with self.subTest(bytes_content=bytes_content[:10]):
                source.write_bytes(bytes_content)
                status = workspace_status(self.state, self.entry).project("project-holiday")
                self.assertEqual(status.default_loadout_state, "unavailable")
                self.assertIn(
                    "optional-context-invalid", {reason.code for reason in status.reasons}
                )
        source.unlink()
        missing = workspace_status(self.state, self.entry).project("project-holiday")
        self.assertEqual(missing.default_loadout_state, "degraded")
        self.assertIn("optional-context-omitted", {reason.code for reason in missing.reasons})

    def test_symlink_state_root_does_not_scan_target_sessions(self) -> None:
        outside = self.entry.parent / "outside"
        outside.mkdir()
        self.state.symlink_to(outside, target_is_directory=True)
        view = workspace_status(self.state, self.entry)
        self.assertEqual(view.repository_paths, (self.entry,))
        self.assertIn("workspace-state-invalid", {reason.code for reason in view.reasons})

    def test_symlink_private_project_state_is_unavailable(self) -> None:
        private = self.entry / ".counterfoil/state"
        saved = self.entry / ".counterfoil/saved-state"
        private.rename(saved)
        private.symlink_to(saved, target_is_directory=True)
        status = workspace_status(self.state, self.entry).project(self.main_id)
        self.assertEqual(status.availability, "unavailable")
        self.assertIn("database-invalid", {reason.code for reason in status.reasons})

    def test_uncommitted_lifecycle_stage_has_no_status_authority(self) -> None:
        stage = self.state / "work-sessions/00000000-0000-4000-8000-000000000009/events"
        stage.mkdir(parents=True, mode=0o700)
        (stage / ".stage-absent.json").write_bytes(b"partial")
        view = workspace_status(self.state, self.entry)
        self.assertEqual(dict(view.project(self.main_id).lifecycle_counts)["starting"], 0)
        self.assertNotIn("work-session-invalid", {reason.code for reason in view.reasons})
