"""Fast entry keeps local preparation separate from guide/provider execution."""

from __future__ import annotations

import json
import shlex
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.containers import VerticalScroll
from textual.widgets import Input, OptionList

from astra_session.lifecycle import new_project_session
from astra_session.primitives import PrimitiveStore
from astra_session.project import initialize, revise_method
from astra_session.store import Store
from astra_session.tui import AstraTui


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
        guard = patch.object(AstraTui, "_answer", side_effect=AssertionError("_answer"))
        guard.start()
        self.addCleanup(guard.stop)
        for boundary in ("ask_guide", "launch"):
            guard = patch(f"astra_session.tui.{boundary}", side_effect=AssertionError(boundary))
            guard.start()
            self.addCleanup(guard.stop)

    async def test_fast_shortcuts_create_distinct_current_context_without_provider(
        self,
    ) -> None:
        old = new_project_session(self.store, self.project)
        app = AstraTui(self.store, self.project)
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
        app = AstraTui(self.store)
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
        manifest_path = self.project / ".astra/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["context"] = ["[red]context.txt"]
        manifest_path.write_text(json.dumps(manifest))
        source = self.project / "[red]context.txt"
        source.write_text("local context")
        (self.project / "CLAUDE.md").unlink()
        for size in ((60, 20), (80, 24), (120, 32)):
            with self.subTest(size=size):
                app = AstraTui(self.store, self.project)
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
        app = AstraTui(self.store)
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
            self.assertTrue((parent / "new-project/.astra/project.json").is_file())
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
        app = AstraTui(self.store)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("b")
            app.query_one("#bootstrap-parent", Input).value = str(self.root)
            app.query_one("#bootstrap-name", Input).value = "state"
            await pilot.press("enter")
            self.assertEqual(app.view, "bootstrap")
            self.assertTrue((self.root / "state/.astra/project.json").is_file())
            self.assertIsNone(app.session_id)
            self.assertEqual(self.store.sessions(), [])
            notice = str(app.query_one("#bootstrap-notice").render())
            self.assertIn("Project created at", notice)
            self.assertIn("state must be outside the project", notice)

    async def test_bootstrap_database_failure_retains_target_and_usable_recovery_form(
        self,
    ) -> None:
        target = self.root / "retained project"
        app = AstraTui(self.store)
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
            self.assertTrue((target / ".astra/.adoption.json").is_file())
            notice = str(app.query_one("#bootstrap-notice").render())
            self.assertIn(str(target), notice)
            self.assertIn("retained", notice)
            self.assertIn("disk full", notice)
            self.assertIn(f"astra init {shlex.quote(str(target))}", notice)
            initialize(target)
            self.assertFalse((target / ".astra/.adoption.json").exists())
            self.assertTrue((target / ".astra/project.json").is_file())
            name.value = "another-project"
            name.focus()
            await pilot.press("enter")
            self.assertEqual(app.view, "home")
            self.assertEqual(
                self.store.read(app.session_id)["project"], str(self.root / "another-project")
            )


if __name__ == "__main__":
    unittest.main()
