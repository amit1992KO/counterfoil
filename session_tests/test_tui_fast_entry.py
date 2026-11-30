"""Fast entry keeps local preparation separate from guide/provider execution."""

from __future__ import annotations

import json
import shlex
import sqlite3
import tempfile
import threading
import unittest
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.widgets import Input, OptionList

from counterfoil_session.context_budget import PREFLIGHT_ATTACHMENT_ID
from counterfoil_session.launch import prompt_for
from counterfoil_session.lifecycle import new_project_session
from counterfoil_session.primitives import PrimitiveStore
from counterfoil_session.project import initialize, load_project, revise_method
from counterfoil_session.setup import SETUP_START
from counterfoil_session.store import Store
from counterfoil_session.tui import CounterfoilTui as WorkspaceTui


class CounterfoilTui(WorkspaceTui):
    """Exercise historical setup/fresh-entry flows from the explicit Resume route."""

    @asynccontextmanager
    async def run_test(self, size: tuple[int, int] = (80, 24)) -> AsyncIterator[Pilot]:
        async with super().run_test(size=size) as pilot:
            await pilot.press("r")
            yield pilot


class FastEntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "atlas"
        self.project.mkdir()
        initialize(self.project)
        self.store = Store(self.root / "state")
        # These boundaries can execute external model CLIs. All local services stay real.
        guard = patch.object(CounterfoilTui, "_answer", side_effect=AssertionError("_answer"))
        guard.start()
        self.addCleanup(guard.stop)
        for boundary in ("ask_guide", "launch"):
            guard = patch(
                f"counterfoil_session.tui.{boundary}", side_effect=AssertionError(boundary)
            )
            guard.start()
            self.addCleanup(guard.stop)

    async def test_budget_exposes_exact_prompt_and_unknown_surfaces_at_all_sizes(self) -> None:
        # Catches missing budget presentation or falsely measured provider surfaces.
        for size in ((60, 20), (80, 24), (120, 32)):
            app = CounterfoilTui(self.store, self.project)
            async with app.run_test(size=size) as pilot:
                await pilot.press("n", "ctrl+p")
                self.assertIn("heuristic", str(app.query_one("#focus-scope").render()))
                await pilot.press("escape")
                app.query_one("#ask", Input).value = "/context"
                await pilot.press("enter")
                exact = len(
                    prompt_for(
                        self.store.for_launch(app.session_id), PREFLIGHT_ATTACHMENT_ID
                    ).encode()
                )
                ledger = str(app.query_one("#context-ledger").render())
                self.assertIn(f"{exact} bytes", ledger)
                self.assertIn("heuristic", ledger)
                field = app.query_one("#context-filter", Input)
                field.value = "budget"
                await pilot.pause()
                await pilot.press("enter")
                detail = str(app.query_one("#context-detail").render())
                for expected in (
                    "not-evaluated",
                    "Model window: unknown",
                    "available: unknown",
                    "loaded: unknown",
                    "skill catalogs and bodies",
                    "tool schemas/results",
                    "ceil-utf8-bytes-divided-by-4",
                ):
                    self.assertIn(expected, detail)
                self.assertLessEqual(app.query_one("#context-hint").region.bottom, size[1])
                await pilot.press("escape")
                field.value = "AGENTS.md"
                field.focus()
                await pilot.pause()
                await pilot.press("enter")
                self.assertIn(
                    "provider-discovery", str(app.query_one("#context-detail").render())
                )
                self.assertIn("bytes", str(app.query_one("#context-detail").render()))

    async def test_setup_preview_is_read_only_scrollable_and_apply_requires_digest(
        self,
    ) -> None:
        # Catches screen-opening writes, accidental apply, or lost compact-screen actions.
        for size in ((60, 20), (80, 24), (120, 32)):
            before = {
                p.relative_to(self.project): p.read_bytes()
                for p in self.project.rglob("*")
                if p.is_file()
            }
            app = CounterfoilTui(self.store, self.project)
            with patch(
                "counterfoil_session.setup.run_setup_provider",
                side_effect=AssertionError("provider started"),
            ):
                async with app.run_test(size=size) as pilot:
                    await pilot.press("n")
                    app.query_one("#ask", Input).value = "/setup"
                    await pilot.press("enter")
                    self.assertEqual(app.view, "setup")
                    self.assertIsNone(app.setup_plan)
                    await pilot.press("enter")  # provider off
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertEqual(len(app.setup_plan["targets"]), 4)
                    after = {
                        p.relative_to(self.project): p.read_bytes()
                        for p in self.project.rglob("*")
                        if p.is_file()
                    }
                    self.assertEqual(before, after)
                    await pilot.press("enter")  # summary drilldown
                    detail = str(app.query_one("#setup-detail").render())
                    for expected in (
                        "off",
                        "Omissions",
                        "Owner recommendations",
                        app.setup_plan["plan_digest"],
                    ):
                        self.assertIn(expected, detail)
                    scroll = app.query_one("#setup-scroll", VerticalScroll)
                    scroll.scroll_end(animate=False)
                    await pilot.pause()
                    self.assertGreater(scroll.scroll_y, 0)
                    self.assertLessEqual(app.query_one("#setup-hint").region.bottom, size[1])
                    await pilot.press("a")
                    field = app.query_one("#setup-confirm", Input)
                    field.value = "wrong"
                    await pilot.press("enter")
                    self.assertNotIn(SETUP_START, (self.project / "AGENTS.md").read_text())
                    self.assertIn("digest", str(app.query_one("#setup-notice").render()))
                    field.value = app.setup_plan["plan_digest"][:12]
                    await pilot.press("enter")
                    await app.workers.wait_for_complete()
                    self.assertIn(SETUP_START, (self.project / "AGENTS.md").read_text())
                    self.assertIn("Applied", str(app.query_one("#setup-notice").render()))
            # Restore only this synthetic fixture for the next size.
            for p in self.project.rglob("*"):
                if p.is_file() and p.relative_to(self.project) not in before:
                    p.unlink()
            for relative, content in before.items():
                (self.project / relative).write_bytes(content)

    async def test_setup_headless_work_is_async_and_late_result_stays_with_its_session(
        self,
    ) -> None:
        # Only the external provider is delayed; shared snapshot and validation stay real.
        entered, release = threading.Event(), threading.Event()

        def delayed(project, provider, prompt, **kwargs):
            entered.set()
            release.wait(5)
            raise ValueError("synthetic provider refusal")

        app = CounterfoilTui(self.store, self.project)
        with patch("counterfoil_session.setup.run_setup_provider", side_effect=delayed):
            async with app.run_test(size=(60, 20)) as pilot:
                await pilot.press("n", "ctrl+s")
                self.assertEqual(app.view, "setup")
                await pilot.press("down", "enter")
                await pilot.pause()
                self.assertTrue(entered.is_set())
                await pilot.press("escape")
                self.assertEqual(app.view, "home")
                await pilot.press("ctrl+n")
                release.set()
                await app.workers.wait_for_complete()
                self.assertEqual(app.view, "home")
                self.assertIsNone(app.setup_plan)

    async def test_setup_apply_failure_retains_plan_and_exact_cli_recovery(self) -> None:
        # Catches recovery depending on project loading or losing the reviewed plan.
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s")
            self.assertEqual(app.view, "setup")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            plan = app.setup_plan
            (self.project / "AGENTS.md").write_text("external edit\n")
            await pilot.press("a")
            app.query_one("#setup-confirm", Input).value = plan["plan_digest"][:12]
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            self.assertEqual(app.setup_plan, plan)
            self.assertEqual((self.project / "AGENTS.md").read_text(), "external edit\n")
            self.assertEqual(json.loads(app.setup_plan_path.read_text()), plan)
            detail = str(app.query_one("#setup-detail").render())
            self.assertIn(f"counterfoil setup apply {shlex.quote(str(self.project))}", detail)
            self.assertIn(f"--plan {shlex.quote(str(app.setup_plan_path))}", detail)
            self.assertIn(f"--expected-plan-digest {plan['plan_digest']}", detail)

    async def test_pending_apply_recovery_reopens_without_loading_project(self) -> None:
        # A persisted apply journal must not hide the same-session recovery plan.
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s", "enter")
            await app.workers.wait_for_complete()
            plan = app.setup_plan
            await pilot.press("a")
            app.query_one("#setup-confirm", Input).value = plan["plan_digest"][:12]
            with patch(
                "counterfoil_session.setup._sync_directory", side_effect=OSError("sync failed")
            ):
                await pilot.press("enter")
                await app.workers.wait_for_complete()
            journal = self.project / ".counterfoil/state/.setup-apply.json"
            self.assertTrue(journal.is_file())
            with self.assertRaisesRegex(ValueError, "setup"):
                load_project(self.project)
            saved_path = app.setup_plan_path
            await pilot.press("escape", "escape", "ctrl+s")
            self.assertEqual(app.view, "setup")
            self.assertEqual(app.setup_plan, plan)
            self.assertEqual(app.setup_plan_path, saved_path)
            await pilot.press("enter")
            detail = str(app.query_one("#setup-detail").render())
            self.assertIn(f"--plan {shlex.quote(str(saved_path))}", detail)
            self.assertIn(f"--expected-plan-digest {plan['plan_digest']}", detail)
            await pilot.press("a")
            app.query_one("#setup-confirm", Input).value = plan["plan_digest"][:12]
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            self.assertFalse(journal.exists())
            self.assertIn(SETUP_START, (self.project / "AGENTS.md").read_text())

    async def test_retained_setup_refuses_rebound_saved_session(self) -> None:
        # Reopening a retained plan cannot bypass its saved session project identity.
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s", "enter")
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            # Simulate external corruption: Store.update now forbids identity edits.
            path = self.store.directory(app.session_id) / "session.json"
            value = json.loads(path.read_text())
            value["project_id"] = "rebound"
            path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
            await pilot.press("ctrl+s")
            self.assertEqual(app.view, "home")
            self.assertIn("Setup unavailable", str(app.query_one("#home-notice").render()))

    async def test_generated_plan_refreshes_visible_budget_and_retains_it_on_reopen(
        self,
    ) -> None:
        # Generation uses a newer source snapshot than opening; both UI surfaces must match it.
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s")
            initial = str(app.query_one("#setup-ledger").render())
            session = self.store.for_launch(app.session_id)
            revised = dict(session["method"], WS00="Review the full local context. " * 20)
            revise_method(self.project, 1, revised, "Exercise a newer generation snapshot")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            budget = app.setup_budget["prompt"]
            ledger = str(app.query_one("#setup-ledger").render())
            self.assertNotEqual(ledger, initial)
            self.assertIn(f"{budget['utf8_bytes']} bytes", ledger)
            self.assertIn(f"{budget['token_estimate']['value']} heuristic tokens", ledger)
            self.assertEqual(app.setup_plan["method"]["revision"], 2)
            revise_method(
                self.project, 2, dict(revised, WS00="Another later context"), "After preview"
            )
            await pilot.press("escape", "ctrl+s")
            self.assertEqual(str(app.query_one("#setup-ledger").render()), ledger)
            self.assertEqual(app.setup_plan["method"]["revision"], 2)

    async def test_cancel_setup_confirmation_restores_visible_scroll_focus(self) -> None:
        # Escape must leave keyboard scrolling on visible details in a narrow drilldown.
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s", "enter")
            await app.workers.wait_for_complete()
            await pilot.press("enter", "a", "escape")
            self.assertEqual(app.focused.id, "setup-scroll")
            self.assertTrue(app.focused.is_on_screen)
            await pilot.press("pagedown")
            self.assertGreater(app.query_one("#setup-scroll", VerticalScroll).scroll_y, 0)
            self.assertNotIn(SETUP_START, (self.project / "AGENTS.md").read_text())

    async def test_setup_target_diff_and_pending_apply_block_navigation(self) -> None:
        # Catches applying the wrong session or hiding a transaction in progress.
        entered, release = threading.Event(), threading.Event()
        from counterfoil_session.setup import apply_setup

        def delayed_apply(*args):
            entered.set()
            release.wait(5)
            return apply_setup(*args)

        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("down", "enter")
            detail = str(app.query_one("#setup-detail").render())
            self.assertIn("--- AGENTS.md (before)", detail)
            self.assertIn("+++ AGENTS.md (after)", detail)
            self.assertIn("+<!-- COUNTERFOIL LOCAL SETUP START -->", detail)
            await pilot.press("a")
            app.query_one("#setup-confirm", Input).value = app.setup_plan["plan_digest"][:12]
            with patch("counterfoil_session.tui.apply_setup", side_effect=delayed_apply):
                await pilot.press("enter")
                await pilot.pause()
                self.assertTrue(entered.is_set())
                await pilot.press("escape", "escape", "ctrl+n")
                self.assertEqual(app.view, "setup")
                release.set()
                await app.workers.wait_for_complete()

    async def test_setup_recovery_copy_refuses_symlink_into_project_before_apply(self) -> None:
        # Catches private recovery storage escaping into an unapproved project path.
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n", "ctrl+s", "enter")
            await app.workers.wait_for_complete()
            plan = app.setup_plan
            (self.store.root / "setup-plans").symlink_to(self.project, target_is_directory=True)
            await pilot.press("a")
            app.query_one("#setup-confirm", Input).value = plan["plan_digest"][:12]
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            self.assertFalse((self.project / f"{plan['plan_digest']}.json").exists())
            self.assertNotIn(SETUP_START, (self.project / "AGENTS.md").read_text())
            self.assertIsNone(app.setup_plan_path)
            self.assertEqual(app.setup_plan, plan)

    async def test_bonded_launcher_setup_uses_selected_session_and_preserves_typing(
        self,
    ) -> None:
        session = new_project_session(self.store, self.project)
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("s")
            self.assertEqual(app.view, "setup")
            self.assertEqual(app.session_id, session["id"])
            self.assertIsNone(app.setup_plan)
            await pilot.press("escape", "n", "s")
            self.assertEqual(app.query_one("#ask", Input).value, "s")

    async def test_fast_shortcuts_create_distinct_current_context_without_provider(
        self,
    ) -> None:
        old = new_project_session(self.store, self.project)
        app = CounterfoilTui(self.store, self.project)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("n")
            self.assertEqual(app.view, "home")
            first = app.session_id
            self.assertNotEqual(first, old["id"])
            self.assertIn("context prepared", str(app.query_one("#home-notice").render()))
            self.assertIn("no provider started", str(app.query_one("#home-notice").render()))
            await pilot.press("n")
            self.assertEqual(app.query_one("#ask", Input).value, "n")
            self.assertEqual(app.session_id, first)
            method = dict(
                old["method"], WS00="Current local project evidence must be inspected."
            )
            revise_method(self.project, 1, method, "Exercise fresh entry context")
            await pilot.press("ctrl+n")
            second = app.session_id
            self.assertNotEqual(second, first)
            await pilot.press("/", "n", "e", "w", "enter")
            self.assertEqual(app.view, "home")
            self.assertNotIn(app.session_id, (first, second, old["id"]))
            third = app.session_id
            app.query_one("#ask", Input).value = "/new"
            await pilot.press("enter")
            self.assertNotEqual(app.session_id, third)
            self.assertEqual(len(self.store.sessions()), 5)
            saved = self.store.for_launch(app.session_id)
            self.assertEqual(saved["project"], str(self.project))
            self.assertEqual(saved["method_revision"], 2)
            self.assertEqual(
                saved["method"]["WS00"], "Current local project evidence must be inspected."
            )
            self.assertIsNone(saved["work_ref"])
            self.assertTrue(app.query_one("#home-notice").is_on_screen)
            self.assertTrue(app.query_one("#ask").is_on_screen)
            self.assertLessEqual(app.query_one("#home-notice").region.bottom, 20)
            self.assertLessEqual(app.query_one("#home-hint").region.bottom, 20)

    async def test_unbonded_new_keeps_project_form_and_typing_isolated(self) -> None:
        new_project_session(self.store, self.project)
        app = CounterfoilTui(self.store)
        async with app.run_test() as pilot:
            await pilot.press("n")
            self.assertEqual(app.view, "create")
            await pilot.press("enter")
            await pilot.press("n")
            self.assertEqual(app.query_one("#create-purpose", Input).value, "n")
            self.assertEqual(len(self.store.sessions()), 1)
            await pilot.press("enter")
            self.assertEqual(app.view, "home")
            self.assertEqual(self.store.read(app.session_id)["purpose"], "n")

    async def test_context_search_drilldown_refresh_and_literal_metadata_fit(self) -> None:
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["context"] = ["[red]context.txt"]
        manifest_path.write_text(json.dumps(manifest))
        source = self.project / "[red]context.txt"
        source.write_text("local context")
        (self.project / "CLAUDE.md").unlink()
        for size in ((60, 20), (80, 24), (120, 32)):
            with self.subTest(size=size):
                app = CounterfoilTui(self.store, self.project)
                async with app.run_test(size=size) as pilot:
                    await pilot.press("n", "/", "c", "o", "n", "t", "e", "x", "t", "enter")
                    self.assertEqual(app.view, "context")
                    field = app.query_one("#context-filter", Input)
                    field.value = "[red]"
                    await pilot.pause()
                    listing = app.query_one("#context-list", OptionList)
                    self.assertEqual(listing.option_count, 1)
                    await pilot.press("enter")
                    detail = str(app.query_one("#context-detail").render())
                    for expected in (
                        "[red]context.txt",
                        "declared context",
                        "available",
                        "Digest",
                        "mtime",
                        "Declared: yes",
                    ):
                        self.assertIn(expected, detail)
                    self.assertTrue(app.query_one("#context-hint").is_on_screen)
                    self.assertTrue(app.query_one("#context-scope").is_on_screen)
                    self.assertTrue(app.query_one("#context-receipt").is_on_screen)
                    self.assertLessEqual(app.query_one("#context-hint").region.bottom, size[1])
                    scroll = app.query_one("#context-scroll", VerticalScroll)
                    scroll.scroll_end(animate=False)
                    await pilot.pause()
                    if size[0] < 100:
                        self.assertGreater(scroll.scroll_y, 0)
                    self.assertIn("do not prove a provider received", detail)
                    source.write_text("updated local context")
                    await pilot.press("r")
                    await pilot.pause()
                    self.assertNotEqual(str(app.query_one("#context-detail").render()), detail)
                    await pilot.press("escape")
                    self.assertEqual(app.view, "context")
                    field.value = "CLAUDE.md"
                    field.focus()
                    await pilot.pause()
                    await pilot.press("enter")
                    self.assertIn("unavailable", str(app.query_one("#context-detail").render()))
                    await pilot.press("escape", "escape")
                    self.assertEqual(app.view, "home")
                    source.write_text("local context")

    async def test_bootstrap_editable_parent_preserves_existing_destination(self) -> None:
        parent = self.root / "new-parent"
        app = CounterfoilTui(self.store)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("b")
            self.assertEqual(app.view, "bootstrap")
            self.assertEqual(
                app.query_one("#bootstrap-parent", Input).value, str(Path.home() / "Projects")
            )
            app.query_one("#bootstrap-parent", Input).value = str(parent)
            name = app.query_one("#bootstrap-name", Input)
            name.value = "new-project"
            name.focus()
            await pilot.press("enter")
            self.assertEqual(app.view, "home")
            self.assertTrue((parent / "new-project/.counterfoil/project.json").is_file())
            self.assertEqual(
                self.store.read(app.session_id)["project"], str(parent / "new-project")
            )
            old_id = app.session_id
            await pilot.press("escape", "b")
            app.query_one("#bootstrap-parent", Input).value = str(parent)
            name.value = "new-project"
            name.focus()
            await pilot.press("enter")
            self.assertEqual(app.view, "bootstrap")
            self.assertEqual(app.session_id, old_id)
            self.assertEqual(len(self.store.sessions()), 1)
            self.assertIn("already exists", str(app.query_one("#bootstrap-notice").render()))
            self.assertTrue(app.query_one("#bootstrap-notice").is_on_screen)
            name.value = "../escape"
            await pilot.press("enter")
            self.assertFalse((self.root / "escape").exists())
            self.assertEqual(len(self.store.sessions()), 1)

    async def test_bootstrap_reports_created_project_when_session_storage_refuses(self) -> None:
        app = CounterfoilTui(self.store)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("b")
            app.query_one("#bootstrap-parent", Input).value = str(self.root)
            app.query_one("#bootstrap-name", Input).value = "state"
            await pilot.press("enter")
            self.assertEqual(app.view, "bootstrap")
            self.assertTrue((self.root / "state/.counterfoil/project.json").is_file())
            self.assertIsNone(app.session_id)
            self.assertEqual(self.store.sessions(), [])
            notice = str(app.query_one("#bootstrap-notice").render())
            self.assertIn("Project created at", notice)
            self.assertIn("state must be outside the project", notice)

    async def test_bootstrap_database_failure_retains_target_and_usable_recovery_form(
        self,
    ) -> None:
        target = self.root / "retained project"
        app = CounterfoilTui(self.store)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("b")
            app.query_one("#bootstrap-parent", Input).value = str(self.root)
            name = app.query_one("#bootstrap-name", Input)
            name.value = target.name
            with patch.object(
                PrimitiveStore, "initialize", side_effect=sqlite3.OperationalError("disk full")
            ):
                try:
                    app._bootstrap()
                except sqlite3.Error as exc:
                    self.fail(f"Adoption database failure escaped the bootstrap form: {exc}")
            self.assertEqual(app.view, "bootstrap")
            self.assertIsNone(app.session_id)
            self.assertEqual(self.store.sessions(), [])
            self.assertTrue((target / ".counterfoil/.adoption.json").is_file())
            notice = str(app.query_one("#bootstrap-notice").render())
            self.assertIn(str(target), notice)
            self.assertIn("retained", notice)
            self.assertIn("disk full", notice)
            self.assertIn(f"counterfoil init {shlex.quote(str(target))}", notice)
            initialize(target)
            self.assertFalse((target / ".counterfoil/.adoption.json").exists())
            self.assertTrue((target / ".counterfoil/project.json").is_file())
            name.value = "another-project"
            name.focus()
            await pilot.press("enter")
            self.assertEqual(app.view, "home")
            self.assertEqual(
                self.store.read(app.session_id)["project"], str(self.root / "another-project")
            )


if __name__ == "__main__":
    unittest.main()
