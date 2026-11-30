"""Managed launch must pin one project, one loadout, and one spawn decision."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from counterfoil_session.builtin_skill import load as load_builtin_skill
from counterfoil_session.cli import main
from counterfoil_session.launch import (
    ProcessProbe,
    _launch_snapshot,
    launch,
    register_external_worker,
)
from counterfoil_session.project import initialize
from counterfoil_session.project_scope import main_project_ref
from counterfoil_session.replica import load_or_create_replica
from counterfoil_session.session_orchestration import (
    ManagedLaunchPhase,
    _write_snapshot,
    acknowledge_external_worker_quiescence,
    apply_managed_session,
    preview_managed_session,
    recover_managed_session,
)
from counterfoil_session.store import Store
from counterfoil_session.work_session_finish import preview_work_session_finish
from counterfoil_session.work_session_store import WorkSessionStore


def _git(project: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=project, check=True, capture_output=True, timeout=10
    )


def _apply_in_process(plan) -> dict:
    return apply_managed_session(
        plan, expected_digest=plan.digest, retry_key=plan.retry_key
    ).as_dict()


class ManagedLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.state = self.root / "state"
        _git(self.project, "init", "-b", "main")
        _git(self.project, "config", "user.name", "Test")
        _git(self.project, "config", "user.email", "test@example.invalid")
        (self.project / "work").mkdir()
        (self.project / "work/item.json").write_text('{"title":"Work"}\n')
        (self.project / "context").mkdir()
        self.source = self.project / "context/guide.md"
        self.source.write_text("Pinned launch context\n")
        owners = self.root / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "work"}},
                }
            )
        )
        initialize(self.project, owners=owners)
        declaration = self.project / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["work_session"] = {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {"id": "check", "argv": ["git", "status"], "timeout_seconds": 10}
            ],
        }
        manifest["context_packages"] = {
            "core": {
                "display_name": "Core",
                "purpose": "Launch context",
                "revision": 1,
                "sources": [
                    {
                        "source_id": "guide",
                        "path": "context/guide.md",
                        "required": True,
                        "transport": "supplied",
                    }
                ],
            }
        }
        manifest["loadouts"] = {
            "default": {
                "display_name": "Default",
                "purpose": "Launch context",
                "revision": 1,
                "package_ids": ["core"],
                "requested_skill_ids": ["review"],
            }
        }
        manifest["default_loadout_id"] = "default"
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "base")

    def preview(self):
        return preview_managed_session(
            self.project,
            "file:work/item.json",
            state_root=self.state,
            provider="codex",
            retry_key="managed-attempt",
            context_byte_limit=10_000,
        )

    def use_virtual_default(self) -> None:
        declaration = self.project / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        for field in ("context_packages", "loadouts", "default_loadout_id"):
            manifest.pop(field)
        manifest["context"] = ["context/guide.md"]
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "virtual default")

    def invoke(self, *arguments: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["--state-dir", str(self.state), *arguments])
        return code, output.getvalue(), errors.getvalue()

    def test_cli_launch_preview_redacts_source_and_apply_binds_same_digest(self) -> None:
        code, output, errors = self.invoke(
            "session",
            "launch",
            str(self.project),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--context-byte-limit",
            "10000",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertNotIn("Pinned launch context", output)
        preview = json.loads(output)
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            code, output, errors = self.invoke(
                "session",
                "launch",
                str(self.project),
                "--work",
                "file:work/item.json",
                "--provider",
                "codex",
                "--context-byte-limit",
                "10000",
                "--apply",
                "--expected-digest",
                preview["digest"],
                "--retry-key",
                preview["retry_key"],
                "--json",
            )
        self.assertEqual(code, 0, errors)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(json.loads(output)["work_session_id"], preview["work_session_id"])

    def test_builtin_skill_is_supplied_in_exact_managed_prompt_without_compliance_claim(
        self,
    ) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        skill = load_builtin_skill("counterfoil-work-session")
        saved = Store(self.state).read(receipt.saved_session_id)
        snapshot = saved["managed_launch"]
        self.assertIn(skill.text, snapshot["prompt"])
        self.assertEqual(snapshot["builtin_skill"]["sha256"], skill.sha256)
        self.assertEqual(snapshot["builtin_skill"]["state"], "supplied")
        self.assertIsNone(snapshot["builtin_skill"]["provider_confirmed"])
        self.assertEqual(receipt.builtin_skill["state"], "supplied")

    def test_rollback_switch_blocks_managed_launch_before_intent_or_spawn(self) -> None:
        plan = self.preview()
        with patch.dict(os.environ, {"COUNTERFOIL_WORK_SESSION_WRITES": "disabled"}):
            with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
                with self.assertRaisesRegex(ValueError, "disabled"):
                    apply_managed_session(
                        plan, expected_digest=plan.digest, retry_key=plan.retry_key
                    )
        self.assertEqual(spawn.call_count, 0)
        self.assertFalse(self.state.exists())

    def test_changed_source_after_preview_never_starts_or_spawns(self) -> None:
        plan = self.preview()
        self.source.write_text("Changed launch context\n")
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            with self.assertRaisesRegex(ValueError, "stale-loadout-resolution"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 0)
        self.assertFalse(self.state.exists())

    def test_main_preview_accepts_its_current_replica_identity(self) -> None:
        replica = load_or_create_replica(self.project)
        plan = self.preview()
        self.assertEqual(
            plan.resolution.project_id,
            json.loads((self.project / ".counterfoil/project.json").read_text())["project_id"],
        )
        self.assertEqual(load_or_create_replica(self.project).replica_id, replica.replica_id)

    def test_virtual_default_launch_preserves_previewed_checkout_context(self) -> None:
        self.use_virtual_default()
        plan = self.preview()
        self.assertEqual(plan.resolution.loadout_id, "default")
        original_source = self.source.read_text()
        self.source.write_text("Changed launch context\n")
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            with self.assertRaisesRegex(ValueError, "stale-loadout-resolution"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 0)
        self.assertFalse(self.state.exists())
        self.source.write_text(original_source)
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        self.assertEqual(receipt.phase, ManagedLaunchPhase.SPAWNED)
        self.assertEqual(spawn.call_count, 1)
        snapshot = Store(self.state).read(receipt.saved_session_id)["managed_launch"]
        source = snapshot["resolution"]["sources"][0]
        self.assertEqual(source["supplied_text"], plan.resolution.sources[0].supplied_text)
        self.assertIn(f"Project root: {plan.start.worktree_path}\n", source["supplied_text"])

    def test_interrupted_intent_stage_retries_without_partial_plan_authority(self) -> None:
        plan = self.preview()
        with patch(
            "counterfoil_session.session_orchestration._publish_intent_link",
            side_effect=OSError("crash"),
        ):
            with self.assertRaisesRegex(OSError, "crash"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertFalse(
            (self.state / "managed-launch" / f"{plan.work_session_id}.json").exists()
        )
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        self.assertEqual(receipt.phase, ManagedLaunchPhase.SPAWNED)

    def test_symlink_source_and_cwd_redirection_refuse_before_spawn(self) -> None:
        with self.assertRaises(ValueError):
            preview_managed_session(
                self.project,
                "file:work/item.json",
                state_root=self.state,
                provider="codex",
                extra=("--cd", str(self.root)),
                retry_key="unsafe-options",
                context_byte_limit=10_000,
            )
        plan = self.preview()
        self.source.unlink()
        self.source.symlink_to(self.root / "owners.json")
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            with self.assertRaisesRegex(ValueError, "stale-loadout-resolution"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 0)
        self.assertFalse(self.state.exists())

    def test_main_launch_ignores_malformed_committed_sibling(self) -> None:
        sibling = self.project / ".counterfoil/projects/broken/project.json"
        sibling.parent.mkdir(parents=True)
        sibling.write_text("not valid JSON\n")
        declaration = self.project / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["context"] = ["context/guide.md"]
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "malformed sibling")

        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        self.assertEqual(receipt.phase, ManagedLaunchPhase.SPAWNED)
        self.assertEqual(spawn.call_count, 1)

    def test_snapshot_fsync_failure_leaves_no_published_file_for_retry(self) -> None:
        store = SimpleNamespace(directory=lambda _session_id: self.root)
        snapshot = {"saved_session_id": "saved", "resolution": {"requested_skills": []}}
        path = self.root / "launch-snapshots/launch-id.json"
        path.parent.mkdir(mode=0o700)

        with patch(
            "counterfoil_session.session_orchestration.os.fsync", side_effect=OSError("crash")
        ):
            with self.assertRaisesRegex(OSError, "crash"):
                _write_snapshot(store, snapshot, "launch-id")
        self.assertFalse(path.exists())
        self.assertEqual(_write_snapshot(store, snapshot, "launch-id"), path)

    def test_snapshot_directory_creation_retry_resyncs_parent(self) -> None:
        store = SimpleNamespace(directory=lambda _session_id: self.root)
        snapshot = {"saved_session_id": "saved", "resolution": {"requested_skills": []}}
        original_fsync = os.fsync
        root_identity = os.stat(self.root)
        with patch(
            "counterfoil_session.session_orchestration.os.fsync", side_effect=OSError("crash")
        ):
            with self.assertRaisesRegex(OSError, "crash"):
                _write_snapshot(store, snapshot, "launch-id")
        self.assertTrue((self.root / "launch-snapshots").is_dir())
        parent_synced = False

        def observe_fsync(descriptor: int) -> None:
            nonlocal parent_synced
            current = os.fstat(descriptor)
            if (current.st_dev, current.st_ino) == (
                root_identity.st_dev,
                root_identity.st_ino,
            ):
                parent_synced = True
            original_fsync(descriptor)

        with patch(
            "counterfoil_session.session_orchestration.os.fsync", side_effect=observe_fsync
        ):
            _write_snapshot(store, snapshot, "launch-id")
        self.assertTrue(parent_synced)

    def test_snapshot_exact_retry_resyncs_published_final_directory(self) -> None:
        store = SimpleNamespace(directory=lambda _session_id: self.root)
        snapshot = {"saved_session_id": "saved", "resolution": {"requested_skills": []}}
        folder = self.root / "launch-snapshots"
        folder.mkdir(mode=0o700)
        folder_identity = os.stat(folder)
        original_fsync = os.fsync

        def crash_on_folder_sync(descriptor: int) -> None:
            current = os.fstat(descriptor)
            if (current.st_dev, current.st_ino) == (
                folder_identity.st_dev,
                folder_identity.st_ino,
            ):
                raise OSError("crash after publishing final snapshot")
            original_fsync(descriptor)

        with patch(
            "counterfoil_session.session_orchestration.os.fsync",
            side_effect=crash_on_folder_sync,
        ):
            with self.assertRaisesRegex(OSError, "crash after publishing"):
                _write_snapshot(store, snapshot, "launch-id")
        path = folder / "launch-id.json"
        self.assertEqual(json.loads(path.read_text())["launch_id"], "launch-id")
        folder_synced_on_retry = False

        def observe_fsync(descriptor: int) -> None:
            nonlocal folder_synced_on_retry
            current = os.fstat(descriptor)
            if (current.st_dev, current.st_ino) == (
                folder_identity.st_dev,
                folder_identity.st_ino,
            ):
                folder_synced_on_retry = True
            original_fsync(descriptor)

        with patch(
            "counterfoil_session.session_orchestration.os.fsync", side_effect=observe_fsync
        ):
            self.assertEqual(_write_snapshot(store, snapshot, "launch-id"), path)
        self.assertTrue(folder_synced_on_retry)

    def test_concurrent_exact_snapshot_publication_never_reads_partial_file(self) -> None:
        store = SimpleNamespace(directory=lambda _session_id: self.root)
        snapshot = {"saved_session_id": "saved", "resolution": {"requested_skills": []}}
        entered, release = threading.Event(), threading.Event()
        original_fdopen = os.fdopen
        first = True
        gate = threading.Lock()

        def delay_first_writer(descriptor: int, mode: str):
            nonlocal first
            with gate:
                delayed = first
                first = False
            if delayed:
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("snapshot writer was not released")
            return original_fdopen(descriptor, mode)

        with (
            patch(
                "counterfoil_session.session_orchestration.os.fdopen",
                side_effect=delay_first_writer,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first_result = pool.submit(_write_snapshot, store, snapshot, "launch-id")
            self.assertTrue(entered.wait(10))
            second_result = pool.submit(_write_snapshot, store, snapshot, "launch-id")
            try:
                second_path = second_result.result(timeout=10)
            finally:
                release.set()
            self.assertEqual(first_result.result(timeout=10), second_path)

    def test_v2_attachment_refuses_replaced_checkout_before_provider(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        checkout = Path(plan.start.worktree_path)
        checkout.rename(checkout.with_name(checkout.name + "-moved"))
        checkout.mkdir()
        with patch(
            "counterfoil_session.launch._resolved_provider_command",
            return_value=["/usr/bin/true"],
        ):
            with self.assertRaisesRegex(ValueError, "checkout"):
                launch(Store(self.state), receipt.saved_session_id, "gemini")

    def test_v2_external_association_rechecks_checkout_after_snapshot(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )

        def replace_after_snapshot(store: Store, session_id: str) -> dict:
            selected = _launch_snapshot(store, session_id)
            checkout = Path(plan.start.worktree_path)
            checkout.rename(checkout.with_name(checkout.name + "-moved"))
            checkout.mkdir()
            return selected

        with patch(
            "counterfoil_session.launch._launch_snapshot", side_effect=replace_after_snapshot
        ):
            with self.assertRaisesRegex(ValueError, "checkout"):
                register_external_worker(
                    Store(self.state),
                    receipt.saved_session_id,
                    "claude",
                    "external-native-1",
                    vehicle="external",
                )
        self.assertEqual(len(Store(self.state).read(receipt.saved_session_id)["launches"]), 1)

    def test_internal_project_prompt_contains_only_selected_project_context(self) -> None:
        main = json.loads((self.project / ".counterfoil/project.json").read_text())
        main["context_packages"]["core"]["sources"][0]["path"] = "context/guide.md"
        (self.project / ".counterfoil/project.json").write_text(json.dumps(main) + "\n")
        for slug in ("alpha", "beta"):
            content = self.project / "content" / slug
            content.mkdir(parents=True)
            (content / "work.json").write_text('{"title":"Internal"}\n')
            (content / "guide.md").write_text(f"PRIVATE_{slug.upper()}_CONTEXT\n")
            directory = self.project / ".counterfoil/projects" / slug
            directory.mkdir(parents=True)
            (directory / "METHOD.md").write_text(f"{slug} method\n")
            (directory / "method.json").write_bytes(
                (self.project / ".counterfoil/method.json").read_bytes()
            )
            declaration = {
                "schema": "counterfoil-internal-project-v1",
                "project_id": f"project-{slug}",
                "slug": slug,
                "display_name": slug.title(),
                "content_scope": [f"content/{slug}"],
                "method_file": f".counterfoil/projects/{slug}/method.json",
                "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                "bindings": {"work": {"kind": "files", "path": f"content/{slug}"}},
                "context_packages": {
                    "core": {
                        "display_name": "Core",
                        "purpose": "Own context",
                        "revision": 1,
                        "sources": [
                            {
                                "source_id": "guide",
                                "path": f"content/{slug}/guide.md",
                                "required": True,
                                "transport": "supplied",
                            }
                        ],
                    }
                },
                "loadouts": {
                    "default": {
                        "display_name": "Default",
                        "purpose": "Own context",
                        "revision": 1,
                        "package_ids": ["core"],
                        "requested_skill_ids": [],
                    }
                },
                "default_loadout_id": "default",
            }
            (directory / "project.json").write_text(json.dumps(declaration) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "internal projects")
        plan = preview_managed_session(
            self.project,
            "file:content/alpha/work.json",
            state_root=self.state,
            project_id="project-alpha",
            provider="codex",
            retry_key="alpha-attempt",
            context_byte_limit=10_000,
        )
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        prompt = Store(self.state).read(receipt.saved_session_id)["managed_launch"]["prompt"]
        self.assertIn("PRIVATE_ALPHA_CONTEXT", prompt)
        self.assertNotIn("PRIVATE_BETA_CONTEXT", prompt)
        self.assertNotIn("Pinned launch context", prompt)
        self.assertIn(".counterfoil/projects/alpha/project.json", prompt)

    def test_v2_internal_attachment_refuses_changed_replica_identity(self) -> None:
        content = self.project / "content/alpha"
        content.mkdir(parents=True)
        (content / "work.json").write_text('{"title":"Internal"}\n')
        (content / "guide.md").write_text("PRIVATE_ALPHA_CONTEXT\n")
        directory = self.project / ".counterfoil/projects/alpha"
        directory.mkdir(parents=True)
        (directory / "METHOD.md").write_text("Alpha method\n")
        (directory / "method.json").write_bytes(
            (self.project / ".counterfoil/method.json").read_bytes()
        )
        declaration = {
            "schema": "counterfoil-internal-project-v1",
            "project_id": "project-alpha",
            "slug": "alpha",
            "display_name": "Alpha",
            "content_scope": ["content/alpha"],
            "method_file": ".counterfoil/projects/alpha/method.json",
            "guide_file": ".counterfoil/projects/alpha/METHOD.md",
            "bindings": {"work": {"kind": "files", "path": "content/alpha"}},
            "context_packages": {
                "core": {
                    "display_name": "Core",
                    "purpose": "Own context",
                    "revision": 1,
                    "sources": [
                        {
                            "source_id": "guide",
                            "path": "content/alpha/guide.md",
                            "required": True,
                            "transport": "supplied",
                        }
                    ],
                }
            },
            "loadouts": {
                "default": {
                    "display_name": "Default",
                    "purpose": "Own context",
                    "revision": 1,
                    "package_ids": ["core"],
                    "requested_skill_ids": [],
                }
            },
            "default_loadout_id": "default",
        }
        (directory / "project.json").write_text(json.dumps(declaration) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "internal project")
        plan = preview_managed_session(
            self.project,
            "file:content/alpha/work.json",
            state_root=self.state,
            project_id="project-alpha",
            provider="codex",
            retry_key="alpha-replica-attempt",
            context_byte_limit=10_000,
        )
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        with patch(
            "counterfoil_session.launch._resolved_provider_command",
            return_value=["/usr/bin/true"],
        ):
            self.assertEqual(launch(Store(self.state), receipt.saved_session_id, "gemini"), 0)
        identity_path = (
            Path(plan.start.worktree_path)
            / ".counterfoil/state/projects/project-alpha/replica.json"
        )
        identity = json.loads(identity_path.read_text())
        identity["replica_id"] = str(uuid.uuid4())
        identity_path.write_text(json.dumps(identity) + "\n")
        with patch(
            "counterfoil_session.launch._resolved_provider_command",
            return_value=["/usr/bin/true"],
        ):
            with self.assertRaisesRegex(ValueError, "replica"):
                launch(Store(self.state), receipt.saved_session_id, "gemini")

    def test_unknown_skill_stays_selected_and_retry_never_spawns_twice(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            first = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
            second = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(first.launch_id, second.launch_id)
        self.assertEqual(first.skill_states[0].state, "selected")
        self.assertFalse(first.fully_loaded)
        self.assertEqual(first.phase.value, "provider-spawned")
        self.assertEqual(
            WorkSessionStore(self.state).read(plan.work_session_id).state.value, "active"
        )
        snapshot = json.loads(
            (
                Store(self.state).directory(first.saved_session_id)
                / "launch-snapshots"
                / f"{first.launch_id}.json"
            ).read_text()
        )
        self.assertEqual(snapshot["schema"], "counterfoil-launch-instructions-v2")
        self.assertIn("Pinned launch context", snapshot["prompt"])
        self.assertEqual(snapshot["work_ref"], "file:work/item.json")

    def test_crash_after_spawn_request_requires_observation_without_respawn(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.side_effect = RuntimeError("launcher interrupted")
            with self.assertRaisesRegex(RuntimeError, "launcher interrupted"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(recovered.phase.value, "spawn-requested")
        self.assertEqual(recovered.process_state, "unknown")

    def test_child_environment_replaces_parent_launch_project_and_work(self) -> None:
        plan = self.preview()
        observed_path = self.root / "child-environment.json"
        fixture = self.root / "environment-fixture.py"
        fixture.write_text(
            "import os, json\nfrom pathlib import Path\n"
            f"Path({str(observed_path)!r}).write_text(json.dumps(dict(os.environ)))\n"
        )

        def fixture_spawn(_command, *, cwd, environment):
            process = subprocess.Popen([sys.executable, str(fixture)], cwd=cwd, env=environment)
            process.wait(timeout=3)
            return process

        inherited = {
            "COUNTERFOIL_SESSION_ID": "parent-session",
            "COUNTERFOIL_LAUNCH_ID": "parent-launch",
            "COUNTERFOIL_PROJECT_ID": "parent-project",
            "COUNTERFOIL_WORK_REF": "file:parent/work.json",
            "COUNTERFOIL_REPLICA_ID": "parent-replica",
            "COUNTERFOIL_RUNTIME_ID": "parent-runtime",
            "COUNTERFOIL_INVOCATION_ID": "parent-invocation",
            "COUNTERFOIL_PROJECTION_PATH": "/parent/projection.txt",
            "COUNTERFOIL_PROJECTION_DIGEST": "0" * 64,
        }
        with (
            patch.dict(os.environ, inherited),
            patch(
                "counterfoil_session.session_orchestration._spawn_provider",
                side_effect=fixture_spawn,
            ) as spawn,
        ):
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        environment = spawn.call_args.kwargs["environment"]
        self.assertEqual(json.loads(observed_path.read_text()), environment)
        self.assertEqual(environment["COUNTERFOIL_SESSION_ID"], receipt.saved_session_id)
        self.assertEqual(environment["COUNTERFOIL_LAUNCH_ID"], receipt.launch_id)
        self.assertEqual(environment["COUNTERFOIL_PROJECT_ID"], receipt.project_id)
        self.assertEqual(environment["COUNTERFOIL_WORK_REF"], receipt.work_ref)
        for key in inherited.keys() - {
            "COUNTERFOIL_SESSION_ID",
            "COUNTERFOIL_LAUNCH_ID",
            "COUNTERFOIL_PROJECT_ID",
            "COUNTERFOIL_WORK_REF",
        }:
            self.assertNotIn(key, environment)

    def test_initial_unknown_process_identity_stays_unknown_when_probe_improves(self) -> None:
        plan = self.preview()
        with (
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
            patch(
                "counterfoil_session.session_orchestration.process_probe",
                return_value=ProcessProbe("unknown"),
            ),
        ):
            spawn.return_value.pid = os.getpid()
            first = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        self.assertEqual(first.process_state, "unknown")
        recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(recovered.process_state, "unknown")

    def test_definite_no_process_spawn_failure_reconciles_and_allows_finish(self) -> None:
        plan = self.preview()
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            side_effect=FileNotFoundError("missing executable"),
        ) as spawn:
            with self.assertRaises(FileNotFoundError):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
            replay = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(recovered.phase.value, "spawn-failed")
        self.assertEqual(recovered.process_state, "not-running")
        self.assertEqual(replay.phase, recovered.phase)
        saved = Store(self.state).read(recovered.saved_session_id)
        self.assertEqual(saved["launches"][0]["status"], "launch-failed")
        self.assertIsNone(saved["launches"][0]["pid"])
        checkout = Path(plan.start.worktree_path)
        (checkout / "work/item.json").write_text(
            '{"title":"locally completed after failed spawn"}\n'
        )
        _git(checkout, "add", "work/item.json")
        _git(checkout, "commit", "-m", "complete synthetic work without provider")
        finish = preview_work_session_finish(
            main_project_ref(self.project),
            plan.work_session_id,
            state_root=self.state,
        )
        self.assertTrue(finish.ready, finish.findings)

    def test_failed_spawn_event_recovers_saved_reservation_after_crash(self) -> None:
        plan = self.preview()

        def crash_after_failure(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.FAILED:
                raise RuntimeError("crash after no-process event")

        with (
            patch(
                "counterfoil_session.session_orchestration._spawn_provider",
                side_effect=PermissionError(13, "refused"),
            ) as spawn,
            patch(
                "counterfoil_session.session_orchestration._checkpoint",
                side_effect=crash_after_failure,
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "crash after no-process event"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        saved_id = next(
            row
            for row in WorkSessionStore(self.state).read(plan.work_session_id).events
            if row.kind == "work-session-started"
        ).payload["receipt"]["saved_session_id"]
        self.assertEqual(Store(self.state).read(saved_id)["launches"][0]["status"], "reserved")
        with patch("counterfoil_session.session_orchestration._spawn_provider") as retry_spawn:
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        retry_spawn.assert_not_called()
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(recovered.process_state, "not-running")
        self.assertEqual(
            Store(self.state).read(saved_id)["launches"][0]["status"], "launch-failed"
        )

    def test_concurrent_exact_retry_has_one_spawn(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(
                        apply_managed_session,
                        plan,
                        expected_digest=plan.digest,
                        retry_key=plan.retry_key,
                    )
                    for _ in range(2)
                ]
                receipts = [future.result() for future in futures]
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(receipts[0].launch_id, receipts[1].launch_id)

    def test_two_process_retries_start_one_provider_command(self) -> None:
        marker = self.root / "spawn-count.txt"
        script = self.root / "provider_probe.py"
        script.write_text(
            "from pathlib import Path\n"
            f"with Path({str(marker)!r}).open('a') as output:\n"
            "    output.write('spawned\\n')\n"
        )
        declaration = self.project / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["providers"] = {
            "probe": {"command": [sys.executable, str(script), "{prompt}"]}
        }
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "probe provider")
        plan = preview_managed_session(
            self.project,
            "file:work/item.json",
            state_root=self.state,
            provider="probe",
            retry_key="two-process-attempt",
            context_byte_limit=10_000,
        )
        with ProcessPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_apply_in_process, plan) for _ in range(2)]
            receipts = [future.result(timeout=30) for future in futures]
        self.assertEqual(receipts[0]["launch_id"], receipts[1]["launch_id"])
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(marker.read_text().splitlines(), ["spawned"])

    def test_declared_external_quiescence_requires_exact_worker_and_revision(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            managed = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        store = Store(self.state)
        log = self.root / "external.jsonl"
        log.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {"cwd": str(Path(plan.start.worktree_path)), "id": "external-1"},
                }
            )
            + "\n"
        )
        external = register_external_worker(
            store,
            managed.saved_session_id,
            "codex",
            "external-1",
            vehicle="external",
            log=str(log),
        )
        journal = WorkSessionStore(self.state)
        view = journal.read(plan.work_session_id)
        self.assertEqual(view.events[-1].kind, "launch-association")
        with self.assertRaisesRegex(ValueError, "worker-not-quiescent"):
            acknowledge_external_worker_quiescence(
                store,
                managed.saved_session_id,
                external["id"],
                observed_state="unknown",
                expected_revision=view.revision,
                retry_key="quiesce-1",
            )
        self.assertEqual(journal.read(plan.work_session_id).revision, view.revision)
        code, output, errors = self.invoke(
            "session",
            "quiesce",
            "--session",
            managed.saved_session_id,
            "--launch",
            external["id"],
            "--observed-state",
            "not-running",
            "--expected-revision",
            str(view.revision),
            "--retry-key",
            "quiesce-1",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        result = json.loads(output)
        self.assertTrue(result["declared_quiescent"])
        self.assertEqual(journal.read(plan.work_session_id).events[-1].kind, "quiescence")
        repeated = acknowledge_external_worker_quiescence(
            store,
            managed.saved_session_id,
            external["id"],
            observed_state="not-running",
            expected_revision=view.revision,
            retry_key="quiesce-1",
        )
        self.assertEqual(result, repeated)
        with self.assertRaises(ValueError):
            acknowledge_external_worker_quiescence(
                store,
                managed.saved_session_id,
                managed.launch_id,
                observed_state="not-running",
                expected_revision=view.revision,
                retry_key="quiesce-other",
            )

    def test_recovery_rejects_reused_pid(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            apply_managed_session(plan, expected_digest=plan.digest, retry_key=plan.retry_key)
        with patch(
            "counterfoil_session.launch.process_probe",
            return_value=ProcessProbe("present", "reused-start"),
        ):
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(recovered.phase, ManagedLaunchPhase.SPAWNED)
        self.assertEqual(recovered.process_state, "not-running")

    def test_rendered_phase_crash_recovers_exact_snapshot_and_spawns_once(self) -> None:
        plan = self.preview()

        def interrupt(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.RENDERED:
                raise RuntimeError("simulated crash")

        with (
            patch(
                "counterfoil_session.session_orchestration._checkpoint", side_effect=interrupt
            ),
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
            self.assertEqual(spawn.call_count, 0)
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(recovered.phase, ManagedLaunchPhase.SPAWNED)
        self.assertIn(
            "Pinned launch context",
            Store(self.state).read(recovered.saved_session_id)["managed_launch"]["prompt"],
        )

    def test_started_phase_crash_recovers_without_second_worktree(self) -> None:
        plan = self.preview()

        def interrupt(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.STARTED:
                raise RuntimeError("simulated start crash")

        with patch(
            "counterfoil_session.session_orchestration._checkpoint", side_effect=interrupt
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated start crash"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(recovered.phase, ManagedLaunchPhase.SPAWNED)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(len(Store(self.state).sessions()), 1)

    def test_source_changed_after_reservation_never_spawns(self) -> None:
        plan = self.preview()

        def change_after_render(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.RENDERED:
                self.source.write_text("Changed after render\n")

        with (
            patch(
                "counterfoil_session.session_orchestration._checkpoint",
                side_effect=change_after_render,
            ),
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
        ):
            with self.assertRaisesRegex(ValueError, "stale-loadout-resolution"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
            self.assertEqual(spawn.call_count, 0)

    def test_lifecycle_quiescing_after_request_never_spawns(self) -> None:
        plan = self.preview()

        def begin_finish(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.SPAWN_REQUESTED:
                journal = WorkSessionStore(self.state)
                revision = journal.read(plan.work_session_id).revision
                journal.append(
                    plan.work_session_id,
                    expected_revision=revision,
                    kind="quiescing",
                    request_digest=plan.digest,
                    retry_key="finish-during-spawn",
                )

        with (
            patch(
                "counterfoil_session.session_orchestration._checkpoint",
                side_effect=begin_finish,
            ),
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
        ):
            with self.assertRaisesRegex(ValueError, "not active"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 0)

    def test_finish_waits_for_spawn_and_pid_registration(self) -> None:
        plan = self.preview()
        spawn_entered = threading.Event()
        release_spawn = threading.Event()
        finish_attempted = threading.Event()
        finish_acquired = threading.Event()
        from counterfoil_session.git_workspace import git_lifecycle_lock

        @contextlib.contextmanager
        def observed_finish_lock(repository):
            finish_attempted.set()
            with git_lifecycle_lock(repository):
                finish_acquired.set()
                yield

        def held_spawn(*args, **kwargs):
            spawn_entered.set()
            if not release_spawn.wait(10):
                raise AssertionError("spawn test gate timed out")
            return SimpleNamespace(pid=os.getpid())

        with (
            patch(
                "counterfoil_session.session_orchestration._spawn_provider",
                side_effect=held_spawn,
            ),
            patch(
                "counterfoil_session.work_session_finish.git_lifecycle_lock",
                observed_finish_lock,
            ),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            launch = executor.submit(
                apply_managed_session,
                plan,
                expected_digest=plan.digest,
                retry_key=plan.retry_key,
            )
            try:
                self.assertTrue(spawn_entered.wait(10), "launch did not reach spawn")
                finish = executor.submit(
                    preview_work_session_finish,
                    main_project_ref(self.project),
                    plan.work_session_id,
                    state_root=self.state,
                )
                self.assertTrue(finish_attempted.wait(10), "finish did not reach lock")
                finished_before_spawn = finish_acquired.wait(0.25)
            finally:
                release_spawn.set()
            receipt = launch.result(timeout=10)
            finish.result(timeout=10)
        self.assertFalse(finished_before_spawn, "finish quiesced during provider spawn")
        self.assertEqual(receipt.phase, ManagedLaunchPhase.SPAWNED)
        saved = Store(self.state).read(receipt.saved_session_id)
        worker = next(row for row in saved["launches"] if row["id"] == receipt.launch_id)
        self.assertEqual(worker["pid"], os.getpid())

    def test_source_changed_after_spawn_request_never_spawns(self) -> None:
        plan = self.preview()

        def change_source(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.SPAWN_REQUESTED:
                self.source.write_text("Changed after durable spawn request\n")

        with (
            patch(
                "counterfoil_session.session_orchestration._checkpoint",
                side_effect=change_source,
            ),
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
        ):
            with self.assertRaisesRegex(ValueError, "stale-loadout-resolution"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 0)

    def _assert_pre_spawn_pause_remains_retryable(
        self, pause_kind: str, clear_kind: str
    ) -> None:
        plan = self.preview()

        def pause_after_render(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.RENDERED:
                journal = WorkSessionStore(self.state)
                view = journal.read(plan.work_session_id)
                journal.append(
                    plan.work_session_id,
                    expected_revision=view.revision,
                    kind=pause_kind,
                    request_digest=plan.digest,
                    retry_key=f"pause-{pause_kind}",
                )

        with (
            patch(
                "counterfoil_session.session_orchestration._checkpoint",
                side_effect=pause_after_render,
            ),
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
        ):
            with self.assertRaises(ValueError):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 0)
        journal = WorkSessionStore(self.state)
        view = journal.read(plan.work_session_id)
        self.assertFalse(any(event.kind == "spawn-requested" for event in view.events))
        journal.append(
            plan.work_session_id,
            expected_revision=view.revision,
            kind=clear_kind,
            request_digest=plan.digest,
            retry_key=f"clear-{pause_kind}",
        )
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(recovered.phase, ManagedLaunchPhase.SPAWNED)
        self.assertEqual(spawn.call_count, 1)

    def test_blocker_before_spawn_request_does_not_consume_retry(self) -> None:
        self._assert_pre_spawn_pause_remains_retryable("blocked-active", "blocker-cleared")

    def test_recovery_required_before_spawn_request_does_not_consume_retry(self) -> None:
        self._assert_pre_spawn_pause_remains_retryable("recovery-required", "recovered")

    def test_spawned_event_crash_repairs_saved_launch_without_respawn(self) -> None:
        plan = self.preview()

        def interrupt(phase: ManagedLaunchPhase) -> None:
            if phase is ManagedLaunchPhase.SPAWNED:
                raise RuntimeError("simulated crash")

        with (
            patch(
                "counterfoil_session.session_orchestration._checkpoint", side_effect=interrupt
            ),
            patch("counterfoil_session.session_orchestration._spawn_provider") as spawn,
        ):
            spawn.return_value.pid = os.getpid()
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                apply_managed_session(
                    plan, expected_digest=plan.digest, retry_key=plan.retry_key
                )
        self.assertEqual(spawn.call_count, 1)
        recovered = recover_managed_session(plan.work_session_id, state_root=self.state)
        self.assertEqual(recovered.phase, ManagedLaunchPhase.SPAWNED)
        launch = next(
            row
            for row in Store(self.state).read(recovered.saved_session_id)["launches"]
            if row["id"] == recovered.launch_id
        )
        self.assertTrue(launch["instructions_supplied"])
        self.assertEqual(launch["pid"], os.getpid())

    def test_existing_managed_session_resumes_with_pinned_context_without_refresh(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            managed = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        Path(plan.start.worktree_path, "context/guide.md").write_text("Later edit\n")
        store = Store(self.state)
        with (
            patch.object(Store, "for_launch", side_effect=AssertionError("live refresh")),
            patch(
                "counterfoil_session.launch.context_inventory",
                side_effect=AssertionError("live context inventory"),
            ),
            patch(
                "counterfoil_session.launch._resolved_provider_command",
                return_value=["/usr/bin/true"],
            ),
        ):
            self.assertEqual(launch(store, managed.saved_session_id, "gemini"), 0)
        session = store.read(managed.saved_session_id)
        attached = session["launches"][-1]
        snapshot = json.loads(Path(attached["instruction_snapshot"]).read_text())
        self.assertEqual(snapshot["schema"], "counterfoil-launch-instructions-v2")
        self.assertIn("Pinned launch context", snapshot["prompt"])
        self.assertNotIn("Later edit", snapshot["prompt"])

    def test_optional_budget_omission_is_pinned_and_not_fully_supplied(self) -> None:
        declaration = self.project / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["context_packages"]["core"]["sources"][0]["required"] = False
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.project, "add", ".")
        _git(self.project, "commit", "-m", "optional context")
        plan = preview_managed_session(
            self.project,
            "file:work/item.json",
            state_root=self.state,
            provider="codex",
            retry_key="optional-attempt",
            context_byte_limit=1,
        )
        with patch("counterfoil_session.session_orchestration._spawn_provider") as spawn:
            spawn.return_value.pid = os.getpid()
            receipt = apply_managed_session(
                plan, expected_digest=plan.digest, retry_key=plan.retry_key
            )
        snapshot = Store(self.state).read(receipt.saved_session_id)["managed_launch"]
        self.assertFalse(receipt.context_fully_supplied)
        self.assertFalse(receipt.fully_loaded)
        self.assertEqual(snapshot["resolution"]["omissions"][0]["reason"], "context-budget")
        self.assertNotIn("Pinned launch context", snapshot["prompt"])


if __name__ == "__main__":
    unittest.main()
