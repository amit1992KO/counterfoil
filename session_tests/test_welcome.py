from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from astra_session.cli import welcome
from astra_session.store import Store


class WelcomeTests(unittest.TestCase):
    def test_bare_astra_can_resume_without_initializing_current_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project with spaces"
            project.mkdir()
            store = Store(root / "state")
            session = store.create(project)
            with (
                patch("builtins.input", return_value="1"),
                patch("astra_session.cli.shell", return_value=0) as run_shell,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(welcome(store), 0)
            run_shell.assert_called_once_with(store, session["id"])
            self.assertEqual(len(store.sessions()), 1)
            self.assertEqual(list(project.iterdir()), [])

    def test_exit_from_empty_launchpad_creates_no_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state"
            with patch("builtins.input", return_value="exit"), redirect_stdout(io.StringIO()):
                self.assertEqual(welcome(Store(path)), 0)
            self.assertFalse(path.exists())
