from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import counterfoil_session.replica as replica_module
from counterfoil_session.project import initialize
from counterfoil_session.replica import load_or_create_replica, rebind_replica
from counterfoil_session.runtime_store import RuntimeStore


class ReplicaIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.manifest = initialize(self.project)

    def test_create_reload_and_directory_rename_retain_identity(self) -> None:
        created = load_or_create_replica(self.project)
        identity_path = self.project / ".counterfoil/state/replica.json"
        payload = json.loads(identity_path.read_text())
        self.assertEqual(
            payload,
            {
                "schema": "counterfoil-replica-v1",
                "project_id": self.manifest["project_id"],
                "replica_id": created.replica_id,
                "directory": {"device": created.device, "inode": created.inode},
            },
        )
        self.assertEqual(stat.S_IMODE(identity_path.stat().st_mode), 0o600)
        self.assertEqual(load_or_create_replica(self.project), created)

        renamed = self.root / "renamed"
        self.project.rename(renamed)
        self.assertEqual(load_or_create_replica(renamed), created)

    def test_copied_private_identity_refuses_until_explicit_rebind(self) -> None:
        original = load_or_create_replica(self.project)
        copied = self.root / "copied"
        shutil.copytree(self.project, copied)

        with self.assertRaisesRegex(ValueError, "rebind"):
            load_or_create_replica(copied)

        rebound = rebind_replica(copied, expected_replica_id=original.replica_id)
        self.assertNotEqual(rebound.replica_id, original.replica_id)
        self.assertEqual(load_or_create_replica(copied), rebound)
        self.assertEqual(load_or_create_replica(self.project), original)

    def test_rebind_requires_the_saved_replica_identity(self) -> None:
        original = load_or_create_replica(self.project)
        with self.assertRaisesRegex(ValueError, "expected replica"):
            rebind_replica(
                self.project, expected_replica_id="00000000-0000-4000-8000-000000000000"
            )
        self.assertEqual(load_or_create_replica(self.project), original)

    def test_rebind_refuses_while_runtime_v2_database_exists(self) -> None:
        original = load_or_create_replica(self.project)
        identity_path = self.project / ".counterfoil/state/replica.json"
        before = identity_path.read_bytes()
        (self.project / ".counterfoil/state/runtime-v2.db").write_bytes(b"owned by migration")

        with self.assertRaisesRegex(ValueError, "runtime-v2.db|migration"):
            rebind_replica(self.project, expected_replica_id=original.replica_id)

        self.assertEqual(identity_path.read_bytes(), before)
        self.assertEqual(load_or_create_replica(self.project), original)

    def test_concurrent_rebind_and_initialization_cannot_diverge_identity(self) -> None:
        original = load_or_create_replica(self.project)
        database_path = self.project / ".counterfoil/state/runtime-v2.db"
        store = RuntimeStore(
            database_path,
            self.manifest["project_id"],
            original.replica_id,
        )
        real_link = os.link
        real_write_identity = replica_module._write_identity
        initializer_at_publication = threading.Event()
        allow_publication = threading.Event()
        rebind_reached_publication = threading.Event()

        def paused_link(source, target, *args, **kwargs):
            if Path(target) == database_path:
                initializer_at_publication.set()
                if not allow_publication.wait(timeout=5):
                    raise RuntimeError("test did not release database publication")
            return real_link(source, target, *args, **kwargs)

        def observed_identity_write(path, project_id, identity):
            if identity.replica_id != original.replica_id:
                rebind_reached_publication.set()
            return real_write_identity(path, project_id, identity)

        with (
            patch("counterfoil_session.runtime_store.os.link", paused_link),
            patch("counterfoil_session.replica._write_identity", observed_identity_write),
            concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool,
        ):
            initialize_future = pool.submit(store.initialize_empty_for_migration)
            self.assertTrue(initializer_at_publication.wait(timeout=5))
            rebind_future = pool.submit(
                rebind_replica,
                self.project,
                original.replica_id,
            )
            publication_overlapped = rebind_reached_publication.wait(timeout=0.25)
            allow_publication.set()
            initialize_future.result(timeout=5)
            with self.assertRaisesRegex(ValueError, "runtime-v2.db|migration"):
                rebind_future.result(timeout=5)

        self.assertFalse(publication_overlapped)
        saved = load_or_create_replica(self.project)
        with closing(sqlite3.connect(database_path)) as db:
            metadata = dict(db.execute("SELECT key, value FROM runtime_meta"))
        self.assertEqual(metadata["project_id"], self.manifest["project_id"])
        self.assertEqual(metadata["replica_id"], saved.replica_id)

    def test_stale_initializer_after_rebind_cannot_publish_old_identity(self) -> None:
        original = load_or_create_replica(self.project)
        database_path = self.project / ".counterfoil/state/runtime-v2.db"
        stale_store = RuntimeStore(
            database_path,
            self.manifest["project_id"],
            original.replica_id,
        )

        rebound = rebind_replica(self.project, original.replica_id)
        with self.assertRaisesRegex(ValueError, "identity"):
            stale_store.initialize_empty_for_migration()

        self.assertFalse(database_path.exists())
        self.assertEqual(load_or_create_replica(self.project), rebound)

    def test_rebind_refuses_directory_replacement_before_publishing(self) -> None:
        original = load_or_create_replica(self.project)
        replacement = self.root / "replacement"
        displaced = self.root / "displaced"
        shutil.copytree(self.project, replacement)
        original_bytes = (self.project / ".counterfoil/state/replica.json").read_bytes()

        @contextmanager
        def replacing_lock(project: Path):
            project.rename(displaced)
            replacement.rename(project)
            yield

        with patch("counterfoil_session.replica.project_lock", replacing_lock):
            with self.assertRaisesRegex(ValueError, "directory identity changed"):
                rebind_replica(self.project, expected_replica_id=original.replica_id)

        self.assertEqual(
            (displaced / ".counterfoil/state/replica.json").read_bytes(), original_bytes
        )
        self.assertEqual(
            (self.project / ".counterfoil/state/replica.json").read_bytes(), original_bytes
        )

    def test_symlink_project_and_replica_file_are_refused(self) -> None:
        project_link = self.root / "project-link"
        project_link.symlink_to(self.project, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink|exact directory"):
            load_or_create_replica(project_link)

        outside = self.root / "outside.json"
        outside.write_text("preserve")
        replica_path = self.project / ".counterfoil/state/replica.json"
        replica_path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            load_or_create_replica(self.project)
        self.assertEqual(outside.read_text(), "preserve")

    def test_checkout_without_private_state_gets_a_distinct_identity(self) -> None:
        first = load_or_create_replica(self.project)
        other = self.root / "worktree"
        shutil.copytree(
            self.project,
            other,
            ignore=shutil.ignore_patterns("state"),
        )
        (other / ".counterfoil/state").mkdir(mode=0o700)
        second = load_or_create_replica(other)
        self.assertNotEqual(second.replica_id, first.replica_id)
        self.assertEqual(second.device, other.stat().st_dev)
        self.assertEqual(second.inode, other.stat().st_ino)


if __name__ == "__main__":
    unittest.main()
