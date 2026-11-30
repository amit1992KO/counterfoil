"""Explicit workspace repository registration and crash-safe retries."""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from counterfoil_session.project import initialize
from counterfoil_session.workspace_registry import (
    apply_registry_change,
    preview_registry_change,
)
from counterfoil_session.workspace_status import workspace_status


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=repository, check=True, capture_output=True, timeout=10
    )


class WorkspaceRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.state = root / "private-state"
        self.entry = root / "entry"
        self.other = root / "other"
        for repository in (self.entry, self.other):
            repository.mkdir()
            _git(repository, "init", "-q")
            initialize(repository)

    def test_entry_is_visible_without_state_or_sessions(self) -> None:
        view = workspace_status(self.state, self.entry)
        self.assertEqual(view.repository_paths, (self.entry,))
        self.assertFalse(self.state.exists())

    def test_remote_repository_requires_explicit_registry_apply(self) -> None:
        self.assertNotIn(self.other, workspace_status(self.state, self.entry).repository_paths)
        plan = preview_registry_change(self.state, "register", self.other)
        self.assertFalse(self.state.exists())
        receipt = apply_registry_change(
            plan, expected_digest=plan.digest, retry_key="register-other"
        )
        self.assertEqual(receipt.repository_path, self.other)
        self.assertIn(self.other, workspace_status(self.state, self.entry).repository_paths)
        self.assertEqual(
            apply_registry_change(
                plan, expected_digest=plan.digest, retry_key="register-other"
            ),
            receipt,
        )

    def test_registry_digest_and_retry_reject_changed_request(self) -> None:
        plan = preview_registry_change(self.state, "register", self.other)
        with self.assertRaisesRegex(ValueError, "digest"):
            apply_registry_change(plan, expected_digest="0" * 64, retry_key="same")
        apply_registry_change(plan, expected_digest=plan.digest, retry_key="same")
        removal = preview_registry_change(self.state, "remove", self.other)
        with self.assertRaisesRegex(ValueError, "retry"):
            apply_registry_change(removal, expected_digest=removal.digest, retry_key="same")
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_registry_change(plan, expected_digest=plan.digest, retry_key="new")

    def test_symlink_swap_and_unadopted_repository_are_refused(self) -> None:
        unadopted = self.entry.parent / "unadopted"
        unadopted.mkdir()
        _git(unadopted, "init", "-q")
        with self.assertRaisesRegex(ValueError, "adopt"):
            preview_registry_change(self.state, "register", unadopted)
        link = self.entry.parent / "link"
        link.symlink_to(self.other, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            preview_registry_change(self.state, "register", link)
        plan = preview_registry_change(self.state, "register", self.other)
        moved = self.entry.parent / "moved"
        self.other.rename(moved)
        self.other.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "identity|symlink"):
            apply_registry_change(plan, expected_digest=plan.digest, retry_key="swapped")

    def test_missing_non_git_and_common_directory_replacement_are_refused(self) -> None:
        missing = self.entry.parent / "missing"
        ordinary = self.entry.parent / "ordinary"
        ordinary.mkdir()
        for path in (missing, ordinary):
            with self.assertRaises((OSError, ValueError)):
                preview_registry_change(self.state, "register", path)
        plan = preview_registry_change(self.state, "register", self.other)
        self.other.rename(self.entry.parent / "old-other")
        self.other.mkdir()
        _git(self.other, "init", "-q")
        initialize(self.other)
        with self.assertRaisesRegex(ValueError, "identity changed"):
            apply_registry_change(plan, expected_digest=plan.digest, retry_key="replaced")

    def test_remove_is_previewed_and_does_not_require_live_checkout(self) -> None:
        added = preview_registry_change(self.state, "register", self.other)
        apply_registry_change(added, expected_digest=added.digest, retry_key="add")
        removal = preview_registry_change(self.state, "remove", self.other)
        self.other.rename(self.entry.parent / "moved")
        receipt = apply_registry_change(
            removal, expected_digest=removal.digest, retry_key="remove"
        )
        self.assertEqual(receipt.action, "remove")
        self.assertEqual(
            workspace_status(self.state, self.entry).repository_paths, (self.entry,)
        )

    def test_invalid_registry_row_does_not_hide_valid_registered_row(self) -> None:
        plan = preview_registry_change(self.state, "register", self.other)
        apply_registry_change(plan, expected_digest=plan.digest, retry_key="add")
        registry = self.state / "workspace-registry.json"
        value = json.loads(registry.read_text())
        value["repositories"].append({"path": str(self.entry.parent / "unknown")})
        registry.write_text(json.dumps(value))
        view = workspace_status(self.state, self.entry)
        self.assertIn(self.other, view.repository_paths)
        self.assertIn("registry-row-invalid", {reason.code for reason in view.reasons})

    def test_registry_file_symlink_is_never_followed_or_replaced(self) -> None:
        self.state.mkdir(mode=0o700)
        outside = self.entry.parent / "outside.json"
        outside.write_text("keep")
        (self.state / "workspace-registry.json").symlink_to(outside)
        view = workspace_status(self.state, self.entry)
        self.assertIn("registry-invalid", {reason.code for reason in view.reasons})
        with self.assertRaises((OSError, ValueError)):
            preview_registry_change(self.state, "register", self.other)
        self.assertEqual(outside.read_text(), "keep")

    def test_corrupt_registry_is_reported_without_discovery(self) -> None:
        self.state.mkdir(mode=0o700)
        registry = self.state / "workspace-registry.json"
        registry.write_text("{broken", encoding="utf-8")
        os.chmod(registry, 0o600)
        view = workspace_status(self.state, self.entry)
        self.assertEqual(view.repository_paths, (self.entry,))
        self.assertIn("registry-invalid", {reason.code for reason in view.reasons})
        self.assertNotIn(self.other, view.repository_paths)
        with self.assertRaisesRegex(ValueError, "registry"):
            preview_registry_change(self.state, "register", self.other)

    def test_concurrent_apply_commits_only_one_registry_revision(self) -> None:
        plan = preview_registry_change(self.state, "register", self.other)

        def apply(key: str) -> object:
            try:
                return apply_registry_change(plan, expected_digest=plan.digest, retry_key=key)
            except ValueError as exc:
                return str(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(apply, ("first", "second")))
        self.assertEqual(sum(not isinstance(result, str) for result in results), 1)
        self.assertTrue(any("stale" in result for result in results if isinstance(result, str)))
        value = json.loads((self.state / "workspace-registry.json").read_text())
        self.assertEqual(value["revision"], 1)
        self.assertEqual(len(value["repositories"]), 1)
