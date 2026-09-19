"""Bare interactive entry selects the TUI and the explicit plain escape hatch."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from astra_session.cli import main


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class TuiCliTests(unittest.TestCase):
    def test_bare_interactive_entry_uses_session_chooser(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with (
                patch("sys.stdin", Tty()),
                patch("sys.stdout", Tty()),
                patch("astra_session.project.discover_project", return_value=root),
                patch("astra_session.tui.run_tui", return_value=23) as run_tui,
                patch("astra_session.project_cli.enter") as plain,
            ):
                code = main(["--state-dir", str(root / "state")])
            self.assertEqual(code, 23)
            self.assertEqual(run_tui.call_args.args[1], root)
            plain.assert_not_called()

    def test_plain_flag_keeps_compatible_shell(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with (
                patch("sys.stdin", Tty()),
                patch("sys.stdout", Tty()),
                patch("astra_session.project.discover_project", return_value=root),
                patch("astra_session.tui.run_tui") as run_tui,
                patch("astra_session.project_cli.enter", return_value=7) as plain,
            ):
                code = main(["--state-dir", str(root / "state"), "--plain"])
            self.assertEqual(code, 7)
            plain.assert_called_once()
            run_tui.assert_not_called()


if __name__ == "__main__":
    unittest.main()
