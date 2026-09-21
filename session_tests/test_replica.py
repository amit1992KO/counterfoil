from __future__ import annotations

import json
import shutil
import stat
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from astra_session.project import initialize
from astra_session.replica import load_or_create_replica, rebind_replica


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
        identity_path = self.project / ".astra/state/replica.json"
        payload = json.loads(identity_path.read_text())
        self.assertEqual(
            payload,
            {
                "schema": "astra-replica-v1",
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
        identity_path = self.project / ".astra/state/replica.json"
        before = identity_path.read_bytes()
        (self.project / ".astra/state/runtime-v2.db").write_bytes(b"owned by migration")

        with self.assertRaisesRegex(ValueError, "runtime-v2.db|migration"):
            rebind_replica(self.project, expected_replica_id=original.replica_id)

        self.assertEqual(identity_path.read_bytes(), before)
        self.assertEqual(load_or_create_replica(self.project), original)

    def test_rebind_refuses_directory_replacement_before_publishing(self) -> None:
        original = load_or_create_replica(self.project)
        replacement = self.root / "replacement"
        displaced = self.root / "displaced"
        shutil.copytree(self.project, replacement)
        original_bytes = (self.project / ".astra/state/replica.json").read_bytes()

        @contextmanager
        def replacing_lock(project: Path):
            project.rename(displaced)
            replacement.rename(project)
            yield

        with patch("astra_session.replica.project_lock", replacing_lock):
            with self.assertRaisesRegex(ValueError, "directory identity changed"):
                rebind_replica(self.project, expected_replica_id=original.replica_id)

        self.assertEqual((displaced / ".astra/state/replica.json").read_bytes(), original_bytes)
        self.assertEqual(
            (self.project / ".astra/state/replica.json").read_bytes(), original_bytes
        )

    def test_symlink_project_and_replica_file_are_refused(self) -> None:
        project_link = self.root / "project-link"
        project_link.symlink_to(self.project, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink|exact directory"):
            load_or_create_replica(project_link)

        outside = self.root / "outside.json"
        outside.write_text("preserve")
        replica_path = self.project / ".astra/state/replica.json"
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
        (other / ".astra/state").mkdir(mode=0o700)
        second = load_or_create_replica(other)
        self.assertNotEqual(second.replica_id, first.replica_id)
        self.assertEqual(second.device, other.stat().st_dev)
        self.assertEqual(second.inode, other.stat().st_ino)


if __name__ == "__main__":
    unittest.main()
