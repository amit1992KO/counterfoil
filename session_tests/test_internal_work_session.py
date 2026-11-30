"""Real Git boundaries for managed starts of direct internal projects."""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import io
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import main
from counterfoil_session.git_workspace import git_lifecycle_lock
from counterfoil_session.lifecycle import apply_work_session_start, preview_work_session_start
from counterfoil_session.project import initialize
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.replica import initialize_project_replica
from counterfoil_session.store import Store
from counterfoil_session.work_session_finish import (
    apply_work_session_finish,
    preview_work_session_finish,
)
from counterfoil_session.work_session_store import WorkSessionStore


def git(project: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=project, check=True, capture_output=True, text=True, timeout=10
    ).stdout.strip()


class InternalStartTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        self.state_root = self.root / "sessions"
        git(self.repository, "init", "-b", "main")
        git(self.repository, "config", "user.name", "Test")
        git(self.repository, "config", "user.email", "test@example.invalid")
        (self.repository / "work").mkdir()
        (self.repository / "work/main.json").write_text('{"title":"Main"}\n')
        owners = self.root / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "work"}},
                }
            )
        )
        initialize(self.repository, owners=owners)
        root_path = self.repository / ".counterfoil/project.json"
        root = json.loads(root_path.read_text())
        root["work_session"] = {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {"id": "check", "argv": ["git", "status"], "timeout_seconds": 10}
            ],
        }
        root_path.write_text(json.dumps(root) + "\n")
        self.main_id = root["project_id"]
        for slug in ("alpha", "beta"):
            self.make_internal(slug)
        git(self.repository, "add", ".")
        git(self.repository, "commit", "-m", "base")
        self.internal_id = "project-alpha"
        self.work_ref = "file:content/alpha/work.json"

    def make_internal(self, slug: str) -> None:
        content = self.repository / "content" / slug
        content.mkdir(parents=True)
        (content / "work.json").write_text(json.dumps({"title": slug}) + "\n")
        directory = self.repository / ".counterfoil/projects" / slug
        directory.mkdir(parents=True)
        (directory / "METHOD.md").write_text(f"{slug} method\n")
        (directory / "method.json").write_bytes(
            (self.repository / ".counterfoil/method.json").read_bytes()
        )
        (directory / "project.json").write_text(
            json.dumps(
                {
                    "schema": "counterfoil-internal-project-v1",
                    "project_id": f"project-{slug}",
                    "slug": slug,
                    "display_name": slug.title(),
                    "content_scope": [f"content/{slug}"],
                    "method_file": f".counterfoil/projects/{slug}/method.json",
                    "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                    "bindings": {"work": {"kind": "files", "path": f"content/{slug}"}},
                    "context_packages": {},
                    "loadouts": {},
                    "default_loadout_id": None,
                }
            )
            + "\n"
        )

    def preview(
        self,
        *,
        project_id: str | None = None,
        work_ref: str | None = None,
        retry_key: str = "internal-attempt",
        **options: object,
    ):
        return preview_work_session_start(
            self.repository,
            work_ref or self.work_ref,
            state_root=self.state_root,
            project_id=project_id or self.internal_id,
            retry_key=retry_key,
            **options,
        )

    def apply(self, plan, *, project_id: str | None = None, **options: object):
        return apply_work_session_start(
            self.repository,
            plan.work_ref,
            state_root=self.state_root,
            project_id=project_id or self.internal_id,
            expected_digest=plan.digest,
            retry_key=plan.retry_key,
            **options,
        )

    def branches(self) -> set[str]:
        return set(git(self.repository, "branch", "--format=%(refname:short)").splitlines())

    def test_finish_internal_alpha_preserves_main_and_beta_private_state(self) -> None:
        from dataclasses import replace

        alpha = initialize_project_replica(
            resolve_project(self.repository, "project-alpha"),
            "00000000-0000-4000-8000-000000000021",
        )
        beta = initialize_project_replica(
            resolve_project(self.repository, "project-beta"),
            "00000000-0000-4000-8000-000000000022",
        )
        (alpha.private_state_root / "work.db").write_bytes(b"ALPHA_SOURCE_PRIVATE")
        (beta.private_state_root / "work.db").write_bytes(b"BETA_SOURCE_PRIVATE")
        main_private = self.repository / ".counterfoil/state/main-private.marker"
        main_private.write_bytes(b"MAIN_PRIVATE")
        started = self.apply(self.preview())
        checkout = Path(started.worktree_path)
        (checkout / "content/alpha/work.json").write_text('{"title":"alpha finished"}\n')
        git(checkout, "add", "content/alpha/work.json")
        git(checkout, "commit", "-m", "alpha work")
        source_ref = resolve_project(self.repository, self.internal_id)
        with self.assertRaises(ValueError):
            preview_work_session_finish(
                resolve_project(self.repository, "project-beta"),
                started.work_session_id,
                state_root=self.state_root,
            )
        with self.assertRaises(ValueError):
            preview_work_session_finish(
                replace(source_ref, replica_id="wrong-replica"),
                started.work_session_id,
                state_root=self.state_root,
            )
        from counterfoil_session.project_scope import _replica_id as real_replica_id

        def selected_replica_only(repository: Path, private_root: Path, project_id: str):
            if project_id != self.internal_id:
                raise AssertionError("Finish read another project's private replica")
            return real_replica_id(repository, private_root, project_id)

        with patch(
            "counterfoil_session.project_scope._replica_id", side_effect=selected_replica_only
        ):
            plan = preview_work_session_finish(
                source_ref, started.work_session_id, state_root=self.state_root
            )
            self.assertTrue(plan.ready, plan.findings)
            finished = apply_work_session_finish(
                source_ref,
                started.work_session_id,
                state_root=self.state_root,
                expected_digest=plan.digest,
                expected_revision=plan.revision,
                retry_key="finish-alpha",
            )
        self.assertEqual(git(self.repository, "rev-parse", "main"), finished.candidate_oid)
        self.assertEqual(main_private.read_bytes(), b"MAIN_PRIVATE")
        self.assertEqual(
            (beta.private_state_root / "work.db").read_bytes(), b"BETA_SOURCE_PRIVATE"
        )
        self.assertEqual(
            (alpha.private_state_root / "work.db").read_bytes(), b"ALPHA_SOURCE_PRIVATE"
        )
        self.assertFalse((checkout / ".counterfoil/state/projects/project-beta").exists())

    def test_internal_start_inherits_root_policy_and_only_selected_replica(self) -> None:
        source_ref = initialize_project_replica(
            resolve_project(self.repository, self.internal_id),
            "00000000-0000-4000-8000-000000000021",
        )
        (source_ref.private_state_root / "work.db").write_bytes(b"SOURCE_PRIVATE_SENTINEL")
        plan = self.preview()
        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(plan.repository.integration_ref, "refs/heads/main")
        self.assertEqual(plan.project_id, self.internal_id)
        self.assertEqual(plan.project_kind, "internal")
        self.assertEqual(
            plan.root_policy_digest,
            hashlib.sha256(
                json.dumps(
                    json.loads((self.repository / ".counterfoil/project.json").read_text())[
                        "work_session"
                    ],
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
        )
        self.assertEqual(
            plan.declaration_sha256,
            hashlib.sha256(
                (self.repository / ".counterfoil/projects/alpha/project.json").read_bytes()
            ).hexdigest(),
        )
        self.assertFalse(self.state_root.exists())
        receipt = self.apply(plan)
        checkout = Path(receipt.worktree_path)
        self.assertEqual(receipt.project_id, self.internal_id)
        self.assertEqual(receipt.project_kind, "internal")
        self.assertEqual(receipt.root_policy_digest, plan.root_policy_digest)
        self.assertEqual(receipt.root_manifest_sha256, plan.root_manifest_sha256)
        self.assertEqual(receipt.declaration_sha256, plan.declaration_sha256)
        self.assertEqual(receipt.work_sha256, plan.work_sha256)
        self.assertEqual(receipt.replica_id, plan.replica_id)
        self.assertEqual(
            (checkout / "content/alpha/work.json").read_bytes(),
            (self.repository / "content/alpha/work.json").read_bytes(),
        )
        self.assertTrue(
            (checkout / ".counterfoil/state/projects/project-alpha/replica.json").is_file()
        )
        self.assertFalse((checkout / ".counterfoil/state/replica.json").exists())
        self.assertFalse((checkout / ".counterfoil/state/projects/project-beta").exists())
        self.assertFalse(
            (checkout / ".counterfoil/state/projects/project-alpha/work.db").exists()
        )
        self.assertEqual(
            (source_ref.private_state_root / "work.db").read_bytes(), b"SOURCE_PRIVATE_SENTINEL"
        )
        saved = Store(self.state_root).read(receipt.saved_session_id)
        self.assertEqual(saved["project_id"], self.internal_id)
        self.assertEqual(saved["replica_id"], receipt.replica_id)
        self.assertEqual(
            saved["private_state_root"],
            str(checkout / ".counterfoil/state/projects/project-alpha"),
        )
        self.assertEqual(
            Store(self.state_root).for_launch(receipt.saved_session_id)["project_id"],
            self.internal_id,
        )
        self.assertEqual(
            WorkSessionStore(self.state_root).read(plan.work_session_id).state.value, "active"
        )
        self.assertEqual(self.apply(plan).as_dict(), receipt.as_dict())

    def test_cli_selects_internal_project_for_preview_and_apply(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(
                [
                    "--state-dir",
                    str(self.state_root),
                    "session",
                    "start",
                    str(self.repository),
                    "--project-id",
                    self.internal_id,
                    "--work",
                    self.work_ref,
                    "--json",
                ]
            )
        self.assertEqual(code, 0, errors.getvalue())
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["schema"], "counterfoil-work-session-start-plan-v2")
        self.assertEqual(plan["project_id"], self.internal_id)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(
                [
                    "--state-dir",
                    str(self.state_root),
                    "session",
                    "start",
                    str(self.repository),
                    "--project-id",
                    self.internal_id,
                    "--work",
                    self.work_ref,
                    "--apply",
                    "--json",
                    "--expected-digest",
                    plan["digest"],
                    "--retry-key",
                    plan["retry_key"],
                ]
            )
        self.assertEqual(code, 0, errors.getvalue())
        self.assertEqual(json.loads(output.getvalue())["project_id"], self.internal_id)

    def test_omitted_project_id_retains_main_v1_wire_shapes(self) -> None:
        plan = preview_work_session_start(
            self.repository,
            "file:work/main.json",
            state_root=self.state_root,
            retry_key="main-v1",
        )
        self.assertEqual(plan.as_dict()["schema"], "counterfoil-work-session-start-plan-v1")
        self.assertNotIn("project_kind", plan.as_dict())
        receipt = apply_work_session_start(
            self.repository,
            "file:work/main.json",
            state_root=self.state_root,
            expected_digest=plan.digest,
            retry_key=plan.retry_key,
        )
        self.assertEqual(
            receipt.as_dict()["schema"], "counterfoil-work-session-start-receipt-v1"
        )
        self.assertNotIn("root_manifest_sha256", receipt.as_dict())
        identity = WorkSessionStore(self.state_root).read(plan.work_session_id).identity
        self.assertNotIn("schema", identity.as_dict())

    def test_main_start_ignores_malformed_committed_sibling_declaration(self) -> None:
        sibling = self.repository / ".counterfoil/projects/beta/project.json"
        sibling.write_text("not valid JSON\n")
        git(self.repository, "add", str(sibling.relative_to(self.repository)))
        git(self.repository, "commit", "-m", "malformed sibling declaration")
        plan = preview_work_session_start(
            self.repository,
            "file:work/main.json",
            state_root=self.state_root,
            retry_key="main-with-bad-sibling",
        )
        self.assertTrue(plan.ready, plan.findings)
        self.assertEqual(plan.as_dict()["schema"], "counterfoil-work-session-start-plan-v1")
        receipt = apply_work_session_start(
            self.repository,
            "file:work/main.json",
            state_root=self.state_root,
            expected_digest=plan.digest,
            retry_key=plan.retry_key,
        )
        self.assertEqual(receipt.project_id, self.main_id)

    def test_uncommitted_invalid_internal_json_reports_not_integrated(self) -> None:
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        git(
            self.repository,
            "update-index",
            "--assume-unchanged",
            str(declaration.relative_to(self.repository)),
        )
        declaration.write_text("not valid JSON\n")
        self.assertEqual(git(self.repository, "status", "--porcelain"), "")
        with self.assertRaisesRegex(ValueError, "project-not-integrated"):
            self.preview()
        self.assertEqual(self.branches(), {"main"})
        self.assertFalse(self.state_root.exists())

    def test_missing_internal_work_binding_is_portability_error_in_cli(self) -> None:
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        value = json.loads(declaration.read_text())
        value["bindings"].pop("work")
        declaration.write_text(json.dumps(value) + "\n")
        git(self.repository, "add", str(declaration.relative_to(self.repository)))
        git(self.repository, "commit", "-m", "internal project has no Work binding")
        with self.assertRaisesRegex(ValueError, "private-owner-not-portable"):
            self.preview()
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(
                [
                    "--state-dir",
                    str(self.state_root),
                    "session",
                    "start",
                    str(self.repository),
                    "--project-id",
                    self.internal_id,
                    "--work",
                    self.work_ref,
                    "--json",
                ]
            )
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("private-owner-not-portable", errors.getvalue())

    def test_recovery_refuses_ignored_main_and_sibling_private_state(self) -> None:
        for case, relative in (
            ("main", ".counterfoil/state/replica.json"),
            ("sibling", ".counterfoil/state/projects/project-beta/work.db"),
        ):
            with self.subTest(case=case):
                plan = self.preview(retry_key="injected-" + case)

                def crash(phase: str) -> None:
                    if phase == "after-worktree-creation":
                        raise RuntimeError("injected crash")

                with patch(
                    "counterfoil_session.lifecycle._start_checkpoint", side_effect=crash
                ):
                    with self.assertRaisesRegex(RuntimeError, "injected crash"):
                        self.apply(plan)
                target = Path(plan.worktree_path)
                injected = target / relative
                injected.parent.mkdir(parents=True, exist_ok=True)
                injected.write_bytes(b"IGNORED_PRIVATE_SENTINEL")
                self.assertEqual(git(target, "status", "--porcelain"), "")
                with self.assertRaisesRegex(ValueError, "private.*state|namespace"):
                    self.apply(plan)
                self.assertEqual(injected.read_bytes(), b"IGNORED_PRIVATE_SENTINEL")
                self.assertNotEqual(
                    WorkSessionStore(self.state_root).read(plan.work_session_id).state.value,
                    "active",
                )

    def test_recovery_resumes_empty_selected_private_directories(self) -> None:
        plan = self.preview(retry_key="empty-selected-state")

        def crash(phase: str) -> None:
            if phase == "after-worktree-creation":
                raise RuntimeError("injected crash")

        with patch("counterfoil_session.lifecycle._start_checkpoint", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "injected crash"):
                self.apply(plan)
        (Path(plan.worktree_path) / ".counterfoil/state/projects/project-alpha").mkdir(
            parents=True
        )
        receipt = self.apply(plan)
        self.assertEqual(receipt.project_id, self.internal_id)

    def test_uncommitted_internal_declaration_has_no_side_effect(self) -> None:
        self.make_internal("gamma")
        with self.assertRaisesRegex(ValueError, "project-not-integrated"):
            self.preview(project_id="project-gamma", work_ref="file:content/gamma/work.json")
        self.assertEqual(self.branches(), {"main"})
        self.assertFalse(self.state_root.exists())

    def test_policy_overrides_and_internal_policy_declaration_are_refused(self) -> None:
        for options in (
            {"integration_ref": "refs/heads/other"},
            {"publication": "remote-required"},
            {"remote": "origin"},
        ):
            with (
                self.subTest(options=options),
                self.assertRaisesRegex(ValueError, "policy|remote"),
            ):
                self.preview(**options)
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        value = json.loads(declaration.read_text())
        value["work_session"] = {"integration_ref": "refs/heads/other"}
        declaration.write_text(json.dumps(value) + "\n")
        with self.assertRaises(ValueError):
            self.preview()

    def test_assume_unchanged_declaration_and_work_are_refused(self) -> None:
        for relative in (".counterfoil/projects/alpha/project.json", "content/alpha/work.json"):
            with self.subTest(relative=relative):
                path = self.repository / relative
                original = path.read_bytes()
                git(self.repository, "update-index", "--assume-unchanged", relative)
                path.write_bytes(original + b" ")
                self.assertEqual(git(self.repository, "status", "--porcelain"), "")
                with self.assertRaisesRegex(ValueError, "integrated|committed|Work"):
                    self.preview()
                path.write_bytes(original)
                git(self.repository, "update-index", "--no-assume-unchanged", relative)

    def test_work_must_be_inside_scope_and_file_owned(self) -> None:
        with self.assertRaisesRegex(ValueError, "scope|owner"):
            self.preview(work_ref="file:work/main.json")
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        value = json.loads(declaration.read_text())
        value["bindings"]["work"] = {
            "kind": "sqlite",
            "path": ".counterfoil/state/projects/project-alpha/work.db",
        }
        declaration.write_text(json.dumps(value) + "\n")
        git(self.repository, "add", str(declaration.relative_to(self.repository)))
        git(self.repository, "commit", "-m", "private Work owner")
        with self.assertRaisesRegex(ValueError, "private-owner-not-portable"):
            self.preview()

    def test_internal_file_owner_outside_content_scope_is_refused(self) -> None:
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        value = json.loads(declaration.read_text())
        value["bindings"]["work"] = {"kind": "files", "path": "work"}
        declaration.write_text(json.dumps(value) + "\n")
        git(self.repository, "add", str(declaration.relative_to(self.repository)))
        git(self.repository, "commit", "-m", "outside scope Work owner")
        with self.assertRaisesRegex(ValueError, "content scope"):
            self.preview(work_ref="file:work/main.json")

    def test_checkout_work_mismatch_blocks_activation(self) -> None:
        plan = self.preview()

        def change_checkout(phase: str) -> None:
            if phase == "after-worktree-creation":
                (Path(plan.worktree_path) / "content/alpha/work.json").write_text(
                    '{"title":"Changed"}\n'
                )

        with patch(
            "counterfoil_session.lifecycle._start_checkpoint", side_effect=change_checkout
        ):
            with self.assertRaisesRegex(ValueError, "Work owner bytes"):
                self.apply(plan)
        self.assertNotEqual(
            WorkSessionStore(self.state_root).read(plan.work_session_id).state.value, "active"
        )

    def test_checkout_declaration_mismatch_blocks_replica_creation(self) -> None:
        plan = self.preview()

        def change_checkout(phase: str) -> None:
            if phase == "after-worktree-creation":
                declaration = (
                    Path(plan.worktree_path) / ".counterfoil/projects/alpha/project.json"
                )
                value = json.loads(declaration.read_text())
                value["display_name"] = "Changed Alpha"
                declaration.write_text(json.dumps(value) + "\n")

        with patch(
            "counterfoil_session.lifecycle._start_checkpoint", side_effect=change_checkout
        ):
            with self.assertRaisesRegex(ValueError, "project-not-integrated|bytes differ"):
                self.apply(plan)
        self.assertFalse(
            (
                Path(plan.worktree_path)
                / ".counterfoil/state/projects/project-alpha/replica.json"
            ).exists()
        )

    def test_internal_start_recovers_exact_intent_and_replica_after_crash(self) -> None:
        for phase in ("after-provision-intent", "after-replica-creation"):
            with self.subTest(phase=phase):
                plan = preview_work_session_start(
                    self.repository,
                    self.work_ref,
                    state_root=self.state_root,
                    project_id=self.internal_id,
                    retry_key=phase,
                )

                def crash(reached: str, target_phase: str = phase) -> None:
                    if reached == target_phase:
                        raise RuntimeError("injected crash")

                with patch(
                    "counterfoil_session.lifecycle._start_checkpoint", side_effect=crash
                ):
                    with self.assertRaisesRegex(RuntimeError, "injected crash"):
                        self.apply(plan)
                receipt = self.apply(plan)
                self.assertEqual(receipt.replica_id, plan.replica_id)
                self.assertEqual(self.apply(plan).as_dict(), receipt.as_dict())

    def test_runtime_v2_root_is_refused(self) -> None:
        manifest = self.repository / ".counterfoil/project.json"
        value = json.loads(manifest.read_text())
        value["runtime_contract"] = {
            "schema": "counterfoil-runtime-v2",
            "record_schema": 2,
            "replica_id": "00000000-0000-4000-8000-000000000000",
            "runtime_id": "runtime:00000000-0000-4000-8000-000000000000",
            "database": ".counterfoil/state/runtime-v2.db",
            "legacy_database": ".counterfoil/state/work.db",
        }
        manifest.write_text(json.dumps(value) + "\n")
        with self.assertRaisesRegex(ValueError, "runtime-v2-worktree-unsupported"):
            self.preview()

    def test_root_declaration_and_path_changes_after_intent_are_refused(self) -> None:
        for relative in (
            ".counterfoil/project.json",
            ".counterfoil/projects/alpha/project.json",
        ):
            with self.subTest(relative=relative):
                plan = self.preview(retry_key="edit-" + Path(relative).parent.name)
                path = self.repository / relative
                original = path.read_bytes()

                def change_source(
                    phase: str,
                    source: bytes = original,
                    source_relative: str = relative,
                    source_path: Path = path,
                ) -> None:
                    if phase == "after-provision-intent":
                        changed = json.loads(source)
                        if source_relative == ".counterfoil/project.json":
                            changed["work_session"]["required_checks"][0]["id"] = "changed"
                        else:
                            changed["display_name"] = "Changed Alpha"
                        source_path.write_text(json.dumps(changed) + "\n")

                with patch(
                    "counterfoil_session.lifecycle._start_checkpoint", side_effect=change_source
                ):
                    with self.assertRaises(ValueError):
                        self.apply(plan)
                self.assertEqual(self.branches(), {"main"})
                path.write_bytes(original)
        plan = self.preview(retry_key="replace-declaration")
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        moved = declaration.with_name("moved.json")

        def replace_path(phase: str) -> None:
            if phase == "after-provision-intent":
                declaration.rename(moved)
                declaration.write_bytes(moved.read_bytes())

        with patch("counterfoil_session.lifecycle._start_checkpoint", side_effect=replace_path):
            with self.assertRaises(ValueError):
                self.apply(plan)
        self.assertEqual(self.branches(), {"main"})

    def test_two_internal_previews_race_without_cross_project_activation(self) -> None:
        a = self.preview()
        b = self.preview(project_id="project-beta", work_ref="file:content/beta/work.json")
        barrier = threading.Barrier(2)

        def start(plan) -> object:
            barrier.wait()
            try:
                return self.apply(plan, project_id=plan.project_id)
            except ValueError as exc:
                return exc

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(start, (a, b)))
        receipts = [result for result in results if not isinstance(result, ValueError)]
        self.assertGreaterEqual(len(receipts), 1)
        self.assertEqual(len({receipt.project_id for receipt in receipts}), len(receipts))
        for receipt in receipts:
            checkout = Path(receipt.worktree_path)
            self.assertTrue(
                (
                    checkout / f".counterfoil/state/projects/{receipt.project_id}/replica.json"
                ).exists()
            )

    def test_main_and_internal_share_git_common_directory_lock(self) -> None:
        main = preview_work_session_start(
            self.repository,
            "file:work/main.json",
            state_root=self.state_root,
            retry_key="main-attempt",
        )
        alpha = self.preview()
        beta = self.preview(project_id="project-beta", work_ref="file:content/beta/work.json")
        self.assertEqual(
            {
                main.repository.common_dir,
                alpha.repository.common_dir,
                beta.repository.common_dir,
            },
            {str(self.repository / ".git")},
        )
        entered = threading.Event()
        released = threading.Event()

        def contender() -> None:
            with git_lifecycle_lock(beta.repository):
                entered.set()

        with git_lifecycle_lock(main.repository):
            thread = threading.Thread(target=contender)
            thread.start()
            self.assertFalse(entered.wait(0.1))
        self.assertTrue(entered.wait(2))
        released.set()
        thread.join(2)
        self.assertTrue(released.is_set())
