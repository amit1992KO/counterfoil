"""AI guide source scope and output validation with a mocked native provider."""

from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from counterfoil_session.guide import _parse_answer, _run_provider, ask_guide, guide_context
from counterfoil_session.project import initialize
from counterfoil_session.store import Store
from counterfoil_session.tui_state import new_single_session


def _process(
    command: list[str], output: str, *, returncode: int = 0, **kwargs: object
) -> object:
    kwargs["stdout"].write(output.encode())
    return SimpleNamespace(
        pid=2**31 - 1,
        returncode=returncode,
        poll=lambda: returncode,
        wait=lambda timeout=None: returncode,
    )


class GuideTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "one-project"
        self.project.mkdir()
        initialize(self.project)
        self.store = Store(self.root / "state")
        self.session = new_single_session(self.store, self.project, "Explain current work")

    def test_context_is_bound_to_the_exact_project(self) -> None:
        other = self.root / "other-project"
        other.mkdir()
        initialize(other)
        new_single_session(self.store, other, "Other private inquiry")
        context = guide_context(self.store, self.session["id"])
        self.assertEqual(context["sources"]["session"]["project"], str(self.project))
        self.assertEqual(context["sources"]["session"]["purpose"], "Explain current work")
        self.assertEqual(set(context["sources"]), {"session", "work_list"})
        self.assertEqual(context["sources"]["work_list"]["total"], 0)
        self.assertNotIn("Other private inquiry", json.dumps(context))
        self.assertNotIn(str(other), json.dumps(context))

    def test_guide_uses_a_tool_disabled_short_lived_provider(self) -> None:
        output = json.dumps(
            {
                "structured_output": {
                    "summary": "This is an exact saved session.",
                    "citations": ["session"],
                    "unknowns": ["No work is selected."],
                    "next_action": "none",
                    "reason": "No action can be inferred from session identity alone.",
                }
            }
        )
        with (
            patch("counterfoil_session.guide.shutil.which", return_value="/bin/claude"),
            patch(
                "counterfoil_session.guide.subprocess.Popen",
                side_effect=lambda command, **kwargs: _process(command, output, **kwargs),
            ) as run,
            patch.dict("os.environ", {"COUNTERFOIL_TUI_GUIDE": "claude"}),
        ):
            answer = ask_guide(self.store, self.session["id"], "What is this?")
        self.assertEqual(answer.citations, ("session",))
        command = run.call_args.args[0]
        self.assertIn("--restricted", command)
        self.assertIn("--safe-mode", command)
        self.assertIn("--no-session-persistence", command)
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertEqual(self.store.read(self.session["id"])["launches"], [])

    def test_invented_source_id_is_rejected(self) -> None:
        answer = {
            "summary": "A claim",
            "citations": ["other-project"],
            "unknowns": [],
            "next_action": "none",
            "reason": "No action",
        }
        with self.assertRaisesRegex(ValueError, "source validation"):
            _parse_answer(json.dumps(answer), {"session"}, "claude")

    @unittest.skipUnless(os.name == "posix", "owned process group requires POSIX")
    def test_failed_exited_parent_does_not_leave_owned_descendant(self) -> None:
        marker = self.root / "child-pid"
        child = "import time; time.sleep(30)"
        executable = self.root / "failed-guide"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import subprocess, sys, pathlib, time\n"
            f"p = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
            f"pathlib.Path({str(marker)!r}).write_text(str(p.pid))\n"
            "time.sleep(0.1)\nsys.exit(1)\n"
        )
        executable.chmod(0o700)
        try:
            with patch("counterfoil_session.guide.shutil.which", return_value=str(executable)):
                with self.assertRaisesRegex(ValueError, "guide failed"):
                    _run_provider("claude", "fixture only")
            deadline = time.monotonic() + 3
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(int(marker.read_text()), 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.01)
            self.assertFalse(alive, "exited parent's owned child was not stopped")
        finally:
            if marker.exists():
                try:
                    os.kill(int(marker.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_codex_fallback_is_read_only_and_ephemeral(self) -> None:
        answer = {
            "summary": "This session belongs to one project.",
            "citations": ["session"],
            "unknowns": [],
            "next_action": "none",
            "reason": "No work is selected.",
        }
        commands = []

        def run(command: list[str], **kwargs: object) -> object:
            commands.append(command)
            if command[0] == "/bin/claude":
                return _process(command, "", returncode=1, **kwargs)
            Path(command[command.index("--output-last-message") + 1]).write_text(
                json.dumps(answer)
            )
            return _process(command, "", **kwargs)

        with (
            patch(
                "counterfoil_session.guide.shutil.which",
                side_effect=lambda name: f"/bin/{name}",
            ),
            patch("counterfoil_session.guide.subprocess.Popen", side_effect=run),
            patch.dict("os.environ", {"COUNTERFOIL_TUI_GUIDE": "auto"}),
        ):
            result = ask_guide(self.store, self.session["id"], "What is this?")
        self.assertEqual(result.provider, "codex")
        command = commands[1]
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertIn("--ephemeral", command)
        self.assertIn("--ignore-user-config", command)
        self.assertIn("--ignore-rules", command)
        self.assertEqual(self.store.read(self.session["id"])["launches"], [])


if __name__ == "__main__":
    unittest.main()
