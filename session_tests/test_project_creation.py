"""Digest-pinned creation of direct internal Counterfoil projects."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.launch import launch, prompt_for
from counterfoil_session.project import END, START, initialize, validate_bridges
from counterfoil_session.project_creation import (
    InternalProjectRequest,
    apply_internal_project,
    preview_internal_project,
)
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.providers import build_native_command
from counterfoil_session.replica import initialize_project_replica
from counterfoil_session.store import Store


class ProjectCreationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name).resolve() / "repository"
        self.repository.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repository)], check=True)
        initialize(self.repository)
        (self.repository / "content/alpha").mkdir(parents=True)
        (self.repository / "content/beta").mkdir(parents=True)
        self.request = InternalProjectRequest(
            project_id="project-alpha",
            slug="alpha",
            display_name="Alpha",
            content_scope=("content/alpha",),
            retry_key="create-alpha",
        )

    def test_preview_is_read_only_and_apply_requires_exact_digest(self) -> None:
        before = {
            path: path.read_bytes() for path in self.repository.rglob("*") if path.is_file()
        }
        plan = preview_internal_project(self.repository, self.request)
        self.assertEqual(
            before,
            {path: path.read_bytes() for path in self.repository.rglob("*") if path.is_file()},
        )
        self.assertFalse(plan.declaration_path.exists())
        with self.assertRaisesRegex(ValueError, "plan-digest-mismatch"):
            apply_internal_project(self.repository, self.request, "0" * 64, "create-alpha")
        self.assertFalse(plan.declaration_path.exists())

    def test_changed_card_after_preview_refuses_before_publication(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        card = self.repository / "CLAUDE.md"
        card.write_bytes(card.read_bytes() + b"External edit\n")
        with self.assertRaisesRegex(ValueError, "plan-digest-mismatch"):
            apply_internal_project(
                self.repository, self.request, plan.digest, self.request.retry_key
            )
        self.assertFalse(plan.declaration_path.exists())

    def test_apply_publishes_complete_project_and_preserves_existing_bytes(self) -> None:
        before_manifest = (self.repository / ".counterfoil/project.json").read_bytes()
        before_method = (self.repository / ".counterfoil/method.json").read_bytes()
        before_guide = (self.repository / ".counterfoil/METHOD.md").read_bytes()
        outside = {}
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
            path = self.repository / name
            original = path.read_bytes()
            path.write_bytes(
                b"PREFIX "
                + name.encode()
                + b"\r\n"
                + original.replace(b"\n", b"\r\n")
                + b"SUFFIX\r\n"
            )
            outside[name] = (b"PREFIX " + name.encode() + b"\r\n", b"SUFFIX\r\n")
        refs_before = subprocess.run(
            ["git", "show-ref"], cwd=self.repository, capture_output=True, check=False
        ).stdout
        plan = preview_internal_project(self.repository, self.request)

        receipt = apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )

        self.assertEqual(receipt.integration_status, "pending-integration")
        self.assertEqual(receipt.declaration_path, plan.declaration_path)
        self.assertEqual(resolve_project(self.repository, "project-alpha").slug, "alpha")
        self.assertTrue((plan.declaration_path.parent / "method.json").is_file())
        self.assertTrue((plan.declaration_path.parent / "METHOD.md").is_file())
        self.assertEqual(
            (self.repository / ".counterfoil/project.json").read_bytes(), before_manifest
        )
        self.assertEqual(
            (self.repository / ".counterfoil/method.json").read_bytes(), before_method
        )
        self.assertEqual(
            (self.repository / ".counterfoil/METHOD.md").read_bytes(), before_guide
        )
        self.assertEqual(
            subprocess.run(
                ["git", "show-ref"], cwd=self.repository, capture_output=True, check=False
            ).stdout,
            refs_before,
        )
        for name, (prefix, suffix) in outside.items():
            data = (self.repository / name).read_bytes()
            self.assertTrue(data.startswith(prefix))
            self.assertTrue(data.endswith(suffix))
            self.assertEqual(data.count(START.encode()), 1)
            self.assertEqual(data.count(END.encode()), 1)
            self.assertIn(b"launch snapshot", data)
        validate_bridges(self.repository)

    def test_exact_retry_returns_original_receipt_and_changed_reuse_fails(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        first = apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )
        second = apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )
        self.assertEqual(second, first)
        changed = InternalProjectRequest(
            project_id=self.request.project_id,
            slug=self.request.slug,
            display_name="Changed",
            content_scope=self.request.content_scope,
            retry_key=self.request.retry_key,
        )
        with self.assertRaisesRegex(ValueError, "retry-key-conflict"):
            apply_internal_project(self.repository, changed, plan.digest, changed.retry_key)

    def test_rejects_overlapping_escaping_and_symlink_scopes(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )
        for scope in ("content", "content/alpha", "../outside", ".counterfoil/state"):
            request = InternalProjectRequest(
                "project-beta", "beta", "Beta", (scope,), f"retry-{scope}"
            )
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                preview_internal_project(self.repository, request)
        outside = self.repository.parent / "outside"
        outside.mkdir()
        (self.repository / "content/link").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            preview_internal_project(
                self.repository,
                InternalProjectRequest(
                    "project-beta", "beta", "Beta", ("content/link",), "link"
                ),
            )

    def test_scope_symlink_substitution_after_preview_blocks_apply(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        (self.repository / "content/alpha").rmdir()
        outside = self.repository.parent / "outside"
        outside.mkdir()
        (self.repository / "content/alpha").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            apply_internal_project(
                self.repository, self.request, plan.digest, self.request.retry_key
            )
        self.assertFalse(plan.declaration_path.exists())

    def test_projects_directory_symlink_swap_before_rename_cannot_publish_outside(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        outside = self.repository.parent / "outside"
        outside.mkdir()

        def swap(phase: str) -> None:
            if phase == "before-rename":
                root = self.repository / ".counterfoil/projects"
                root.rmdir()
                root.symlink_to(outside, target_is_directory=True)

        with patch(
            "counterfoil_session.project_creation._creation_checkpoint", side_effect=swap
        ):
            with self.assertRaises((ValueError, OSError)):
                apply_internal_project(
                    self.repository, self.request, plan.digest, self.request.retry_key
                )
        self.assertFalse((outside / "alpha").exists())

    def test_two_process_races_have_one_winner_for_id_or_slug(self) -> None:
        script = (
            "import sys; from pathlib import Path; "
            "from counterfoil_session.project_creation import InternalProjectRequest, "
            "preview_internal_project, apply_internal_project; "
            "r=InternalProjectRequest(sys.argv[2],sys.argv[3],sys.argv[3].title(),"
            "('content/'+sys.argv[3],),sys.argv[4]); "
            "p=preview_internal_project(Path(sys.argv[1]),r); "
            "apply_internal_project(Path(sys.argv[1]),r,p.digest,r.retry_key)"
        )
        for requests in (
            (("same-id", "alpha", "race-a"), ("same-id", "beta", "race-b")),
            (("id-a", "alpha", "race-a"), ("id-b", "alpha", "race-b")),
        ):
            with self.subTest(requests=requests):
                with tempfile.TemporaryDirectory() as temporary:
                    repository = Path(temporary).resolve() / "repository"
                    repository.mkdir()
                    subprocess.run(["git", "init", "-q", str(repository)], check=True)
                    initialize(repository)
                    (repository / "content/alpha").mkdir(parents=True)
                    (repository / "content/beta").mkdir(parents=True)
                    argv = [
                        [sys.executable, "-c", script, str(repository), *request]
                        for request in requests
                    ]
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        results = list(
                            pool.map(
                                lambda command: subprocess.run(
                                    command, capture_output=True, text=True, check=False
                                ),
                                argv,
                            )
                        )
                    self.assertEqual(sum(result.returncode == 0 for result in results), 1)
                    self.assertEqual(
                        len(
                            tuple((repository / ".counterfoil/projects").glob("*/project.json"))
                        ),
                        1,
                    )

    def test_crash_before_and_after_rename_recovers_only_exact_retry(self) -> None:
        script = (
            "import os,sys; from pathlib import Path; "
            "import counterfoil_session.project_creation as c; "
            "r=c.InternalProjectRequest('project-alpha','alpha','Alpha',"
            "('content/alpha',),'create-alpha'); "
            "c._creation_checkpoint=lambda phase: "
            "os._exit(41) if phase==sys.argv[3] else None; "
            "c.apply_internal_project(Path(sys.argv[1]),r,sys.argv[2],r.retry_key)"
        )
        for phase in ("before-rename", "after-rename"):
            with self.subTest(phase=phase):
                # Each phase gets a fresh repository to exercise its own crash window.
                with tempfile.TemporaryDirectory() as temporary:
                    repository = Path(temporary).resolve() / "repository"
                    repository.mkdir()
                    subprocess.run(["git", "init", "-q", str(repository)], check=True)
                    initialize(repository)
                    (repository / "content/alpha").mkdir(parents=True)
                    local_plan = preview_internal_project(repository, self.request)
                    crashed = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            script,
                            str(repository),
                            local_plan.digest,
                            phase,
                        ],
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(crashed.returncode, 41)
                    receipt = apply_internal_project(
                        repository, self.request, local_plan.digest, self.request.retry_key
                    )
                    self.assertEqual(receipt.integration_status, "pending-integration")
                    self.assertEqual(resolve_project(repository, "project-alpha").slug, "alpha")
                    validate_bridges(repository)

    def test_crash_during_three_file_stage_recovers_exact_retry(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        script = (
            "import os,sys; from pathlib import Path; "
            "import counterfoil_session.project_creation as c; "
            "r=c.InternalProjectRequest('project-alpha','alpha','Alpha',"
            "('content/alpha',),'create-alpha'); "
            "c._creation_checkpoint=lambda phase: "
            "os._exit(41) if phase=='stage-file-1' else None; "
            "c.apply_internal_project(Path(sys.argv[1]),r,sys.argv[2],r.retry_key)"
        )
        crashed = subprocess.run(
            [sys.executable, "-c", script, str(self.repository), plan.digest],
            capture_output=True,
            check=False,
        )
        self.assertEqual(crashed.returncode, 41)
        receipt = apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )
        self.assertEqual(receipt.integration_status, "pending-integration")
        self.assertEqual(
            {item.name for item in plan.declaration_path.parent.iterdir()},
            {"project.json", "method.json", "METHOD.md"},
        )

    def test_partial_staged_file_recovers_only_when_bytes_match_plan_prefix(self) -> None:
        plan = preview_internal_project(self.repository, self.request)

        def stop(phase: str) -> None:
            if phase == "before-rename":
                raise RuntimeError("interrupted stage")

        with patch(
            "counterfoil_session.project_creation._creation_checkpoint", side_effect=stop
        ):
            with self.assertRaisesRegex(RuntimeError, "interrupted stage"):
                apply_internal_project(
                    self.repository, self.request, plan.digest, self.request.retry_key
                )
        stage_name = (
            "project-create-stage-"
            + hashlib.sha256(self.request.retry_key.encode()).hexdigest()
        )
        staged_project = self.repository / ".counterfoil/state" / stage_name / "project.json"
        expected = staged_project.read_bytes()
        staged_project.write_bytes(expected[: len(expected) // 2])
        receipt = apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )
        self.assertEqual(receipt.integration_status, "pending-integration")
        self.assertEqual(plan.declaration_path.read_bytes(), expected)

    def test_stage_directory_swap_during_writes_cannot_write_to_outside(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        stage_name = (
            "project-create-stage-"
            + hashlib.sha256(self.request.retry_key.encode()).hexdigest()
        )
        stage = self.repository / ".counterfoil/state" / stage_name
        parked = self.repository / ".counterfoil/state/parked-stage"
        outside = self.repository.parent / "outside"
        outside.mkdir()
        swapped = False

        def swap(phase: str) -> None:
            nonlocal swapped
            if phase == "stage-file-1":
                stage.rename(parked)
                stage.symlink_to(outside, target_is_directory=True)
                swapped = True

        with patch(
            "counterfoil_session.project_creation._creation_checkpoint", side_effect=swap
        ):
            with self.assertRaises((ValueError, OSError)):
                apply_internal_project(
                    self.repository, self.request, plan.digest, self.request.retry_key
                )
        self.assertTrue(swapped)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(plan.declaration_path.exists())

    def test_stage_symlink_swap_before_rename_cannot_publish_link(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        stage_name = (
            "project-create-stage-"
            + hashlib.sha256(self.request.retry_key.encode()).hexdigest()
        )
        stage = self.repository / ".counterfoil/state" / stage_name
        parked = self.repository / ".counterfoil/state/parked-stage"
        outside = self.repository.parent / "outside"
        outside.mkdir()

        def swap(phase: str) -> None:
            if phase == "before-rename":
                stage.rename(parked)
                stage.symlink_to(outside, target_is_directory=True)

        with patch(
            "counterfoil_session.project_creation._creation_checkpoint", side_effect=swap
        ):
            with self.assertRaises((ValueError, OSError)):
                apply_internal_project(
                    self.repository, self.request, plan.digest, self.request.retry_key
                )
        self.assertFalse(plan.declaration_path.parent.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])

    def test_stage_swap_at_rename_cleans_substituted_target_and_retries(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        stage_name = (
            "project-create-stage-"
            + hashlib.sha256(self.request.retry_key.encode()).hexdigest()
        )
        stage = self.repository / ".counterfoil/state" / stage_name
        parked = self.repository / ".counterfoil/state/parked-stage"
        outside = self.repository.parent / "outside"
        outside.mkdir()
        real_rename = os.rename
        substituted = False

        def swap_at_rename(source: str, destination: str, **kwargs: object) -> None:
            nonlocal substituted
            if source == stage_name and destination == self.request.slug:
                real_rename(stage, parked)
                stage.symlink_to(outside, target_is_directory=True)
                substituted = True
            real_rename(source, destination, **kwargs)

        with patch(
            "counterfoil_session.project_creation.os.rename", side_effect=swap_at_rename
        ):
            with self.assertRaises((ValueError, OSError)):
                apply_internal_project(
                    self.repository, self.request, plan.digest, self.request.retry_key
                )
        self.assertTrue(substituted)
        self.assertFalse(plan.declaration_path.parent.exists())
        self.assertFalse(plan.declaration_path.parent.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])
        receipt = apply_internal_project(
            self.repository, self.request, plan.digest, self.request.retry_key
        )
        self.assertEqual(receipt.integration_status, "pending-integration")
        self.assertEqual(
            resolve_project(self.repository, self.request.project_id).slug, "alpha"
        )

    def test_existing_target_recovery_rechecks_projects_directory_identity(self) -> None:
        plan = preview_internal_project(self.repository, self.request)
        script = (
            "import os,sys; from pathlib import Path; "
            "import counterfoil_session.project_creation as c; "
            "r=c.InternalProjectRequest('project-alpha','alpha','Alpha',"
            "('content/alpha',),'create-alpha'); "
            "c._creation_checkpoint=lambda phase: "
            "os._exit(41) if phase=='after-rename' else None; "
            "c.apply_internal_project(Path(sys.argv[1]),r,sys.argv[2],r.retry_key)"
        )
        crashed = subprocess.run(
            [sys.executable, "-c", script, str(self.repository), plan.digest],
            capture_output=True,
            check=False,
        )
        self.assertEqual(crashed.returncode, 41)
        projects = self.repository / ".counterfoil/projects"
        parked = self.repository / ".counterfoil/state/parked-projects"
        outside = self.repository.parent / "outside"
        outside.mkdir()
        swapped = False

        def swap(phase: str) -> None:
            nonlocal swapped
            if phase == "existing-target":
                projects.rename(parked)
                projects.symlink_to(outside, target_is_directory=True)
                swapped = True

        with patch(
            "counterfoil_session.project_creation._creation_checkpoint", side_effect=swap
        ):
            with self.assertRaises((ValueError, OSError)):
                apply_internal_project(
                    self.repository, self.request, plan.digest, self.request.retry_key
                )
        self.assertTrue(swapped)
        self.assertEqual(list(outside.iterdir()), [])

    def test_preview_refuses_project_129_before_making_repository_unreadable(self) -> None:
        template = preview_internal_project(self.repository, self.request)
        root = self.repository / ".counterfoil/projects"
        root.mkdir()
        for index in range(128):
            slug = f"p{index:03d}"
            directory = root / slug
            directory.mkdir()
            manifest = json.loads(template.files[0][1])
            manifest["project_id"] = f"project-{index:03d}"
            manifest["slug"] = slug
            manifest["content_scope"] = []
            manifest["method_file"] = f".counterfoil/projects/{slug}/method.json"
            manifest["guide_file"] = f".counterfoil/projects/{slug}/METHOD.md"
            (directory / "project.json").write_text(json.dumps(manifest))
            (directory / "method.json").write_bytes(template.files[1][1])
            (directory / "METHOD.md").write_bytes(template.files[2][1])
        with self.assertRaisesRegex(ValueError, "Too many internal projects"):
            preview_internal_project(self.repository, self.request)

    def test_preview_counts_undeclared_children_toward_resolver_limit(self) -> None:
        root = self.repository / ".counterfoil/projects"
        root.mkdir()
        for index in range(128):
            (root / f"unadopted-{index:03d}").mkdir()
        with self.assertRaisesRegex(ValueError, "Too many internal projects"):
            preview_internal_project(self.repository, self.request)
        self.assertFalse((root / self.request.slug).exists())

    def test_native_provider_launches_receive_only_selected_method_route(self) -> None:
        (self.repository / "main-context.md").write_text("MAIN_PRIVATE_SENTINEL\n")
        main_manifest = self.repository / ".counterfoil/project.json"
        manifest = json.loads(main_manifest.read_text())
        manifest["context"] = ["main-context.md"]
        main_manifest.write_text(json.dumps(manifest))
        first = preview_internal_project(self.repository, self.request)
        apply_internal_project(
            self.repository, self.request, first.digest, self.request.retry_key
        )
        beta = InternalProjectRequest(
            "project-beta", "beta", "Beta", ("content/beta",), "create-beta"
        )
        second = preview_internal_project(self.repository, beta)
        apply_internal_project(self.repository, beta, second.digest, beta.retry_key)
        (self.repository / ".counterfoil/projects/alpha/METHOD.md").write_text(
            "A_PRIVATE_SENTINEL\n"
        )
        (self.repository / ".counterfoil/projects/beta/METHOD.md").write_text(
            "B_PRIVATE_SENTINEL\n"
        )
        selected = {
            "alpha": initialize_project_replica(
                resolve_project(self.repository, "project-alpha"),
                "00000000-0000-4000-8000-000000000001",
            ),
            "beta": initialize_project_replica(
                resolve_project(self.repository, "project-beta"),
                "00000000-0000-4000-8000-000000000002",
            ),
        }
        store = Store(self.repository.parent / "sessions")
        for kind in ("alpha", "beta", "main"):
            target = self.repository if kind == "main" else selected[kind]
            session = store.create(target, kind.title(), project_bound=True)
            launch = store.for_launch(
                session["id"], **({} if kind == "main" else {"project_ref": selected[kind]})
            )
            prompt = prompt_for(launch)
            owned = {
                "alpha": "A_PRIVATE_SENTINEL",
                "beta": "B_PRIVATE_SENTINEL",
                "main": "MAIN_PRIVATE_SENTINEL",
            }
            for provider in ("claude", "codex", "gemini"):
                with self.subTest(project=kind, provider=provider):
                    command = build_native_command(provider, launch, "marker", [], prompt)
                    rendered = " ".join(command)
                    if kind == "main":
                        self.assertIn(".counterfoil/METHOD.md", rendered)
                        self.assertIn(".counterfoil/project.json", rendered)
                    else:
                        self.assertIn(f".counterfoil/projects/{kind}/METHOD.md", rendered)
                        self.assertIn(f".counterfoil/projects/{kind}/project.json", rendered)
                    self.assertIn(owned[kind], rendered)
                    for other in set(owned) - {kind}:
                        self.assertNotIn(owned[other], rendered)

    def test_real_internal_launch_snapshot_uses_selected_project(self) -> None:
        first = preview_internal_project(self.repository, self.request)
        apply_internal_project(
            self.repository, self.request, first.digest, self.request.retry_key
        )
        beta = InternalProjectRequest(
            "project-beta", "beta", "Beta", ("content/beta",), "create-beta"
        )
        second = preview_internal_project(self.repository, beta)
        apply_internal_project(self.repository, beta, second.digest, beta.retry_key)
        (self.repository / ".counterfoil/projects/alpha/METHOD.md").write_text(
            "A_LAUNCH_SENTINEL\n"
        )
        (self.repository / ".counterfoil/projects/beta/METHOD.md").write_text(
            "B_LAUNCH_SENTINEL\n"
        )
        (self.repository / "main-context.md").write_text("MAIN_LAUNCH_SENTINEL\n")
        main_path = self.repository / ".counterfoil/project.json"
        main = json.loads(main_path.read_text())
        main["context"] = ["main-context.md"]
        main_path.write_text(json.dumps(main))
        selected = initialize_project_replica(
            resolve_project(self.repository, "project-alpha"),
            "00000000-0000-4000-8000-000000000001",
        )
        store = Store(self.repository.parent / "sessions")
        session = store.create(selected, project_bound=True)
        with patch(
            "counterfoil_session.launch.provider_command",
            return_value=[sys.executable, "-c", "pass"],
        ):
            self.assertEqual(launch(store, session["id"], "codex"), 0)
        receipt = store.read(session["id"])["launches"][0]
        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text())
        self.assertEqual(snapshot["project_id"], "project-alpha")
        self.assertIn("A_LAUNCH_SENTINEL", snapshot["prompt"])
        self.assertIn(".counterfoil/projects/alpha/project.json", snapshot["prompt"])
        self.assertNotIn("B_LAUNCH_SENTINEL", json.dumps(snapshot))
        self.assertNotIn("MAIN_LAUNCH_SENTINEL", json.dumps(snapshot))

    def test_creation_rejects_main_context_inside_new_internal_scope(self) -> None:
        context = self.repository / "content/alpha/main-context.md"
        context.write_text("A_SENTINEL\n")
        main_path = self.repository / ".counterfoil/project.json"
        main = json.loads(main_path.read_text())
        main["context"] = ["content/alpha/main-context.md"]
        main_path.write_text(json.dumps(main))
        with self.assertRaisesRegex(ValueError, "Main project context.*internal"):
            preview_internal_project(self.repository, self.request)
        self.assertFalse((self.repository / ".counterfoil/projects/alpha").exists())


if __name__ == "__main__":
    unittest.main()
