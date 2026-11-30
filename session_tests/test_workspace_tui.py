"""Workspace-first terminal entry and exact saved-session Resume."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from textual.widgets import OptionList, Static

from counterfoil_session.project import initialize
from counterfoil_session.store import Store
from counterfoil_session.tui import CounterfoilTui
from counterfoil_session.workspace_registry import (
    apply_registry_change,
    preview_registry_change,
)
from counterfoil_session.workspace_status import WorkspaceProjectKey


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=repository, check=True, capture_output=True, timeout=10
    )


class WorkspaceTuiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "entry"
        self.repository.mkdir()
        _git(self.repository, "init", "-b", "main")
        _git(self.repository, "config", "user.name", "Test")
        _git(self.repository, "config", "user.email", "test@example.invalid")
        self.project_id = initialize(self.repository)["project_id"]
        _git(self.repository, "add", ".")
        _git(self.repository, "commit", "-m", "base")
        self.store = Store(self.root / "state")

    async def test_workspace_is_first_and_resume_keeps_exact_saved_id(self) -> None:
        saved = self.store.project_session(self.repository, "Continue exact work")
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            self.assertEqual(app.view, "workspace")
            self.assertTrue(app.query_one("#workspace-list", OptionList).display)
            await pilot.press("r")
            self.assertEqual(app.view, "launcher")
            listing = app.query_one("#session-list", OptionList)
            self.assertEqual(listing.get_option_at_index(0).id, saved["id"])

    def test_workspace_selection_reducer_uses_exact_keys_and_invalidates_draft(self) -> None:
        self.assertIsNotNone(find_spec("counterfoil_session.workspace_tui_state"))
        from counterfoil_session.workspace_tui_state import (
            WorkspaceSelection,
            select_project,
            select_provider,
            select_work,
            set_custom,
        )

        alpha = WorkspaceProjectKey("repo", "alpha", "replica-a", "checkout")
        beta = WorkspaceProjectKey("repo", "beta", "replica-b", "checkout")
        state = select_project(WorkspaceSelection(), alpha, (alpha, beta))
        state = select_work(state, "file:work/alpha.json")
        state = select_provider(state, "codex")
        state = set_custom(state, ("core",), ("review",))
        self.assertEqual(state.project, alpha)
        self.assertEqual(state.work_ref, "file:work/alpha.json")
        self.assertEqual(state.provider, "codex")
        with self.assertRaises(FrozenInstanceError):
            state.work_ref = "file:work/other.json"
        next_state = select_project(state, beta, (alpha, beta))
        self.assertEqual(next_state.project, beta)
        self.assertIsNone(next_state.work_ref)
        self.assertIsNone(next_state.provider)
        self.assertEqual(next_state.custom_package_ids, ())
        self.assertEqual(next_state.custom_skill_ids, ())
        with self.assertRaises(ValueError):
            set_custom(state, (), ())
        with self.assertRaises(ValueError):
            set_custom(state, ("core",), (), "default")
        with self.assertRaises(ValueError):
            select_project(
                state,
                WorkspaceProjectKey("other", "beta", "replica-b", "checkout"),
                (alpha, beta),
            )

    async def test_workspace_selected_project_and_actions_fit_without_opening_state(
        self,
    ) -> None:
        for size in ((60, 20), (80, 24), (120, 32)):
            with self.subTest(size=size):
                app = CounterfoilTui(self.store, self.repository)
                async with app.run_test(size=size) as pilot:
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertEqual(
                        app.workspace_selection.project, app.workspace_view.projects[0].key
                    )
                    self.assertTrue(app.query_one("#workspace-list", OptionList).is_on_screen)
                    detail = str(app.query_one("#workspace-detail", Static).render())
                    self.assertIn(self.project_id, detail)
                    self.assertIn("unknown", detail)
                    self.assertTrue(app.query_one("#workspace-hint", Static).is_on_screen)
                    self.assertLessEqual(
                        app.query_one("#workspace-hint", Static).region.bottom, size[1]
                    )
                self.assertFalse(self.store.root.exists())

    async def test_registered_project_selection_survives_read_only_refresh_and_bad_row(
        self,
    ) -> None:
        other = self.root / "other"
        other.mkdir()
        _git(other, "init", "-b", "main")
        _git(other, "config", "user.name", "Test")
        _git(other, "config", "user.email", "test@example.invalid")
        other_id = initialize(other)["project_id"]
        _git(other, "add", ".")
        _git(other, "commit", "-m", "base")
        plan = preview_registry_change(self.store.root, "register", other)
        apply_registry_change(plan, expected_digest=plan.digest, retry_key="other-repo")
        registry = self.store.root / "workspace-registry.json"
        import json

        value = json.loads(registry.read_text())
        value["repositories"].append({"invalid": True})
        registry.write_text(json.dumps(value))
        before = registry.read_bytes()

        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            listing = app.query_one("#workspace-list", OptionList)
            self.assertEqual(listing.option_count, 2)
            listing.highlighted = 1
            await pilot.pause()
            self.assertEqual(app.workspace_selection.project.project_id, other_id)
            await pilot.press("f")
            self.assertEqual(app.workspace_selection.project.project_id, other_id)
            self.assertIn(
                "registry-row-invalid",
                str(app.query_one("#workspace-notice", Static).render()),
            )
        self.assertEqual(registry.read_bytes(), before)

    def prepare_managed(self) -> Path:
        import json

        work = self.repository / "work/item.json"
        work.parent.mkdir(exist_ok=True)
        work.write_text(
            json.dumps({"title": "Exact Work", "outcome": "A result", "acceptance": ["done"]})
        )
        context = self.repository / "context/guide.md"
        context.parent.mkdir(exist_ok=True)
        context.write_text("Committed launch context\n")
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["bindings"]["work"] = {"kind": "files", "path": "work"}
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
                "purpose": "Launch",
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
                "purpose": "Launch",
                "revision": 1,
                "package_ids": ["core"],
                "requested_skill_ids": [],
            }
        }
        manifest["default_loadout_id"] = "default"
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".")
        _git(self.repository, "commit", "-m", "managed")
        return work

    async def test_new_session_picks_work_and_provider_then_refuses_stale_plan(self) -> None:
        work = self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            side_effect=AssertionError("provider must not start"),
        ):
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.press("n")
                self.assertEqual(app.view, "workspace-pick-work")
                self.assertEqual(
                    app.query_one("#workspace-picker-list", OptionList).option_count, 1
                )
                await pilot.press("enter")
                self.assertEqual(app.view, "workspace-pick-provider")
                listing = app.query_one("#workspace-picker-list", OptionList)
                listing.highlighted = 1
                await pilot.press("enter")
                self.assertEqual(app.view, "workspace")
                self.assertIsNotNone(app.workspace_plan)
                self.assertIn(
                    app.workspace_plan.digest,
                    str(app.query_one("#workspace-detail", Static).render()),
                )
                work.write_text('{"title":"Changed after preview"}')
                await pilot.press("n")
                self.assertIn(
                    "stale",
                    str(app.query_one("#workspace-notice", Static).render()).lower(),
                )
        self.assertEqual(self.store.sessions(), [])

    async def test_explicit_refresh_discards_plan_after_source_change(self) -> None:
        work = self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("n", "enter")
            listing = app.query_one("#workspace-picker-list", OptionList)
            listing.highlighted = 1
            await pilot.press("enter")
            digest = app.workspace_plan.digest
            work.write_text('{"title":"Changed after preview"}')
            await pilot.press("f")
            self.assertIsNone(app.workspace_plan)
            self.assertNotIn(digest, str(app.query_one("#workspace-detail", Static).render()))

    async def test_new_session_displays_default_loadout_and_starts_exact_plan(self) -> None:
        self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            async with app.run_test(size=(120, 32)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.press("n", "enter")
                listing = app.query_one("#workspace-picker-list", OptionList)
                listing.highlighted = 1
                await pilot.press("enter")
                detail = str(app.query_one("#workspace-detail", Static).render())
                self.assertIn("Loadout default", detail)
                self.assertIn("context fully supplied", detail)
                displayed = app.workspace_plan
                self.assertTrue(displayed.ready)
                await pilot.press("n")
                self.assertEqual(len(self.store.sessions()), 1)
                self.assertIsNotNone(
                    app.session_id,
                    str(app.query_one("#workspace-notice", Static).render()),
                )
                saved = self.store.read(app.session_id)
                self.assertEqual(saved["work_session_id"], displayed.work_session_id)
                self.assertIn(
                    displayed.work_session_id,
                    str(app.query_one("#workspace-notice", Static).render()),
                )

    async def test_new_session_with_virtual_default_starts_exact_checkout_context(
        self,
    ) -> None:
        import json

        self.prepare_managed()
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        for field in ("context_packages", "loadouts", "default_loadout_id"):
            manifest.pop(field)
        manifest["context"] = ["context/guide.md"]
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".counterfoil/project.json")
        _git(self.repository, "commit", "-m", "virtual default")
        app = CounterfoilTui(self.store, self.repository)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.press("n", "enter")
                listing = app.query_one("#workspace-picker-list", OptionList)
                listing.highlighted = 1
                await pilot.press("enter")
                plan = app.workspace_plan
                self.assertTrue(plan.ready)
                self.assertIsNone(plan.resolution.revision)
                await pilot.press("n")
                self.assertIsNotNone(app.session_id)
                saved = self.store.read(app.session_id)
                self.assertEqual(saved["work_session_id"], plan.work_session_id)
                supplied = saved["managed_launch"]["resolution"]["sources"][0]["supplied_text"]
                self.assertIn(f"Project root: {plan.start.worktree_path}\n", supplied)

    async def test_compact_plan_keeps_digest_and_action_visible(self) -> None:
        from xml.etree import ElementTree

        self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("n", "enter")
            listing = app.query_one("#workspace-picker-list", OptionList)
            listing.highlighted = 1
            await pilot.press("enter")
            self.assertTrue(app.workspace_plan.ready)
            screenshot = app.export_screenshot()
            visible = "".join(ElementTree.fromstring(screenshot).itertext()).replace("\n", "")
            self.assertIn(app.workspace_plan.digest, visible)
            self.assertIn("New", visible)

    async def test_many_requested_skills_do_not_hide_compact_digest(self) -> None:
        import json
        from xml.etree import ElementTree

        self.prepare_managed()
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["loadouts"]["default"]["requested_skill_ids"] = [
            f"review-{index}" for index in range(12)
        ]
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".counterfoil/project.json")
        _git(self.repository, "commit", "-m", "many skills")
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("n", "enter")
            listing = app.query_one("#workspace-picker-list", OptionList)
            listing.highlighted = 1
            await pilot.press("enter")
            visible = "".join(ElementTree.fromstring(app.export_screenshot()).itertext())
            visible = visible.replace("\n", "")
            self.assertIn(app.workspace_plan.digest, visible)
            self.assertIn("New", visible)

    async def test_custom_session_pins_ad_hoc_selection_without_saving_loadout(self) -> None:
        self.prepare_managed()
        declaration = self.repository / ".counterfoil/project.json"
        before = declaration.read_bytes()
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("c")
            self.assertEqual(app.view, "workspace-custom")
            from textual.widgets import Input

            app.query_one("#workspace-custom-packages", Input).value = "core"
            app.query_one("#workspace-custom-skills", Input).value = "review"
            await pilot.press("enter")
            self.assertEqual(app.view, "workspace-pick-work")
            await pilot.press("enter")
            listing = app.query_one("#workspace-picker-list", OptionList)
            listing.highlighted = 1
            await pilot.press("enter")
            self.assertEqual(app.view, "workspace")
            self.assertIsNone(app.workspace_plan.resolution.loadout_id)
            self.assertEqual(app.workspace_plan.resolution.package_ids, ("core",))
            self.assertEqual(
                app.workspace_plan.resolution.requested_skills[0].skill_id, "review"
            )
            self.assertIn(
                "activation unknown", str(app.query_one("#workspace-detail", Static).render())
            )
            self.assertIn("Press c", str(app.query_one("#workspace-notice", Static).render()))
        self.assertEqual(declaration.read_bytes(), before)
        self.assertEqual(self.store.sessions(), [])

    async def test_custom_apply_uses_c_and_n_resets_to_default(self) -> None:
        self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        from textual.widgets import Input

        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.press("c")
                app.query_one("#workspace-custom-loadout", Input).value = "default"
                await pilot.press("enter", "enter")
                listing = app.query_one("#workspace-picker-list", OptionList)
                listing.highlighted = 1
                await pilot.press("enter")
                self.assertEqual(app.workspace_plan.resolution.loadout_id, "default")
                await pilot.press("c")
                self.assertEqual(len(self.store.sessions()), 1)
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("c")
            app.query_one("#workspace-custom-loadout", Input).value = "default"
            await pilot.press("enter", "enter")
            listing = app.query_one("#workspace-picker-list", OptionList)
            listing.highlighted = 1
            await pilot.press("enter")
            await pilot.press("n")
            self.assertIsNone(app.workspace_selection.custom_loadout_id)
            self.assertEqual(app.workspace_plan.selection, None)

    async def test_project_create_requires_exact_preview_and_refuses_stale_bytes(self) -> None:
        (self.repository / "content/alpha").mkdir(parents=True)
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        app = CounterfoilTui(self.store, self.repository)
        from textual.widgets import Input

        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("p")
            self.assertEqual(app.view, "workspace-project-create")
            app.query_one("#workspace-project-id", Input).value = "project-alpha"
            app.query_one("#workspace-project-slug", Input).value = "alpha"
            app.query_one("#workspace-project-name", Input).value = "Alpha"
            app.query_one("#workspace-project-scope", Input).value = "content/alpha"
            await pilot.press("enter")
            self.assertIsNotNone(app.workspace_project_plan)
            digest = app.workspace_project_plan.digest
            self.assertIn(
                digest, str(app.query_one("#workspace-project-preview", Static).render())
            )
            self.assertFalse(declaration.exists())
            app.query_one("#workspace-project-confirm", Input).value = "0" * 64
            await pilot.press("enter")
            self.assertFalse(declaration.exists())
            self.assertIn(
                "digest", str(app.query_one("#workspace-project-notice", Static).render())
            )
            (self.repository / "CLAUDE.md").write_bytes(
                (self.repository / "CLAUDE.md").read_bytes() + b"Changed after preview\n"
            )
            app.query_one("#workspace-project-confirm", Input).value = digest
            await pilot.press("enter")
            self.assertFalse(declaration.exists())
            self.assertIn(
                "stale",
                str(app.query_one("#workspace-project-notice", Static).render()).lower(),
            )

    async def test_project_create_apply_reports_pending_integration(self) -> None:
        (self.repository / "content/alpha").mkdir(parents=True)
        app = CounterfoilTui(self.store, self.repository)
        from textual.widgets import Input

        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("p")
            app.query_one("#workspace-project-id", Input).value = "project-alpha"
            app.query_one("#workspace-project-slug", Input).value = "alpha"
            app.query_one("#workspace-project-name", Input).value = "Alpha"
            app.query_one("#workspace-project-scope", Input).value = "content/alpha"
            await pilot.press("enter")
            app.query_one(
                "#workspace-project-confirm", Input
            ).value = app.workspace_project_plan.digest
            await pilot.press("enter")
            self.assertEqual(app.view, "workspace")
            self.assertIn(
                "pending-integration",
                str(app.query_one("#workspace-notice", Static).render()),
            )
            self.assertTrue(
                (self.repository / ".counterfoil/projects/alpha/project.json").exists()
            )

    async def test_runtime_v2_new_is_blocked_without_partial_start(self) -> None:
        import json
        import uuid

        self.prepare_managed()
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        replica_id = str(uuid.uuid4())
        manifest["runtime_contract"] = {
            "schema": "counterfoil-runtime-v2",
            "record_schema": 2,
            "replica_id": replica_id,
            "runtime_id": f"runtime:{replica_id}",
            "database": ".counterfoil/state/runtime-v2.db",
            "legacy_database": manifest["database"],
        }
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".counterfoil/project.json")
        _git(self.repository, "commit", "-m", "runtime")
        app = CounterfoilTui(self.store, self.repository)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            side_effect=AssertionError("provider must not start"),
        ):
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                detail = str(app.query_one("#workspace-detail", Static).render())
                self.assertIn("runtime-v2-worktree-unsupported", detail)
                await pilot.press("n", "enter")
                listing = app.query_one("#workspace-picker-list", OptionList)
                listing.highlighted = 1
                await pilot.press("enter")
                self.assertIn(
                    "runtime-v2-worktree-unsupported",
                    str(app.query_one("#workspace-notice", Static).render()),
                )
        self.assertEqual(self.store.sessions(), [])

    async def test_escape_returns_from_each_workspace_branch(self) -> None:
        self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("n")
            self.assertEqual(app.view, "workspace-pick-work")
            await pilot.press("escape")
            self.assertEqual(app.view, "workspace")
            await pilot.press("c")
            self.assertEqual(app.view, "workspace-custom")
            await pilot.press("escape")
            self.assertEqual(app.view, "workspace")
            await pilot.press("p")
            self.assertEqual(app.view, "workspace-project-create")
            self.assertTrue(app.query_one("#workspace-project-confirm").is_on_screen)
            await pilot.press("escape")
            self.assertEqual(app.view, "workspace")
            await pilot.press("r")
            self.assertEqual(app.view, "launcher")
            await pilot.press("escape")
            self.assertEqual(app.view, "workspace")

    async def test_stale_project_during_work_picker_is_contained(self) -> None:
        self.prepare_managed()
        app = CounterfoilTui(self.store, self.repository)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("n")
            self.assertEqual(app.view, "workspace-pick-work")
            self.repository.rename(self.root / "moved")
            await pilot.press("enter")
            self.assertEqual(app.view, "workspace")
            self.assertIsNone(app.workspace_plan)
            self.assertIn(
                "selection-stale",
                str(app.query_one("#workspace-notice", Static).render()),
            )


if __name__ == "__main__":
    unittest.main()
