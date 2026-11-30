"""Real Git evidence for digest-pinned managed work-session starts."""

from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import main as cli_main
from counterfoil_session.git_workspace import git_command
from counterfoil_session.launch import launch
from counterfoil_session.lifecycle import apply_work_session_start, preview_work_session_start
from counterfoil_session.project import initialize
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.replica import load_replica
from counterfoil_session.store import Store
from counterfoil_session.work_session_finish import (
    apply_work_session_finish,
    cleanup_work_session,
    preview_work_session_cleanup,
    preview_work_session_finish,
    recover_work_session,
)
from counterfoil_session.work_session_store import WorkSessionStore


def git(*argv: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=cwd, check=True, capture_output=True, text=True, timeout=10
    )
    return result.stdout.strip()


def finish_in_process(
    repository: Path,
    project_id: str,
    identifier: str,
    state_root: Path,
    digest: str,
    revision: int,
    retry_key: str,
) -> dict:
    return apply_work_session_finish(
        resolve_project(repository, project_id),
        identifier,
        state_root=state_root,
        expected_digest=digest,
        expected_revision=revision,
        retry_key=retry_key,
    ).as_dict()


class GitStartTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.state = self.root / "state"
        self.work_ref = "file:work/item.json"
        git("init", "-b", "main", cwd=self.project)
        git("config", "user.name", "Test Operator", cwd=self.project)
        git("config", "user.email", "test@example.invalid", cwd=self.project)
        (self.project / "work").mkdir()
        (self.project / "work/item.json").write_text('{"title":"Bounded work"}\n')
        owners = self.root / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "work"}},
                }
            )
        )
        self.manifest = initialize(self.project, owners=owners)
        self.set_policy()
        git("add", ".", cwd=self.project)
        git("commit", "-m", "base", cwd=self.project)

    def set_policy(
        self,
        *,
        integration_ref: str = "refs/heads/main",
        publication: str = "local-only",
        remote: str | None = None,
    ) -> None:
        manifest = json.loads((self.project / ".counterfoil/project.json").read_text())
        manifest["work_session"] = {
            "integration_ref": integration_ref,
            "publication": publication,
            "remote": remote,
            "required_checks": [
                {"id": "truth", "argv": ["git", "status", "--porcelain"], "timeout_seconds": 10}
            ],
        }
        (self.project / ".counterfoil/project.json").write_text(json.dumps(manifest) + "\n")

    def preview(self, *, retry_key: str = "attempt-1", **kwargs: object):
        return preview_work_session_start(
            self.project,
            self.work_ref,
            state_root=self.state,
            retry_key=retry_key,
            **kwargs,
        )

    def apply(self, plan, *, retry_key: str = "attempt-1", **kwargs: object):
        return apply_work_session_start(
            self.project,
            self.work_ref,
            state_root=self.state,
            expected_digest=plan.digest,
            retry_key=retry_key,
            **kwargs,
        )

    def started_work(self, key: str = "finish-start"):
        start = self.preview(retry_key=key)
        receipt = self.apply(start, retry_key=key)
        checkout = Path(receipt.worktree_path)
        (checkout / "work/item.json").write_text('{"title":"Finished work"}\n')
        git("add", "work/item.json", cwd=checkout)
        git(
            "-c",
            "user.name=Test Operator",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "work",
            cwd=checkout,
        )
        return receipt

    def finish_preview(self, receipt):
        return preview_work_session_finish(
            resolve_project(self.project, receipt.project_id),
            receipt.work_session_id,
            state_root=self.state,
        )

    def finish_apply(self, plan, *, retry_key: str = "finish-1"):
        return apply_work_session_finish(
            resolve_project(self.project, plan.project_id),
            plan.work_session_id,
            state_root=self.state,
            expected_digest=plan.digest,
            expected_revision=plan.revision,
            retry_key=retry_key,
        )

    def test_finish_local_only_reconciles_exact_head_and_retains_checkout(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        self.assertTrue(plan.ready, plan.findings)
        before = git("rev-parse", "main", cwd=self.project)
        self.assertEqual(plan.main_oid, before)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), before)
        finished = self.finish_apply(plan)
        self.assertEqual(finished.publication, "local-only")
        self.assertFalse(finished.remote_proven)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), finished.candidate_oid)
        self.assertEqual(
            git("merge-base", "--is-ancestor", receipt.head_oid, "main", cwd=self.project), ""
        )
        self.assertEqual(
            WorkSessionStore(self.state).read(receipt.work_session_id).state.value, "finished"
        )
        self.assertEqual(self.finish_apply(plan).candidate_oid, finished.candidate_oid)
        cleanup_plan = preview_work_session_cleanup(
            resolve_project(self.project, receipt.project_id),
            receipt.work_session_id,
            state_root=self.state,
        )
        cleanup = cleanup_work_session(
            resolve_project(self.project, receipt.project_id),
            receipt.work_session_id,
            state_root=self.state,
            expected_digest=cleanup_plan["digest"],
            expected_revision=cleanup_plan["revision"],
            retry_key="cleanup-1",
        )
        self.assertEqual(cleanup["retention"], "checkout-retained-private-state")
        self.assertTrue(Path(receipt.worktree_path).is_dir())
        self.assertTrue((Path(receipt.worktree_path) / ".counterfoil/state").exists())

    def test_finish_refuses_dirty_stale_and_failed_checks(self) -> None:
        receipt = self.started_work()
        checkout = Path(receipt.worktree_path)
        (checkout / "untracked.txt").write_text("private\n")
        self.assertIn("dirty-work-checkout", self.finish_preview(receipt).findings)
        (checkout / "untracked.txt").unlink()
        plan = self.finish_preview(receipt)
        (self.project / "other.txt").write_text("another session\n")
        git("add", "other.txt", cwd=self.project)
        git("commit", "-m", "advance main", cwd=self.project)
        with self.assertRaisesRegex(ValueError, "stale|changed"):
            self.finish_apply(plan)
        self.assertNotEqual(
            WorkSessionStore(self.state).read(receipt.work_session_id).state.value, "finished"
        )

    def test_two_sessions_rebuild_second_candidate_from_advanced_main(self) -> None:
        a = self.started_work("start-a")
        b_start = self.preview(retry_key="start-b")
        b = self.apply(b_start, retry_key="start-b")
        b_checkout = Path(b.worktree_path)
        (b_checkout / "other.txt").write_text("B\n")
        git("add", "other.txt", cwd=b_checkout)
        git(
            "-c",
            "user.name=Test Operator",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "B",
            cwd=b_checkout,
        )
        b_head = git("rev-parse", "HEAD", cwd=b_checkout)
        old_b = self.finish_preview(b)
        self.finish_apply(self.finish_preview(a), retry_key="finish-a")
        with self.assertRaisesRegex(ValueError, "stale|changed"):
            self.finish_apply(old_b, retry_key="finish-b")
        new_b = self.finish_preview(b)
        self.assertEqual(git("rev-parse", "HEAD", cwd=b_checkout), b_head)
        done_b = self.finish_apply(new_b, retry_key="finish-b")
        self.assertEqual(git("rev-parse", "main", cwd=self.project), done_b.candidate_oid)
        self.assertTrue(Path(a.worktree_path).is_dir())

    def test_two_remote_sessions_publish_exact_descendant(self) -> None:
        bare = self.remote_project()
        first = self.started_work("remote-start-a")
        second_plan = self.preview(retry_key="remote-start-b")
        second = self.apply(second_plan, retry_key="remote-start-b")
        second_checkout = Path(second.worktree_path)
        (second_checkout / "second.txt").write_text("Second synthetic work session\n")
        git("add", "second.txt", cwd=second_checkout)
        git(
            "-c",
            "user.name=Test Operator",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "second synthetic work",
            cwd=second_checkout,
        )

        old_second = self.finish_preview(second)
        first_done = self.finish_apply(self.finish_preview(first), retry_key="remote-finish-a")
        self.assertTrue(first_done.remote_proven)
        self.assertEqual(git("rev-parse", "main", cwd=bare), first_done.candidate_oid)
        with self.assertRaisesRegex(ValueError, "stale|changed"):
            self.finish_apply(old_second, retry_key="remote-finish-b")
        second_done = self.finish_apply(
            self.finish_preview(second), retry_key="remote-finish-b"
        )
        self.assertTrue(second_done.remote_proven)
        self.assertEqual(git("rev-parse", "main", cwd=bare), second_done.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), second_done.candidate_oid)
        self.assertEqual(
            git("merge-base", "--is-ancestor", first_done.candidate_oid, "main", cwd=bare),
            "",
        )
        self.assertEqual(
            WorkSessionStore(self.state).read(second.work_session_id).state.value,
            "finished",
        )

    def test_finish_rejects_wrong_project_and_rollback_switch(self) -> None:
        receipt = self.started_work()
        ref = resolve_project(self.project, receipt.project_id)
        from dataclasses import replace

        with self.assertRaises(ValueError):
            preview_work_session_finish(
                replace(ref, project_id="another"),
                receipt.work_session_id,
                state_root=self.state,
            )
        plan = self.finish_preview(receipt)
        with patch.dict(os.environ, {"COUNTERFOIL_WORK_SESSION_WRITES": "disabled"}):
            with self.assertRaisesRegex(ValueError, "disabled"):
                self.finish_apply(plan)
            with self.assertRaisesRegex(ValueError, "disabled"):
                recover_work_session(
                    ref, receipt.work_session_id, state_root=self.state, apply=True
                )
        self.assertNotEqual(
            WorkSessionStore(self.state).read(receipt.work_session_id).state.value, "finished"
        )

    def remote_project(self):
        bare = self.root / "remote.git"
        git("init", "--bare", "-b", "main", str(bare), cwd=self.root)
        git("remote", "add", "origin", str(bare), cwd=self.project)
        self.set_policy(publication="remote-required", remote="origin")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "require remote publication", cwd=self.project)
        git("push", "-u", "origin", "main", cwd=self.project)
        return bare

    def test_finish_remote_pushes_before_local_and_proves_exact_ref(self) -> None:
        bare = self.remote_project()
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        self.assertTrue(plan.ready, plan.findings)
        old_main = git("rev-parse", "main", cwd=self.project)
        finished = self.finish_apply(plan)
        self.assertEqual(finished.publication, "remote-required")
        self.assertTrue(finished.remote_proven)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), finished.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=bare), finished.candidate_oid)
        self.assertNotEqual(old_main, finished.candidate_oid)

    def test_remote_advancement_stales_old_plan_without_local_mutation(self) -> None:
        bare = self.remote_project()
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        old_main = git("rev-parse", "main", cwd=self.project)
        other = self.root / "other"
        git("clone", str(bare), str(other), cwd=self.root)
        (other / "remote.txt").write_text("remote advance\n")
        git("add", "remote.txt", cwd=other)
        git(
            "-c",
            "user.name=Other",
            "-c",
            "user.email=other@example.invalid",
            "commit",
            "-m",
            "remote change",
            cwd=other,
        )
        git("push", "origin", "main", cwd=other)
        with self.assertRaisesRegex(ValueError, "stale|remote"):
            self.finish_apply(plan)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), old_main)
        new_plan = self.finish_preview(receipt)
        self.assertTrue(new_plan.ready, new_plan.findings)
        finished = self.finish_apply(new_plan)
        self.assertEqual(git("rev-parse", "main", cwd=bare), finished.candidate_oid)

    def test_crash_after_remote_push_recovers_without_second_candidate(self) -> None:
        bare = self.remote_project()
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        old_main = git("rev-parse", "main", cwd=self.project)

        def crash(phase: str) -> None:
            if phase == "after-remote-publication":
                raise RuntimeError("crash after push")

        with patch("counterfoil_session.work_session_finish._checkpoint", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "crash after push"):
                self.finish_apply(plan)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), old_main)
        self.assertEqual(git("rev-parse", "main", cwd=bare), plan.candidate_oid)
        recovered = recover_work_session(
            resolve_project(self.project, receipt.project_id),
            receipt.work_session_id,
            state_root=self.state,
            apply=True,
            expected_digest=plan.digest,
            expected_revision=plan.revision,
            retry_key="finish-1",
        )
        self.assertEqual(recovered.candidate_oid, plan.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), plan.candidate_oid)

    def test_remote_push_lost_response_proves_exact_candidate_without_second_push(
        self,
    ) -> None:
        bare = self.remote_project()
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        original = git_command
        pushes = 0

        def lose_first_response(project: Path, *arguments: str, **options: object) -> str:
            nonlocal pushes
            if arguments[:1] == ("push",):
                pushes += 1
                result = original(project, *arguments, **options)
                if pushes == 1:
                    raise ValueError("push response lost after remote accepted")
                return result
            return original(project, *arguments, **options)

        with patch(
            "counterfoil_session.work_session_finish.git_command",
            side_effect=lose_first_response,
        ):
            finished = self.finish_apply(plan)
        self.assertEqual(pushes, 1)
        self.assertEqual(finished.candidate_oid, plan.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=bare), plan.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), plan.candidate_oid)

    def test_crash_after_local_integration_recovers_without_remerging(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)

        def crash(phase: str) -> None:
            if phase == "after-local-integration":
                raise RuntimeError("crash after local")

        with patch("counterfoil_session.work_session_finish._checkpoint", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "crash after local"):
                self.finish_apply(plan)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), plan.candidate_oid)
        recovered = recover_work_session(
            resolve_project(self.project, receipt.project_id),
            receipt.work_session_id,
            state_root=self.state,
            apply=True,
            expected_digest=plan.digest,
            expected_revision=plan.revision,
            retry_key="finish-1",
        )
        self.assertEqual(recovered.candidate_oid, plan.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), plan.candidate_oid)

    def test_conflict_and_failed_required_check_do_not_finish(self) -> None:
        receipt = self.started_work()
        (self.project / "work/item.json").write_text('{"title":"main conflict"}\n')
        git("add", "work/item.json", cwd=self.project)
        git("commit", "-m", "conflict", cwd=self.project)
        conflict = self.finish_preview(receipt)
        self.assertIn("blocked-conflict", conflict.findings)
        self.assertNotEqual(
            WorkSessionStore(self.state).read(receipt.work_session_id).state.value, "finished"
        )

    def test_failed_configured_check_and_weakened_work_policy_block_finish(self) -> None:
        manifest = json.loads((self.project / ".counterfoil/project.json").read_text())
        manifest["work_session"]["required_checks"] = [
            {"id": "truth", "argv": ["false"], "timeout_seconds": 10}
        ]
        (self.project / ".counterfoil/project.json").write_text(json.dumps(manifest) + "\n")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "failing check", cwd=self.project)
        receipt = self.started_work()
        failed = self.finish_preview(receipt)
        self.assertIn("required-check-failed:truth", failed.findings)
        self.assertNotEqual(
            WorkSessionStore(self.state).read(receipt.work_session_id).state.value, "finished"
        )
        work_manifest = Path(receipt.worktree_path) / ".counterfoil/project.json"
        weakened = json.loads(work_manifest.read_text())
        weakened["work_session"]["required_checks"] = [
            {"id": "weakened", "argv": ["true"], "timeout_seconds": 10}
        ]
        work_manifest.write_text(json.dumps(weakened) + "\n")
        git("add", ".counterfoil/project.json", cwd=Path(receipt.worktree_path))
        git("commit", "-m", "weaken policy", cwd=Path(receipt.worktree_path))
        self.assertIn("work-branch-policy-changed", self.finish_preview(receipt).findings)

    def test_reserved_launch_and_dirty_main_block_finish(self) -> None:
        receipt = self.started_work()
        journal = WorkSessionStore(self.state)
        for phase in ("work-session-started", "loadout-pinned", "launch-reserved"):
            view = journal.read(receipt.work_session_id)
            journal.append(
                receipt.work_session_id,
                expected_revision=view.revision,
                kind=phase,
                request_digest="1" * 64,
                retry_key=f"test-{phase}",
                payload={},
            )
        plan = self.finish_preview(receipt)
        self.assertIn("launch-reservation-unreconciled", plan.findings)
        (self.project / "dirty.txt").write_text("main dirty\n")
        self.assertIn("dirty-integration-checkout", self.finish_preview(receipt).findings)
        self.assertNotEqual(journal.read(receipt.work_session_id).state.value, "finished")

    def test_candidate_worktree_crash_is_resumed_without_rewriting_work(self) -> None:
        receipt = self.started_work()
        work_head = git("rev-parse", "HEAD", cwd=Path(receipt.worktree_path))

        def crash(phase: str) -> None:
            if phase == "after-candidate-worktree":
                raise RuntimeError("candidate crash")

        with patch("counterfoil_session.work_session_finish._checkpoint", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "candidate crash"):
                self.finish_preview(receipt)
        plan = self.finish_preview(receipt)
        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(git("rev-parse", "HEAD", cwd=Path(receipt.worktree_path)), work_head)
        self.assertEqual(self.finish_apply(plan).candidate_oid, plan.candidate_oid)

    def test_cleanup_crash_replays_exact_plan_and_retains_private_checkout(self) -> None:
        receipt = self.started_work()
        self.finish_apply(self.finish_preview(receipt))
        selected = resolve_project(self.project, receipt.project_id)
        plan = preview_work_session_cleanup(
            selected, receipt.work_session_id, state_root=self.state
        )

        def crash(phase: str) -> None:
            if phase == "after-candidate-cleanup":
                raise RuntimeError("cleanup crash")

        with patch("counterfoil_session.work_session_finish._checkpoint", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "cleanup crash"):
                cleanup_work_session(
                    selected,
                    receipt.work_session_id,
                    state_root=self.state,
                    expected_digest=plan["digest"],
                    expected_revision=plan["revision"],
                    retry_key="cleanup-crash",
                )
        done = cleanup_work_session(
            selected,
            receipt.work_session_id,
            state_root=self.state,
            expected_digest=plan["digest"],
            expected_revision=plan["revision"],
            retry_key="cleanup-crash",
        )
        self.assertEqual(done["retention"], "checkout-retained-private-state")
        self.assertTrue((Path(receipt.worktree_path) / ".counterfoil/state").exists())

    def test_cleanup_apply_refuses_missing_path_with_live_git_metadata(self) -> None:
        receipt = self.started_work()
        self.finish_apply(self.finish_preview(receipt))
        selected = resolve_project(self.project, receipt.project_id)
        plan = preview_work_session_cleanup(
            selected, receipt.work_session_id, state_root=self.state
        )
        from counterfoil_session.work_session_finish import _append

        def crash_after_cleanup_intent(*args: object, **kwargs: object) -> None:
            _append(*args, **kwargs)
            if args[2] == "cleanup" and args[3].get("phase") == "intent":
                raise RuntimeError("cleanup intent committed")

        with patch(
            "counterfoil_session.work_session_finish._append",
            side_effect=crash_after_cleanup_intent,
        ):
            with self.assertRaisesRegex(RuntimeError, "cleanup intent committed"):
                cleanup_work_session(
                    selected,
                    receipt.work_session_id,
                    state_root=self.state,
                    expected_digest=plan["digest"],
                    expected_revision=plan["revision"],
                    retry_key="missing-live-metadata",
                )
        candidate = Path(plan["candidates"][0]["path"])
        candidate.rename(self.root / "moved-candidate")
        with self.assertRaisesRegex(ValueError, "metadata|Candidate"):
            cleanup_work_session(
                selected,
                receipt.work_session_id,
                state_root=self.state,
                expected_digest=plan["digest"],
                expected_revision=plan["revision"],
                retry_key="missing-live-metadata",
            )

    def test_external_worker_needs_explicit_quiescence(self) -> None:
        receipt = self.started_work()
        Store(self.state).update(
            receipt.saved_session_id,
            lambda value: value["launches"].append(
                {
                    "id": "external-1",
                    "launcher": "external",
                    "provider_session_id": "provider-owned-1",
                    "work_ref": self.work_ref,
                    "status": "external",
                }
            ),
        )
        journal = WorkSessionStore(self.state)
        view = journal.read(receipt.work_session_id)
        journal.append(
            receipt.work_session_id,
            expected_revision=view.revision,
            kind="launch-association",
            request_digest="3" * 64,
            retry_key="associated-external",
            payload={
                "launch_id": "external-1",
                "saved_session_id": receipt.saved_session_id,
                "provider_session_id": "provider-owned-1",
                "work_ref": self.work_ref,
            },
        )
        blocked = self.finish_preview(receipt)
        self.assertIn("external-worker-quiescence-unknown", blocked.findings)
        view = journal.read(receipt.work_session_id)
        journal.append(
            receipt.work_session_id,
            expected_revision=view.revision,
            kind="quiescence",
            request_digest="2" * 64,
            retry_key="quiesced-external",
            payload={
                "launch_id": "external-1",
                "declared_quiescent": True,
                "observed_state": "not-running",
                "saved_session_id": receipt.saved_session_id,
                "provider_session_id": "provider-owned-1",
                "work_ref": self.work_ref,
            },
        )
        self.assertTrue(self.finish_preview(receipt).ready)

    def test_remote_push_rejection_rebuilds_and_rechecks_before_local_main(self) -> None:
        bare = self.remote_project()
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        old_main = git("rev-parse", "main", cwd=self.project)
        other = self.root / "racing-clone"
        git("clone", str(bare), str(other), cwd=self.root)
        original = git_command
        raced = False

        def race(project: Path, *arguments: str, **options: object) -> str:
            nonlocal raced
            if arguments[:1] == ("push",) and not raced:
                raced = True
                self.assertEqual(git("rev-parse", "main", cwd=self.project), old_main)
                (other / "racer.txt").write_text("racer\n")
                git("add", "racer.txt", cwd=other)
                git(
                    "-c",
                    "user.name=Racer",
                    "-c",
                    "user.email=racer@example.invalid",
                    "commit",
                    "-m",
                    "race",
                    cwd=other,
                )
                git("push", "origin", "main", cwd=other)
            return original(project, *arguments, **options)

        with patch("counterfoil_session.work_session_finish.git_command", side_effect=race):
            finished = self.finish_apply(plan)
        self.assertTrue(raced)
        self.assertNotEqual(finished.candidate_oid, plan.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=bare), finished.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), finished.candidate_oid)

    def test_rollback_blocks_start_apply_before_state_creation(self) -> None:
        plan = self.preview(retry_key="rollback-start")
        with patch.dict(os.environ, {"COUNTERFOIL_WORK_SESSION_WRITES": "disabled"}):
            with self.assertRaisesRegex(ValueError, "disabled"):
                self.apply(plan, retry_key="rollback-start")
        self.assertFalse(self.state.exists())

    def test_local_main_advancing_after_remote_push_rebuilds_checked_descendant(self) -> None:
        bare = self.remote_project()
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        advanced = False

        def advance(phase: str) -> None:
            nonlocal advanced
            if phase == "after-remote-publication" and not advanced:
                advanced = True
                (self.project / "local-racer.txt").write_text("local change\n")
                git("add", "local-racer.txt", cwd=self.project)
                git("commit", "-m", "local concurrent change", cwd=self.project)

        with patch("counterfoil_session.work_session_finish._checkpoint", side_effect=advance):
            finished = self.finish_apply(plan)
        self.assertTrue(advanced)
        self.assertNotEqual(finished.candidate_oid, plan.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=bare), finished.candidate_oid)
        self.assertEqual(git("rev-parse", "main", cwd=self.project), finished.candidate_oid)
        self.assertTrue((self.project / "local-racer.txt").is_file())

    def test_finish_and_cleanup_cli_use_explicit_plan_values(self) -> None:
        receipt = self.started_work()

        def command(*args: str):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli_main(["--state-dir", str(self.state), *args])
            return code, json.loads(output.getvalue())

        code, plan = command(
            "session",
            "finish",
            receipt.work_session_id,
            "--project",
            str(self.project),
            "--json",
        )
        self.assertEqual(code, 0)
        self.assertTrue(plan["ready"])
        code, finished = command(
            "session",
            "finish",
            receipt.work_session_id,
            "--project",
            str(self.project),
            "--apply",
            "--expected-digest",
            plan["digest"],
            "--expected-revision",
            str(plan["revision"]),
            "--retry-key",
            "finish-cli",
            "--json",
        )
        self.assertEqual(code, 0)
        self.assertEqual(finished["schema"], "counterfoil-work-session-finish-receipt-v1")
        code, recovery = command(
            "session",
            "recover",
            receipt.work_session_id,
            "--project",
            str(self.project),
            "--json",
        )
        self.assertEqual(code, 0)
        self.assertEqual(recovery["schema"], "counterfoil-work-session-finish-recovery-v1")
        self.assertFalse(recovery["requires_apply"])
        code, cleanup = command(
            "session",
            "cleanup",
            receipt.work_session_id,
            "--project",
            str(self.project),
            "--json",
        )
        self.assertEqual(code, 0)
        self.assertEqual(cleanup["retention"], "checkout-retained-private-state")

    def test_main_policy_change_after_start_blocks_finish(self) -> None:
        receipt = self.started_work()
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["work_session"]["required_checks"] = [
            {"id": "weaker", "argv": ["git", "status"], "timeout_seconds": 10}
        ]
        manifest_path.write_text(json.dumps(manifest) + "\n")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "weaken main checks", cwd=self.project)
        blocked = self.finish_preview(receipt)
        self.assertIn("main-policy-changed", blocked.findings)

    def test_legacy_launch_after_finished_cannot_spawn_or_append_worker(self) -> None:
        receipt = self.started_work()
        self.finish_apply(self.finish_preview(receipt))
        store = Store(self.state)
        before = store.read(receipt.saved_session_id)["launches"]
        snapshots = store.directory(receipt.saved_session_id) / "launch-snapshots"
        self.assertFalse(snapshots.exists())
        with patch(
            "counterfoil_session.launch.provider_command", return_value=["/usr/bin/true"]
        ):
            with self.assertRaisesRegex(ValueError, "active|finished"):
                launch(store, receipt.saved_session_id, "gemini")
        self.assertEqual(store.read(receipt.saved_session_id)["launches"], before)
        self.assertFalse(snapshots.exists())

    def test_legacy_managed_launch_while_active_can_exit_then_finish(self) -> None:
        receipt = self.started_work()
        store = Store(self.state)
        with patch(
            "counterfoil_session.launch.provider_command", return_value=["/usr/bin/true"]
        ):
            self.assertEqual(launch(store, receipt.saved_session_id, "gemini"), 0)
        worker = store.read(receipt.saved_session_id)["launches"][0]
        self.assertEqual(worker["status"], "exited")
        associations = [
            row.payload
            for row in WorkSessionStore(self.state).read(receipt.work_session_id).events
            if row.kind == "launch-association"
        ]
        self.assertEqual(len(associations), 1)
        self.assertEqual(associations[0]["launch_id"], worker["id"])
        self.assertEqual(associations[0]["saved_session_id"], receipt.saved_session_id)
        plan = self.finish_preview(receipt)
        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(self.finish_apply(plan).work_session_id, receipt.work_session_id)

    def test_legacy_launch_paused_before_reservation_cannot_cross_finish_quiesce(
        self,
    ) -> None:
        receipt = self.started_work()
        arrived = threading.Event()
        resume = threading.Event()
        from counterfoil_session.launch import _persist_instruction_snapshot

        def pause_snapshot(*args: object, **kwargs: object):
            arrived.set()
            if not resume.wait(10):
                raise AssertionError("launch pause timed out")
            return _persist_instruction_snapshot(*args, **kwargs)

        with (
            patch(
                "counterfoil_session.launch.provider_command", return_value=["/usr/bin/true"]
            ),
            patch(
                "counterfoil_session.launch._persist_instruction_snapshot",
                side_effect=pause_snapshot,
            ),
            concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool,
        ):
            future = pool.submit(launch, Store(self.state), receipt.saved_session_id, "gemini")
            self.assertTrue(arrived.wait(10))
            plan = self.finish_preview(receipt)
            self.assertTrue(plan.ready, plan.findings)
            resume.set()
            with self.assertRaisesRegex(ValueError, "active|quiescing"):
                future.result(timeout=10)
        self.assertEqual(Store(self.state).read(receipt.saved_session_id)["launches"], [])

    def test_finish_rechecks_new_saved_worker_after_initial_binding(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        from counterfoil_session.work_session_finish import _assert_plan

        inserted = False

        def insert_after_check(binding, selected, *, initial: bool):
            nonlocal inserted
            _assert_plan(binding, selected, initial=initial)
            if not inserted:
                inserted = True
                Store(self.state).update(
                    receipt.saved_session_id,
                    lambda saved: saved["launches"].append(
                        {"id": "late-worker", "status": "starting", "pid": None}
                    ),
                )

        with patch(
            "counterfoil_session.work_session_finish._assert_plan",
            side_effect=insert_after_check,
        ):
            with self.assertRaisesRegex(ValueError, "worker|stale"):
                self.finish_apply(plan)
        self.assertNotEqual(
            WorkSessionStore(self.state).read(receipt.work_session_id).state.value,
            "finished",
        )

    def test_finish_refuses_exited_worker_without_lifecycle_association(self) -> None:
        receipt = self.started_work()
        Store(self.state).update(
            receipt.saved_session_id,
            lambda saved: saved["launches"].append(
                {"id": "unassociated-exited", "status": "exited", "pid": None}
            ),
        )
        blocked = self.finish_preview(receipt)
        self.assertIn("worker-unassociated", blocked.findings)

    def test_concurrent_exact_finish_retries_return_one_receipt(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(self.finish_apply, plan, retry_key="same-finish") for _ in range(2)
            ]
            results = [future.result() for future in futures]
        self.assertEqual(results[0].as_dict(), results[1].as_dict())
        self.assertEqual(
            len(
                [
                    row
                    for row in WorkSessionStore(self.state).read(receipt.work_session_id).events
                    if row.kind == "finished"
                ]
            ),
            1,
        )

    def test_two_process_exact_finish_retries_return_one_receipt(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        with concurrent.futures.ProcessPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    finish_in_process,
                    self.project,
                    receipt.project_id,
                    receipt.work_session_id,
                    self.state,
                    plan.digest,
                    plan.revision,
                    "two-process-finish",
                )
                for _ in range(2)
            ]
            results = [future.result(timeout=45) for future in futures]
        self.assertEqual(results[0], results[1])

    def test_cleanup_refuses_ignored_private_candidate_bytes(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        self.finish_apply(plan)
        candidate_private = Path(plan.candidate_path) / ".counterfoil/state/private.marker"
        candidate_private.parent.mkdir(parents=True)
        candidate_private.write_text("retain this private byte\n")
        with self.assertRaisesRegex(ValueError, "ignored|untracked"):
            preview_work_session_cleanup(
                resolve_project(self.project, receipt.project_id),
                receipt.work_session_id,
                state_root=self.state,
            )
        self.assertEqual(candidate_private.read_text(), "retain this private byte\n")

    def test_cleanup_refuses_recreated_candidate_at_same_path_and_oid(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        finished = self.finish_apply(plan)
        candidate = Path(plan.candidate_path)
        first_inode = candidate.stat().st_ino
        git("worktree", "remove", str(candidate), cwd=self.project)
        git(
            "worktree",
            "add",
            "--detach",
            str(candidate),
            finished.candidate_oid,
            cwd=self.project,
        )
        self.assertNotEqual(candidate.stat().st_ino, first_inode)
        self.assertEqual(git("rev-parse", "HEAD", cwd=candidate), finished.candidate_oid)
        with self.assertRaisesRegex(ValueError, "candidate|Candidate|ownership"):
            preview_work_session_cleanup(
                resolve_project(self.project, receipt.project_id),
                receipt.work_session_id,
                state_root=self.state,
            )

    def test_cleanup_refuses_replaced_candidate_git_marker(self) -> None:
        receipt = self.started_work()
        plan = self.finish_preview(receipt)
        self.finish_apply(plan)
        candidate = Path(plan.candidate_path)
        marker = candidate / ".git"
        content = marker.read_bytes()
        marker_inode = marker.stat().st_ino
        marker.unlink()
        marker.write_bytes(content)
        self.assertNotEqual(marker.stat().st_ino, marker_inode)
        self.assertEqual(git("rev-parse", "HEAD", cwd=candidate), plan.candidate_oid)
        with self.assertRaisesRegex(ValueError, "candidate|Candidate|ownership"):
            preview_work_session_cleanup(
                resolve_project(self.project, receipt.project_id),
                receipt.work_session_id,
                state_root=self.state,
            )

    def test_clean_main_preview_is_read_only_and_apply_binds_fresh_replica(self) -> None:
        before = git("status", "--porcelain", "--untracked-files=all", cwd=self.project)
        head = git("rev-parse", "HEAD", cwd=self.project)
        plan = self.preview()

        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(plan.repository.integration_oid, head)
        self.assertEqual(plan.repository.integration_ref, "refs/heads/main")
        self.assertEqual(plan.publication, "local-only")
        self.assertFalse(self.state.exists())
        self.assertEqual(
            git("status", "--porcelain", "--untracked-files=all", cwd=self.project), before
        )
        self.assertFalse(Path(plan.worktree_path).exists())

        receipt = self.apply(plan)
        checkout = Path(receipt.worktree_path)
        self.assertEqual(receipt.base_oid, head)
        self.assertEqual(receipt.policy_digest, plan.policy_digest)
        self.assertEqual(receipt.branch_ref, f"refs/heads/counterfoil/{plan.work_session_id}")
        self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), head)
        self.assertEqual(
            (checkout / "work/item.json").read_bytes(), b'{"title":"Bounded work"}\n'
        )
        self.assertEqual(load_replica(checkout).replica_id, receipt.replica_id)
        self.assertFalse((self.project / ".counterfoil/state/replica.json").exists())
        saved = Store(self.state).read(receipt.saved_session_id)
        self.assertEqual(saved["work_session_id"], plan.work_session_id)
        self.assertEqual(saved["project"], str(checkout))
        self.assertEqual(saved["work_ref"], self.work_ref)
        view = WorkSessionStore(self.state).read(plan.work_session_id)
        self.assertEqual(view.state.value, "active")
        self.assertEqual(view.identity.project_path, str(checkout))
        self.assertEqual(self.apply(plan).as_dict(), receipt.as_dict())

    def test_missing_policy_and_cli_downgrade_are_refused(self) -> None:
        manifest = json.loads((self.project / ".counterfoil/project.json").read_text())
        del manifest["work_session"]
        (self.project / ".counterfoil/project.json").write_text(json.dumps(manifest) + "\n")
        with self.assertRaisesRegex(ValueError, "policy-required"):
            self.preview()
        self.set_policy(publication="remote-required", remote="origin")
        with self.assertRaisesRegex(ValueError, "policy|publication"):
            self.preview(publication="local-only")
        with self.assertRaisesRegex(ValueError, "policy|integration"):
            self.preview(integration_ref="refs/heads/elsewhere")

    def test_hidden_work_edit_is_not_ready_and_never_provisions(self) -> None:
        work = self.project / "work/item.json"
        original = work.read_bytes()
        git("update-index", "--assume-unchanged", "work/item.json", cwd=self.project)
        work.write_text('{"title":"hidden local Work"}\n')
        self.assertEqual(git("status", "--porcelain", cwd=self.project), "")
        changed = self.preview()
        self.assertFalse(changed.ready)
        self.assertIn("uncommitted-work-owner", changed.findings)
        self.assertFalse(self.state.exists())
        work.write_bytes(original)
        ready = self.preview()

        def hidden_edit(phase: str) -> None:
            if phase == "after-provision-intent":
                work.write_text('{"title":"hidden race"}\n')

        with patch("counterfoil_session.lifecycle._start_checkpoint", side_effect=hidden_edit):
            with self.assertRaisesRegex(ValueError, "Work owner|committed"):
                self.apply(ready)
        self.assertFalse(Path(ready.worktree_path).exists())
        self.assertEqual(git("branch", "--list", "counterfoil/*", cwd=self.project), "")

    def test_assume_unchanged_manifest_cannot_weaken_committed_policy(self) -> None:
        manifest_path = self.project / ".counterfoil/project.json"
        original = manifest_path.read_bytes()
        changed = json.loads(manifest_path.read_text())
        changed["work_session"]["required_checks"] = [
            {"id": "weakened", "argv": ["true"], "timeout_seconds": 10}
        ]
        git("update-index", "--assume-unchanged", ".counterfoil/project.json", cwd=self.project)
        manifest_path.write_text(json.dumps(changed) + "\n")
        self.assertEqual(git("status", "--porcelain", cwd=self.project), "")

        plan = self.preview()
        self.assertFalse(plan.ready)
        self.assertIn("uncommitted-work-session-policy", plan.findings)

        manifest_path.write_bytes(original)
        ready = self.preview(retry_key="late-policy-downgrade")
        self.assertTrue(ready.ready, ready.findings)

        def weaken_after_intent(reached: str) -> None:
            if reached == "after-provision-intent":
                manifest_path.write_text(json.dumps(changed) + "\n")

        with patch(
            "counterfoil_session.lifecycle._start_checkpoint", side_effect=weaken_after_intent
        ):
            with self.assertRaisesRegex(ValueError, "Committed work-session policy"):
                self.apply(ready, retry_key="late-policy-downgrade")
        self.assertEqual(
            WorkSessionStore(self.state).read(ready.work_session_id).state.value, "planned"
        )

    def test_retry_is_bound_to_exact_source_checkout_even_with_shared_project_id(self) -> None:
        clone = self.root / "other-checkout"
        git("clone", str(self.project), str(clone), cwd=self.root)
        active_plan = self.preview(retry_key="same-active")
        self.apply(active_plan, retry_key="same-active")
        with self.assertRaisesRegex(ValueError, "source|checkout|identity|path|digest"):
            apply_work_session_start(
                clone,
                self.work_ref,
                state_root=self.state,
                expected_digest=active_plan.digest,
                retry_key="same-active",
            )

        intent_plan = self.preview(retry_key="same-intent")
        with patch("counterfoil_session.lifecycle._start_checkpoint") as checkpoint:
            checkpoint.side_effect = lambda reached: (
                (_ for _ in ()).throw(RuntimeError("paused"))
                if reached == "after-provision-intent"
                else None
            )
            with self.assertRaisesRegex(RuntimeError, "paused"):
                self.apply(intent_plan, retry_key="same-intent")
        with self.assertRaisesRegex(ValueError, "source|checkout|identity|path|digest"):
            apply_work_session_start(
                clone,
                self.work_ref,
                state_root=self.state,
                expected_digest=intent_plan.digest,
                retry_key="same-intent",
            )
        self.assertFalse(Path(intent_plan.worktree_path).exists())

    def test_session_id_includes_work_policy_repository_and_state_pins(self) -> None:
        key = "same-operator-key"
        first = self.preview(retry_key=key)
        self.assertEqual(self.preview(retry_key=key).work_session_id, first.work_session_id)
        (self.project / "work/other.json").write_text('{"title":"Other work"}\n')
        git("add", "work/other.json", cwd=self.project)
        git("commit", "-m", "another Work", cwd=self.project)
        other = preview_work_session_start(
            self.project,
            "file:work/other.json",
            state_root=self.state,
            retry_key=key,
        )
        self.assertNotEqual(first.work_session_id, other.work_session_id)
        second_state = preview_work_session_start(
            self.project,
            "file:work/other.json",
            state_root=self.root / "second-state",
            retry_key=key,
        )
        self.assertNotEqual(other.work_session_id, second_state.work_session_id)
        clone = self.root / "other-repository"
        git("clone", str(self.project), str(clone), cwd=self.root)
        cloned = preview_work_session_start(
            clone,
            "file:work/other.json",
            state_root=self.state,
            retry_key=key,
        )
        self.assertNotEqual(other.work_session_id, cloned.work_session_id)
        changed = json.loads((self.project / ".counterfoil/project.json").read_text())
        changed["work_session"]["required_checks"] = [
            {"id": "new-check", "argv": ["git", "status"], "timeout_seconds": 10}
        ]
        (self.project / ".counterfoil/project.json").write_text(json.dumps(changed) + "\n")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "policy revision", cwd=self.project)
        revised = preview_work_session_start(
            self.project,
            "file:work/other.json",
            state_root=self.state,
            retry_key=key,
        )
        self.assertNotEqual(other.work_session_id, revised.work_session_id)

    def test_detached_dirty_missing_ref_and_existing_target_are_blocked(self) -> None:
        dirty = self.project / "work/item.json"
        dirty.write_text('{"title":"dirty"}\n')
        self.assertFalse(self.preview().ready)
        git("checkout", "--", "work/item.json", cwd=self.project)
        git("checkout", "--detach", cwd=self.project)
        self.assertFalse(self.preview().ready)
        git("switch", "main", cwd=self.project)
        self.set_policy(integration_ref="refs/heads/missing")
        self.assertFalse(self.preview().ready)
        self.set_policy()
        plan = self.preview()
        Path(plan.worktree_path).mkdir(parents=True)
        self.assertFalse(self.preview().ready)

    def test_non_git_unadopted_and_private_owner_are_refused(self) -> None:
        bare = self.root / "not-git"
        bare.mkdir()
        with self.assertRaisesRegex(ValueError, "Git|repository|adopt"):
            preview_work_session_start(
                bare, self.work_ref, state_root=self.state, retry_key="attempt"
            )
        manifest = json.loads((self.project / ".counterfoil/project.json").read_text())
        manifest["bindings"]["work"] = {"kind": "sqlite", "path": manifest["database"]}
        (self.project / ".counterfoil/project.json").write_text(json.dumps(manifest) + "\n")
        with self.assertRaisesRegex(ValueError, "private-owner-not-portable"):
            self.preview()

    def test_runtime_contract_is_refused_even_for_tracked_file_work(self) -> None:
        manifest = json.loads((self.project / ".counterfoil/project.json").read_text())
        manifest["runtime_contract"] = {
            "schema": "counterfoil-runtime-v2",
            "record_schema": 2,
            "replica_id": "00000000-0000-4000-8000-000000000000",
            "runtime_id": "runtime:00000000-0000-4000-8000-000000000000",
            "database": ".counterfoil/state/runtime-v2.db",
            "legacy_database": ".counterfoil/state/work.db",
        }
        (self.project / ".counterfoil/project.json").write_text(json.dumps(manifest) + "\n")
        with self.assertRaisesRegex(ValueError, "runtime-v2-worktree-unsupported"):
            self.preview()

    def test_stale_digest_rejects_changed_main_without_provision(self) -> None:
        plan = self.preview()
        (self.project / "other.txt").write_text("new\n")
        git("add", "other.txt", cwd=self.project)
        git("commit", "-m", "advance", cwd=self.project)
        with self.assertRaisesRegex(ValueError, "stale|digest"):
            self.apply(plan)
        self.assertFalse(self.state.exists())
        self.assertFalse(Path(plan.worktree_path).exists())

    def test_named_non_main_integration_ref_is_authoritative(self) -> None:
        git("branch", "-m", "develop", cwd=self.project)
        self.set_policy(integration_ref="refs/heads/develop")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "use develop", cwd=self.project)

        plan = self.preview()
        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(plan.repository.integration_ref, "refs/heads/develop")
        self.assertEqual(
            self.apply(plan).base_oid, git("rev-parse", "develop", cwd=self.project)
        )

    def test_branch_collision_is_a_preview_blocker(self) -> None:
        plan = self.preview()
        git("branch", plan.branch_ref.removeprefix("refs/heads/"), cwd=self.project)
        self.assertIn("branch-collision", self.preview().findings)

    def test_symlinked_checkout_and_nested_repository_are_refused(self) -> None:
        link = self.root / "alias"
        link.symlink_to(self.project, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink|Symlink|exact"):
            preview_work_session_start(
                link, self.work_ref, state_root=self.state, retry_key="alias"
            )
        nested = self.project / "nested"
        nested.mkdir()
        git("init", "-b", "main", cwd=nested)
        git("config", "user.name", "Test Operator", cwd=nested)
        git("config", "user.email", "test@example.invalid", cwd=nested)
        (nested / "work").mkdir()
        (nested / "work/item.json").write_text('{"title":"Nested"}\n')
        owners = self.root / "nested-owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "work"}},
                }
            )
        )
        initialize(nested, owners=owners)
        nested_manifest = json.loads((nested / ".counterfoil/project.json").read_text())
        nested_manifest["work_session"] = (
            self.manifest["work_session"]
            if "work_session" in self.manifest
            else json.loads((self.project / ".counterfoil/project.json").read_text())[
                "work_session"
            ]
        )
        (nested / ".counterfoil/project.json").write_text(json.dumps(nested_manifest) + "\n")
        git("add", ".", cwd=nested)
        git("commit", "-m", "nested", cwd=nested)
        with self.assertRaisesRegex(ValueError, "Nested|nested"):
            preview_work_session_start(
                nested, self.work_ref, state_root=self.state, retry_key="nested"
            )

    def test_remote_required_uses_read_only_preview_and_does_not_push_at_start(self) -> None:
        remote = self.root / "remote.git"
        git("init", "--bare", "-b", "main", str(remote), cwd=self.root)
        git("remote", "add", "origin", str(remote), cwd=self.project)
        self.set_policy(publication="remote-required", remote="origin")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "require remote", cwd=self.project)
        git("push", "-u", "origin", "main", cwd=self.project)
        remote_oid = git(
            "--git-dir", str(remote), "rev-parse", "refs/heads/main", cwd=self.root
        )
        fetch_head = self.project / ".git/FETCH_HEAD"
        if fetch_head.exists():
            fetch_head.unlink()

        plan = self.preview()
        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(plan.repository.remote_oid, remote_oid)
        self.assertFalse(fetch_head.exists())
        receipt = self.apply(plan)
        self.assertEqual(receipt.publication, "remote-required")
        self.assertEqual(
            git("--git-dir", str(remote), "rev-parse", "refs/heads/main", cwd=self.root),
            remote_oid,
        )

    def test_remote_unavailable_and_diverged_remote_are_blockers(self) -> None:
        remote = self.root / "remote.git"
        git("init", "--bare", "-b", "main", str(remote), cwd=self.root)
        git("remote", "add", "origin", str(remote), cwd=self.project)
        self.set_policy(publication="remote-required", remote="origin")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "require remote", cwd=self.project)
        git("push", "-u", "origin", "main", cwd=self.project)
        git("remote", "set-url", "origin", str(self.root / "missing.git"), cwd=self.project)
        self.assertIn("remote-unavailable", self.preview().findings)
        git("remote", "set-url", "origin", str(remote), cwd=self.project)
        other = self.root / "other"
        git("clone", str(remote), str(other), cwd=self.root)
        git("config", "user.name", "Other", cwd=other)
        git("config", "user.email", "other@example.invalid", cwd=other)
        git("switch", "main", cwd=other)
        (other / "remote.txt").write_text("remote advanced\n")
        git("add", "remote.txt", cwd=other)
        git("commit", "-m", "remote advance", cwd=other)
        git("push", "origin", "main", cwd=other)
        self.assertIn("local-remote-ref-divergence", self.preview().findings)

    def test_force_changed_remote_after_preview_keeps_local_tracking_ref(self) -> None:
        remote = self.root / "remote.git"
        git("init", "--bare", "-b", "main", str(remote), cwd=self.root)
        git("remote", "add", "origin", str(remote), cwd=self.project)
        self.set_policy(publication="remote-required", remote="origin")
        git("add", ".counterfoil/project.json", cwd=self.project)
        git("commit", "-m", "require remote", cwd=self.project)
        git("push", "-u", "origin", "main", cwd=self.project)
        plan = self.preview()
        tracked_before = git("rev-parse", "refs/remotes/origin/main", cwd=self.project)
        other = self.root / "force-writer"
        git("clone", str(remote), str(other), cwd=self.root)
        git("config", "user.name", "Other", cwd=other)
        git("config", "user.email", "other@example.invalid", cwd=other)
        tree = git("rev-parse", "refs/remotes/origin/main^{tree}", cwd=other)
        unrelated = git("commit-tree", tree, "-m", "unrelated remote", cwd=other)

        def force_after_intent(reached: str) -> None:
            if reached == "after-provision-intent":
                git("push", "--force", "origin", f"{unrelated}:refs/heads/main", cwd=other)

        with patch(
            "counterfoil_session.lifecycle._start_checkpoint", side_effect=force_after_intent
        ):
            with self.assertRaisesRegex(ValueError, "fetch|[Rr]emote|Git"):
                self.apply(plan)
        self.assertEqual(
            git("rev-parse", "refs/remotes/origin/main", cwd=self.project), tracked_before
        )
        self.assertFalse(Path(plan.worktree_path).exists())

    def test_concurrent_identical_apply_has_one_exact_result(self) -> None:
        plan = self.preview()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.apply, plan) for _ in range(2)]
            receipts = [future.result(timeout=15) for future in futures]
        self.assertEqual(receipts[0].as_dict(), receipts[1].as_dict())
        self.assertEqual(len(WorkSessionStore(self.state).list()), 1)
        self.assertEqual(len(Store(self.state).sessions()), 1)

    def test_distinct_retry_keys_create_distinct_isolated_sessions(self) -> None:
        first_plan = self.preview(retry_key="first")
        first = self.apply(first_plan, retry_key="first")
        second_plan = self.preview(retry_key="second")
        second = self.apply(second_plan, retry_key="second")
        self.assertNotEqual(first.work_session_id, second.work_session_id)
        self.assertNotEqual(first.branch_ref, second.branch_ref)
        self.assertNotEqual(first.worktree_path, second.worktree_path)
        self.assertNotEqual(first.replica_id, second.replica_id)
        self.assertEqual(len(WorkSessionStore(self.state).list()), 2)

    def test_long_valid_retry_key_still_provisions_every_journal_event(self) -> None:
        key = "k" * 128
        plan = self.preview(retry_key=key)
        receipt = self.apply(plan, retry_key=key)
        self.assertEqual(receipt.work_session_id, plan.work_session_id)

    def test_checkout_replacement_after_preview_is_refused_before_intent(self) -> None:
        plan = self.preview()
        displaced = self.root / "displaced"
        self.project.rename(displaced)
        shutil.copytree(displaced, self.project)
        with self.assertRaisesRegex(ValueError, "stale|identity|changed"):
            self.apply(plan)
        self.assertFalse(self.state.exists())

    def test_work_owner_changed_after_worktree_creation_preserves_bytes_and_blocks_active(
        self,
    ) -> None:
        plan = self.preview()

        def alter(reached: str) -> None:
            if reached == "after-worktree-creation":
                (Path(plan.worktree_path) / "work/item.json").write_text(
                    '{"title":"changed"}\n'
                )

        with patch("counterfoil_session.lifecycle._start_checkpoint", side_effect=alter):
            with self.assertRaisesRegex(ValueError, "Work owner bytes differ"):
                self.apply(plan)
        changed = (Path(plan.worktree_path) / "work/item.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "Work owner bytes differ"):
            self.apply(plan)
        self.assertEqual((Path(plan.worktree_path) / "work/item.json").read_bytes(), changed)
        self.assertEqual(
            WorkSessionStore(self.state).read(plan.work_session_id).state.value, "provisioning"
        )

    def test_target_changes_after_saved_session_never_publish_active(self) -> None:
        for mutation in ("work-bytes", "untracked", "head-advance"):
            with self.subTest(mutation=mutation):
                plan = self.preview(retry_key=mutation)

                def change_target(
                    reached: str,
                    *,
                    selected_path: str = plan.worktree_path,
                    selected_mutation: str = mutation,
                ) -> None:
                    if reached != "after-saved-session-creation":
                        return
                    target = Path(selected_path)
                    if selected_mutation == "work-bytes":
                        (target / "work/item.json").write_text('{"title":"Late edit"}\n')
                    else:
                        (target / "late.txt").write_text("late change\n")
                        if selected_mutation == "head-advance":
                            git("add", "late.txt", cwd=target)
                            git("commit", "-m", "late work commit", cwd=target)

                with patch(
                    "counterfoil_session.lifecycle._start_checkpoint", side_effect=change_target
                ):
                    with self.assertRaisesRegex(ValueError, "checkout|Work|dirty|HEAD|changed"):
                        self.apply(plan, retry_key=mutation)
                view = WorkSessionStore(self.state).read(plan.work_session_id)
                self.assertEqual(view.state.value, "provisioning")
                self.assertFalse(any(event.kind == "active" for event in view.events))

    def test_git_capture_stops_at_output_bound_and_reaps_process(self) -> None:
        fake = self.root / "fake-git"
        pid_file = self.root / "fake-git.pid"
        fake.write_text(
            "#!/bin/sh\n"
            "exec python3 -c 'import os,sys,time; "
            'open(os.environ["COUNTERFOIL_TEST_PID_FILE"],"w").write(str(os.getpid())); '
            'sys.stdout.buffer.write(b"x"*2000000); sys.stdout.flush(); time.sleep(20)\'\n'
        )
        fake.chmod(0o700)
        started = time.monotonic()
        with (
            patch("counterfoil_session.git_workspace._GIT", str(fake)),
            patch.dict(os.environ, {"COUNTERFOIL_TEST_PID_FILE": str(pid_file)}),
            self.assertRaisesRegex(ValueError, "output exceeds bound"),
        ):
            git_command(self.project, "status", timeout=5)
        self.assertLess(time.monotonic() - started, 4)
        process_id = int(pid_file.read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(process_id, 0)

    def test_start_only_requires_portable_work_identity_not_resolved_evidence_closure(
        self,
    ) -> None:
        (self.project / "work/item.json").write_text(
            '{"title":"Bounded work","evidence":[{"path":"missing-evidence.md"}]}\n'
        )
        git("add", "work/item.json", cwd=self.project)
        git("commit", "-m", "record work", cwd=self.project)
        plan = self.preview()
        self.assertTrue(plan.ready, plan.findings)
        receipt = self.apply(plan)
        self.assertEqual(
            Store(self.state).read(receipt.saved_session_id)["work_ref"], self.work_ref
        )

    def test_corrupt_saved_session_after_intent_is_preserved_for_recovery(self) -> None:
        plan = self.preview()
        with patch("counterfoil_session.lifecycle._start_checkpoint") as checkpoint:
            checkpoint.side_effect = lambda reached: (
                (_ for _ in ()).throw(RuntimeError("saved"))
                if reached == "after-saved-session-creation"
                else None
            )
            with self.assertRaisesRegex(RuntimeError, "saved"):
                self.apply(plan)
        sessions = list((self.state / "sessions").glob("*/session.json"))
        self.assertEqual(len(sessions), 1)
        sessions[0].write_bytes(b"{incomplete")
        with self.assertRaisesRegex(ValueError, "recovery|saved session|Saved session"):
            self.apply(plan)
        self.assertEqual(sessions[0].read_bytes(), b"{incomplete")
        self.assertEqual(len(list((self.state / "sessions").glob("*/session.json"))), 1)

    def test_main_advance_during_provision_keeps_intent_and_does_not_activate(self) -> None:
        plan = self.preview()

        def advance(reached: str) -> None:
            if reached == "after-worktree-creation":
                (self.project / "new.txt").write_text("advanced\n")
                git("add", "new.txt", cwd=self.project)
                git("commit", "-m", "advance main", cwd=self.project)

        with patch("counterfoil_session.lifecycle._start_checkpoint", side_effect=advance):
            with self.assertRaisesRegex(ValueError, "stale|changed|main"):
                self.apply(plan)
        self.assertEqual(
            WorkSessionStore(self.state).read(plan.work_session_id).state.value,
            "provisioning",
        )
        self.assertTrue(Path(plan.worktree_path).is_dir())
        self.assertEqual(len(Store(self.state).sessions()), 0)

    def test_failures_after_each_intent_are_recoverable_without_deleting_bytes(self) -> None:
        for phase in (
            "after-provision-intent",
            "after-branch-creation",
            "after-worktree-creation",
            "after-replica-creation",
            "after-saved-session-creation",
        ):
            with self.subTest(phase=phase):
                key = phase.replace("after-", "")
                plan = self.preview(retry_key=key)
                with patch("counterfoil_session.lifecycle._start_checkpoint") as checkpoint:
                    checkpoint.side_effect = lambda reached, selected=phase: (
                        (_ for _ in ()).throw(RuntimeError(selected))
                        if reached == selected
                        else None
                    )
                    with self.assertRaisesRegex(RuntimeError, phase):
                        self.apply(plan, retry_key=key)
                before = (
                    (Path(plan.worktree_path) / "work/item.json").read_bytes()
                    if Path(plan.worktree_path).exists()
                    else None
                )
                receipt = self.apply(plan, retry_key=key)
                self.assertEqual(receipt.work_session_id, plan.work_session_id)
                if before is not None:
                    self.assertEqual(
                        (Path(plan.worktree_path) / "work/item.json").read_bytes(), before
                    )


if __name__ == "__main__":
    unittest.main()
