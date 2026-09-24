"""Keyboard-first Textual interaction against temporary project state."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from unittest.mock import patch

from textual.pilot import Pilot
from textual.widgets import Input, OptionList

from astra_session.guide import GuideAnswer
from astra_session.project import initialize, primitive_store
from astra_session.store import Store
from astra_session.tui import AstraTui as WorkspaceTui
from astra_session.tui_state import new_single_session, read_multi_session


class AstraTui(WorkspaceTui):
    """Exercise historical flows after explicitly entering the preserved Resume route."""

    @asynccontextmanager
    async def run_test(self, size: tuple[int, int] = (80, 24)) -> AsyncIterator[Pilot]:
        async with super().run_test(size=size) as pilot:
            await pilot.press("r")
            yield pilot


class TuiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.guide = patch(
            "astra_session.tui.ask_guide",
            return_value=GuideAnswer(
                "This exact session is ready to inspect.",
                ("session",),
                ("No delivery verified.",),
                "none",
                "No action required.",
                "mock",
                ("session",),
            ),
        )
        self.guide_mock = self.guide.start()
        self.addCleanup(self.guide.stop)

    @staticmethod
    def project(root: Path, name: str) -> Path:
        project = root / name
        project.mkdir()
        initialize(project)
        return project

    async def test_filter_then_resume_exact_session(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = self.project(root, "atlas")
            store = Store(root / "state")
            first = new_single_session(store, project, "Draft release")
            new_single_session(store, project, "Source review")
            app = AstraTui(store, project)
            async with app.run_test(size=(80, 24)) as pilot:
                self.assertEqual(app.view, "launcher")
                await pilot.press("/")
                field = app.query_one("#launcher-filter", Input)
                field.value = "Draft"
                await pilot.pause()
                self.assertEqual(app.query_one("#session-list", OptionList).option_count, 1)
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(app.session_id, first["id"])
                self.assertEqual(app.view, "home")
                self.guide_mock.assert_called_once()
                self.assertIn("[session]", app.export_screenshot())
                await pilot.press("escape")
                self.assertEqual(app.view, "launcher")

    async def test_new_single_creates_fresh_id_without_path_typing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = self.project(root, "atlas")
            store = Store(root / "state")
            old = new_single_session(store, project, "")
            app = AstraTui(store, project)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("n")
                self.assertEqual(app.view, "home")
                self.assertNotEqual(app.session_id, old["id"])
                self.assertEqual(store.for_launch(app.session_id)["project"], str(project))
                self.guide_mock.assert_not_called()

    async def test_multi_chooser_keeps_distinct_child_contexts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            first = self.project(root, "atlas")
            second = self.project(root, "northstar")
            store = Store(root / "state")
            new_single_session(store, second, "Existing northstar work")
            app = AstraTui(store, first)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("m")
                listing = app.query_one("#create-projects", OptionList)
                self.assertEqual(listing.option_count, 2)
                listing.highlighted = 1
                await pilot.press("space")
                self.assertEqual(set(app.selected_projects), {first, second})
                app.query_one("#create-purpose", Input).focus()
                await pilot.press("enter")
                self.assertEqual(app.view, "home")
                coordination = read_multi_session(store, app.coordination_id)
                self.assertEqual(len(coordination["members"]), 2)
                self.assertEqual(store.for_launch(app.session_id)["project"], str(first))
                other_id = coordination["members"][1]["session_id"]
                app._open_focus("project")
                app._choose_focus(other_id)
                self.assertEqual(store.for_launch(app.session_id)["project"], str(second))
                app.action_launcher()
                self.assertEqual(len(app.visible_choices), 1)
                self.assertTrue(
                    any(item.id == app.coordination_id for item in app.visible_choices)
                )

    async def test_highlight_does_not_assign_and_provider_restores(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = self.project(root, "atlas")
            store = Store(root / "state")
            session = new_single_session(store, project)
            primitive_store(project).put(
                {
                    "id": "example",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": "tui-test-example",
                    "body": {
                        "title": "Example",
                        "lane": "example",
                        "owner": "file",
                        "outcome": "Inspect this work",
                        "acceptance": ["Name the evidence"],
                        "evidence": [],
                        "checks": {},
                    },
                    "links": [],
                }
            )
            listing = {
                "works": [
                    {
                        "work_ref": "record:example",
                        "title": "Example",
                        "owner": "file",
                        "lane": "example",
                    }
                ],
                "coverage": {},
            }
            with patch("astra_session.tui.assessment.work_listing", return_value=listing):
                app = AstraTui(store, project)
                async with app.run_test(size=(80, 24)) as pilot:
                    await pilot.press("enter")
                    await pilot.press("tab")
                    self.assertEqual(app.focus_kind, "work")
                    self.assertIsNone(store.read(session["id"])["work_ref"])
                    await pilot.press("enter")
                    self.assertEqual(store.read(session["id"])["work_ref"], "record:example")
                    await pilot.press("ctrl+p")
                    self.assertEqual(app.focus_kind, "providers")
                    with (
                        patch.object(app, "suspend", return_value=nullcontext()),
                        patch("astra_session.tui.launch", return_value=0) as launch,
                    ):
                        app._choose_focus("codex")
                    self.assertEqual(launch.call_args.args[1:3], (session["id"], "codex"))
                    self.assertEqual(app.view, "home")

    async def test_typing_does_not_trigger_shortcuts_and_compact_home_fits(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = self.project(root, "atlas")
            store = Store(root / "state")
            new_single_session(store, project)
            for size in ((60, 20), (80, 24)):
                app = AstraTui(store, project)
                async with app.run_test(size=size) as pilot:
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertTrue(app.query_one("#ask", Input).is_on_screen)
                    self.assertTrue(app.query_one("#home-assignment").is_on_screen)
                    await pilot.press("n")
                    self.assertEqual(app.view, "home")
                    self.assertEqual(app.query_one("#ask", Input).value, "n")
                    await pilot.press("escape")
                    self.assertEqual(app.view, "launcher")


if __name__ == "__main__":
    unittest.main()
