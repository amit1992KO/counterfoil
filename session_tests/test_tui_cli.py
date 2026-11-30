"""Bare interactive entry selects the TUI and the explicit plain escape hatch."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import main
from counterfoil_session.project import initialize
from counterfoil_session.store import Store
from counterfoil_session.tui_state import new_single_session


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class TuiCliTests(unittest.TestCase):
    def capture(self, *args: object, environment: dict[str, str], **kwargs: object) -> int:
        """Record only the session variable: the live mapping is restored after the call."""
        self.seen = {
            name: value
            for name, value in environment.items()
            if name == "COUNTERFOIL_SESSION_ID"
        }
        return 0

    def test_bare_interactive_entry_uses_session_chooser(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with (
                patch("sys.stdin", Tty()),
                patch("sys.stdout", Tty()),
                patch("counterfoil_session.project.discover_project", return_value=root),
                patch("counterfoil_session.tui.run_tui", return_value=23) as run_tui,
                patch("counterfoil_session.project_cli.enter") as plain,
            ):
                code = main(["--state-dir", str(root / "state")])
            self.assertEqual(code, 23)
            self.assertEqual(run_tui.call_args.args[1], root)
            plain.assert_not_called()

    def test_bare_interactive_entry_passes_the_launch_environment_to_the_tui(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with (
                patch("sys.stdin", Tty()),
                patch("sys.stdout", Tty()),
                patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": "20261109-abc"}),
                patch("counterfoil_session.project.discover_project", return_value=root),
                patch("counterfoil_session.tui.run_tui", side_effect=self.capture) as run_tui,
            ):
                main(["--state-dir", str(root / "state")])
            run_tui.assert_called_once()
            self.assertEqual(self.seen, {"COUNTERFOIL_SESSION_ID": "20261109-abc"})

    def test_tui_subcommand_passes_the_launch_environment_to_the_tui(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with (
                patch("sys.stdin", Tty()),
                patch("sys.stdout", Tty()),
                patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": "20261109-abc"}),
                patch("counterfoil_session.tui.run_tui", side_effect=self.capture) as run_tui,
            ):
                main(["--state-dir", str(root / "state"), "tui", "--project", str(root)])
            run_tui.assert_called_once()
            self.assertEqual(self.seen, {"COUNTERFOIL_SESSION_ID": "20261109-abc"})

    def test_environment_naming_a_foreign_session_refuses_before_the_app_renders(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            atlas = root / "atlas"
            northstar = root / "northstar"
            for project in (atlas, northstar):
                project.mkdir()
                initialize(project)
            store = Store(root / "state")
            foreign = new_single_session(store, northstar, "Northstar work")
            for argv in ([], ["tui", "--project", str(atlas)]):
                with (
                    self.subTest(argv=argv),
                    patch("sys.stdin", Tty()),
                    patch("sys.stdout", Tty()),
                    patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": foreign["id"]}),
                    patch("counterfoil_session.project.discover_project", return_value=atlas),
                    patch("counterfoil_session.tui.CounterfoilTui.run") as render,
                    redirect_stderr(io.StringIO()) as stderr,
                ):
                    code = main(["--state-dir", str(root / "state"), *argv])
                self.assertEqual(code, 1)
                self.assertRegex(
                    stderr.getvalue(),
                    r"^Counterfoil: Session belongs to a different project: "
                    r"COUNTERFOIL_SESSION_ID .*env -u COUNTERFOIL_SESSION_ID",
                )
                render.assert_not_called()

    def test_plain_flag_keeps_compatible_shell(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with (
                patch("sys.stdin", Tty()),
                patch("sys.stdout", Tty()),
                patch("counterfoil_session.project.discover_project", return_value=root),
                patch("counterfoil_session.tui.run_tui") as run_tui,
                patch("counterfoil_session.project_cli.enter", return_value=7) as plain,
            ):
                code = main(["--state-dir", str(root / "state"), "--plain"])
            self.assertEqual(code, 7)
            plain.assert_called_once()
            run_tui.assert_not_called()


if __name__ == "__main__":
    unittest.main()
