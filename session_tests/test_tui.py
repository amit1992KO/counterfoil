"""Textual launch flow against temporary, project-scoped state."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Input, OptionList, Select

from astra_session.guide import GuideAnswer
from astra_session.project import initialize
from astra_session.store import Store
from astra_session.tui import AstraTui
from astra_session.tui_state import new_single_session, read_multi_session, session_choices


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

    async def test_launcher_opens_an_exact_existing_session(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "project"
            project.mkdir()
            initialize(project)
            store = Store(root / "state")
            session = new_single_session(store, project, "Draft release")
            app = AstraTui(store, project)
            async with app.run_test(size=(100, 30)) as pilot:
                self.assertEqual(len(app.choices), 1)
                app.query_one("#session-list", OptionList).focus()
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(app.session_id, session["id"])
                self.guide_mock.assert_called_once()
                self.assertFalse(app.query_one("#workbench").has_class("hidden"))
                await pilot.press("escape")
                self.assertFalse(app.query_one("#launcher").has_class("hidden"))

    async def test_new_multi_switch_keeps_exact_child_project(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            first, second = root / "first", root / "second"
            for project in (first, second):
                project.mkdir()
                initialize(project)
            store = Store(root / "state")
            app = AstraTui(store, first)
            async with app.run_test(size=(100, 32)) as pilot:
                await pilot.click("#new-multi")
                app.query_one("#new-projects", Input).value = f"{first};{second}"
                await pilot.click("#create-session")
                self.assertIsNotNone(app.coordination_id)
                self.assertEqual(store.for_launch(app.session_id)["project"], str(first))
                selector = app.query_one("#project-switch", Select)
                self.assertFalse(selector.has_class("hidden"))
                second_id = next(
                    member["session_id"]
                    for member in read_multi_session(store, app.coordination_id)["members"]
                    if member["project"] == str(second)
                )
                selector.value = second_id
                await pilot.pause()
                self.assertEqual(store.for_launch(app.session_id)["project"], str(second))
                self.assertEqual(len(session_choices(store)), 3)

    async def test_highlight_does_not_assign_work_and_native_launch_restores(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "project"
            project.mkdir()
            initialize(project)
            store = Store(root / "state")
            session = new_single_session(store, project)
            listing = {
                "works": [
                    {
                        "work_ref": "file:work/example.json",
                        "title": "Example",
                        "owner": "file",
                        "lane": "example",
                    }
                ],
                "coverage": {},
            }
            with (
                patch("astra_session.tui.assessment.work_listing", return_value=listing),
                patch("astra_session.tui.assessment.assessment_history", return_value=[]),
            ):
                app = AstraTui(store, project)
                async with app.run_test(size=(100, 30)) as pilot:
                    app.query_one("#session-list", OptionList).focus()
                    await pilot.press("enter")
                    self.assertEqual(app._highlighted_work(), "file:work/example.json")
                    self.assertIsNone(store.read(session["id"])["work_ref"])
                    with (
                        patch.object(app, "suspend", return_value=nullcontext()),
                        patch("astra_session.tui.launch", return_value=0) as launch,
                    ):
                        app._launch_provider("codex")
                    self.assertEqual(launch.call_args.args[1:3], (session["id"], "codex"))
                    self.assertIsNone(store.read(session["id"])["work_ref"])


if __name__ == "__main__":
    unittest.main()
