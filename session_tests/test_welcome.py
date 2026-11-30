from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import main, welcome
from counterfoil_session.session_binding import RefusalKind, SessionBindingRefusal
from counterfoil_session.store import Store


class WelcomeTests(unittest.TestCase):
    def test_bare_counterfoil_can_resume_without_initializing_current_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project with spaces"
            project.mkdir()
            store = Store(root / "state")
            session = store.create(project)
            with (
                patch("builtins.input", return_value="1"),
                patch("counterfoil_session.cli.shell", return_value=0) as run_shell,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(welcome(store, environment={}), 0)
            run_shell.assert_called_once_with(store, session["id"])
            self.assertEqual(len(store.sessions()), 1)
            self.assertEqual(list(project.iterdir()), [])

    def test_exit_from_empty_launchpad_creates_no_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state"
            with patch("builtins.input", return_value="exit"), redirect_stdout(io.StringIO()):
                self.assertEqual(welcome(Store(path), environment={}), 0)
            self.assertFalse(path.exists())

    def test_launch_environment_opens_the_named_session_without_the_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "state")
            store.create(project, "First")
            named = store.create(project, "Named by launch")
            with (
                patch("builtins.input", side_effect=AssertionError("prompt shown")),
                patch("counterfoil_session.cli.shell", return_value=5) as run_shell,
                redirect_stdout(io.StringIO()) as output,
            ):
                code = welcome(store, environment={"COUNTERFOIL_SESSION_ID": named["id"]})
            self.assertEqual(code, 5)
            run_shell.assert_called_once_with(store, named["id"])
            self.assertNotIn("choose a session", output.getvalue())
            self.assertEqual(len(store.sessions()), 2)

    def test_launch_environment_naming_an_unknown_session_refuses_without_the_prompt(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            store = Store(root / "state")
            with (
                patch("builtins.input", side_effect=AssertionError("prompt shown")),
                patch("counterfoil_session.cli.shell") as run_shell,
                redirect_stdout(io.StringIO()),
                self.assertRaises(SessionBindingRefusal) as refused,
            ):
                welcome(store, environment={"COUNTERFOIL_SESSION_ID": "20261109-missing"})
            self.assertIs(refused.exception.kind, RefusalKind.UNKNOWN_SESSION)
            self.assertIn("env -u COUNTERFOIL_SESSION_ID", str(refused.exception))
            run_shell.assert_not_called()
            self.assertFalse((root / "state").exists())

    def test_absent_or_empty_environment_keeps_the_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "state")
            store.create(project)
            for environment in ({}, {"COUNTERFOIL_SESSION_ID": ""}):
                with (
                    self.subTest(environment=environment),
                    patch("builtins.input", return_value="exit") as prompt,
                    patch("counterfoil_session.cli.shell") as run_shell,
                    redirect_stdout(io.StringIO()) as output,
                ):
                    self.assertEqual(welcome(store, environment=environment), 0)
                prompt.assert_called_once()
                run_shell.assert_not_called()
                self.assertIn("choose a session", output.getvalue())

    def test_a_typed_project_directory_enters_with_the_welcome_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            environment = {"COUNTERFOIL_SESSION_ID": ""}
            with (
                patch("builtins.input", return_value=str(project)),
                patch("counterfoil_session.project_cli.enter", return_value=3) as enter,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(welcome(Store(root / "state"), environment=environment), 3)
            enter.assert_called_once()
            self.assertEqual(enter.call_args.args[1], project)
            self.assertIs(enter.call_args.kwargs["environment"], environment)

    def test_bare_entry_without_a_project_passes_the_environment_to_the_welcome(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "state")
            named = store.create(project, "Named by launch")
            store.create(project, "Another")
            with (
                patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": named["id"]}),
                patch("counterfoil_session.project.discover_project", return_value=None),
                patch("counterfoil_session.cli.shell", return_value=0) as run_shell,
            ):
                code = main(["--state-dir", str(root / "state"), "--plain"])
            self.assertEqual(code, 0)
            run_shell.assert_called_once()
            self.assertEqual(run_shell.call_args.args[1], named["id"])

    def test_bare_entry_refuses_through_the_cli_error_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            with (
                patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": "20261109-missing"}),
                patch("counterfoil_session.project.discover_project", return_value=None),
                patch("builtins.input", side_effect=AssertionError("prompt shown")),
                patch("counterfoil_session.cli.shell") as run_shell,
                redirect_stderr(io.StringIO()) as stderr,
            ):
                code = main(["--state-dir", str(root / "state"), "--plain"])
            self.assertEqual(code, 1)
            self.assertRegex(
                stderr.getvalue(),
                r"^Counterfoil: COUNTERFOIL_SESSION_ID 20261109-missing is not saved in",
            )
            run_shell.assert_not_called()
