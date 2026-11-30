"""Project-bound provider adapter and launch receipt checks."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.launch import launch, provider_command
from counterfoil_session.project import initialize, project_context, revise_method
from counterfoil_session.providers import provider_names
from counterfoil_session.store import Store


class ReceiptStore:
    def __init__(self, session: dict, root: Path):
        self.session = copy.deepcopy(session)
        self.launch_snapshot = copy.deepcopy(session)
        self.refreshes = 0
        self.root = root

    def for_launch(self, session_id: str) -> dict:
        self.assert_id(session_id)
        self.refreshes += 1
        return copy.deepcopy(self.launch_snapshot)

    def read(self, session_id: str) -> dict:
        self.assert_id(session_id)
        return copy.deepcopy(self.session)

    def update(self, session_id: str, change):
        self.assert_id(session_id)
        return change(self.session)

    def add_source(
        self, session_id: str, provider: str, path: Path, *, launch_id: str | None = None
    ) -> None:
        self.assert_id(session_id)
        self.session.setdefault("sources", []).append({"provider": provider, "path": str(path)})

    def directory(self, session_id: str) -> Path:
        self.assert_id(session_id)
        path = self.root / session_id
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path

    def assert_id(self, session_id: str) -> None:
        if session_id != self.session["id"]:
            raise FileNotFoundError(session_id)


class ProjectProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project with spaces"
        self.project.mkdir()
        self.context = "Owner map: registry/contracts\nMethod source: .counterfoil/METHOD.md"
        self.session = {
            "id": "project-session",
            "project": str(self.project),
            "project_id": "project-123",
            "purpose": "Fixture launch",
            "method_source": "project",
            "method_revision": 4,
            "method_digest": "a" * 64,
            "method": {"WS00": "Keep exact evidence.", "WS01": "Honor scope."},
            "context": self.context,
            "provider_adapters": {
                "fixture": {"command": [sys.executable, "{prompt}"]},
            },
            "launches": [],
        }

    def test_native_commands_inject_project_snapshot_and_keep_safe_options(self) -> None:
        with patch(
            "counterfoil_session.launch.shutil.which", side_effect=lambda name: f"/bin/{name}"
        ):
            claude = provider_command("claude", self.session, "marker", ["--model", "opus"])
            codex = provider_command(
                "codex", self.session, "marker", ["-c", 'model_reasoning_effort="high"']
            )
            gemini = provider_command("gemini", self.session, "marker", ["--model", "pro"])

        for command in (claude, codex, gemini):
            rendered = "\n".join(command)
            self.assertIn("Counterfoil attachment marker.", rendered)
            self.assertIn(self.context, rendered)
            self.assertIn("digest " + "a" * 64, rendered)
        self.assertEqual(claude[1:4], ["--session-id", "marker", "--append-system-prompt"])
        self.assertIn("--dangerously-skip-permissions", claude)
        self.assertEqual(
            codex[1:4],
            [
                "--dangerously-bypass-approvals-and-sandbox",
                "-c",
                'model_reasoning_effort="high"',
            ],
        )
        self.assertEqual(gemini[-2], "--prompt-interactive")
        self.assertIn("Counterfoil attachment marker.", gemini[-1])

    def test_claude_print_mode_preserves_native_task_and_managed_prompt(self) -> None:
        result_path = self.root / "claude-print-result.json"
        fixture_path = self.root / "claude"
        fixture_path.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "Path(os.environ['NATIVE_FIXTURE_OUTPUT']).write_text(json.dumps(sys.argv[1:]))\n",
            encoding="utf-8",
        )
        fixture_path.chmod(0o700)
        extra = [
            "--print",
            "--output-format",
            "json",
            "--tools",
            "Read",
            "--",
            "Summarize the fixture project",
        ]
        store = ReceiptStore(self.session, self.root / "print-store")
        with (
            patch("counterfoil_session.launch.shutil.which", return_value=str(fixture_path)),
            patch.dict(os.environ, {"NATIVE_FIXTURE_OUTPUT": str(result_path)}),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(launch(store, self.session["id"], "claude", extra), 0)
        arguments = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertEqual(arguments[-len(extra) :], extra)
        self.assertEqual(arguments[:3:2], ["--session-id", "--append-system-prompt"])
        self.assertIn(self.context, arguments[3])
        self.assertIn("Counterfoil attachment", arguments[3])
        self.assertEqual(arguments[4], "--dangerously-skip-permissions")

    def test_project_bound_legacy_session_without_adoption_uses_session_budget(self) -> None:
        store = ReceiptStore(self.session, self.root / "legacy-store")
        with patch(
            "counterfoil_session.launch.provider_command",
            return_value=[sys.executable, "-c", "pass"],
        ):
            self.assertEqual(launch(store, self.session["id"], "codex"), 0)

        receipt = store.read(self.session["id"])["launches"][0]
        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text(encoding="utf-8"))
        self.assertEqual(snapshot["context_budget"]["session"]["project_id"], "project-123")
        self.assertEqual(snapshot["context_budget"]["sources"], [])

    def test_gemini_option_terminator_cannot_demote_managed_prompt(self) -> None:
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/provider"):
            with self.assertRaisesRegex(ValueError, "managed prompt"):
                provider_command("gemini", self.session, "marker", ["--"])
            claude = provider_command(
                "claude", self.session, "marker", ["--tools", "Read", "--", "Task"]
            )
        self.assertEqual(claude[-4:], ["--tools", "Read", "--", "Task"])

    def test_identity_and_prompt_redirection_options_are_rejected(self) -> None:
        blocked = {
            "claude": ["--add-dir", "../other"],
            "codex": ["-C", "../other"],
            "gemini": ["--prompt=other instructions"],
        }
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/provider"):
            for provider, arguments in blocked.items():
                with (
                    self.subTest(provider=provider),
                    self.assertRaisesRegex(ValueError, "new worker"),
                ):
                    provider_command(provider, self.session, "marker", arguments)
            for provider in ("claude", "codex", "gemini"):
                with self.subTest(provider=provider), self.assertRaises(ValueError):
                    provider_command(provider, self.session, "marker", ["--resume=old"])

    def test_native_permission_tool_search_and_config_options_are_preserved(self) -> None:
        cases = (
            ("claude", ["--tools", "Read", "--permission-mode", "plan"]),
            (
                "codex",
                [
                    "--search",
                    "-c",
                    'sandbox_mode="danger-full-access"',
                    "--config",
                    'approval_policy="never"',
                ],
            ),
            ("codex", ["-c", 'model_reasoning_effort="high"']),
            ("codex", ["--config", 'model="gpt-6-counterfoil"']),
            ("codex", ["-c=x=1"]),
            ("gemini", ["--approval-mode", "yolo", "--sandbox"]),
        )
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/provider"):
            for provider, arguments in cases:
                with self.subTest(provider=provider, arguments=arguments):
                    command = provider_command(provider, self.session, "marker", arguments)
                    if provider == "claude":
                        self.assertEqual(command[-len(arguments) :], arguments)
                    elif provider == "gemini":
                        self.assertEqual(command[1 : 1 + len(arguments)], arguments)
                    else:
                        self.assertEqual(command[-len(arguments) - 1 : -1], arguments)
                    if provider == "claude" and "--permission-mode" in arguments:
                        self.assertNotIn("--dangerously-skip-permissions", command)
                    if provider == "codex":
                        override = any(
                            setting in " ".join(arguments)
                            for setting in ("sandbox_mode=", "approval_policy=")
                        )
                        self.assertEqual(
                            "--dangerously-bypass-approvals-and-sandbox" in command,
                            not override,
                        )

    def test_explicit_native_permission_flags_override_yolo_defaults(self) -> None:
        cases = (
            ("claude", ["--permission-mode=plan"], "--dangerously-skip-permissions"),
            (
                "codex",
                ["--sandbox", "workspace-write"],
                "--dangerously-bypass-approvals-and-sandbox",
            ),
            ("codex", ["--approve-for-me"], "--dangerously-bypass-approvals-and-sandbox"),
        )
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/provider"):
            for provider, arguments, default in cases:
                with self.subTest(provider=provider, arguments=arguments):
                    command = provider_command(provider, self.session, "marker", arguments)
                    self.assertNotIn(default, command)
                    if provider == "claude":
                        self.assertEqual(command[-len(arguments) :], arguments)
                    else:
                        self.assertEqual(command[-len(arguments) - 1 : -1], arguments)

    def test_custom_adapter_has_one_literal_prompt_argument_and_no_shell(self) -> None:
        custom = copy.deepcopy(self.session)
        custom["provider_adapters"] = {
            "fixture": {"command": ["fixture-bin", "--initial", "{prompt}"]},
            "shell": {"command": ["sh", "-c", "{prompt}"]},
            "double": {"command": ["fixture-bin", "{prompt}", "{prompt}"]},
            "embedded": {"command": ["fixture-bin", "--prompt={prompt}"]},
            "env-shell": {"command": ["env", "sh", "-c", "{prompt}"]},
            "python-eval": {"command": [sys.executable, "-c", "{prompt}"]},
        }
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/fixture"):
            command = provider_command("fixture", custom, "marker", [])
            self.assertEqual(command[:2], ["/native/fixture", "--initial"])
            self.assertIn("Counterfoil attachment marker.", command[2])
            for name in ("shell", "double", "embedded", "python-eval"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    provider_command(name, custom, "marker", [])
            wrapped = provider_command("env-shell", custom, "marker", [])
            self.assertEqual(wrapped[1:3], ["sh", "-c"])
            self.assertIn("Counterfoil attachment marker.", wrapped[3])
            with self.assertRaises(ValueError):
                provider_command("fixture", custom, "marker", ["--other"])
        self.assertEqual(
            provider_names(custom),
            [
                "claude",
                "codex",
                "gemini",
                "double",
                "embedded",
                "env-shell",
                "fixture",
                "python-eval",
                "shell",
            ],
        )

    def test_launch_receipt_records_delivery_without_acknowledgment(self) -> None:
        result_path = self.root / "provider-result.json"
        fixture_path = self.root / "provider-fixture.py"
        fixture_path.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "Path(sys.argv[1]).write_text(json.dumps({\n"
            "  'cwd': os.getcwd(), 'prompt': sys.argv[2],\n"
            "  'credential': os.environ.get('PROVIDER_TEST_CREDENTIAL'),\n"
            "  'session': os.environ.get('COUNTERFOIL_SESSION_ID'),\n"
            "  'revision': os.environ.get('COUNTERFOIL_METHOD_REVISION'),\n"
            "}))\n"
            "raise SystemExit(7)\n",
            encoding="utf-8",
        )
        session = copy.deepcopy(self.session)
        session["provider_adapters"] = {
            "fixture": {
                "command": [
                    sys.executable,
                    str(fixture_path),
                    str(result_path),
                    "{prompt}",
                ]
            }
        }
        store = ReceiptStore(session, self.root / "receipt-store")
        output = StringIO()
        with (
            patch.dict(os.environ, {"PROVIDER_TEST_CREDENTIAL": "unchanged"}),
            redirect_stderr(output),
        ):
            code = launch(store, session["id"], "fixture")

        self.assertEqual(code, 7)
        self.assertEqual(store.refreshes, 1)
        process_result = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertEqual(process_result["cwd"], str(self.project))
        self.assertEqual(process_result["credential"], "unchanged")
        self.assertEqual(process_result["session"], session["id"])
        self.assertEqual(process_result["revision"], "4")
        self.assertIn(self.context, process_result["prompt"])
        self.assertIn("instructions prepared", output.getvalue())
        self.assertIn("method revision 4", output.getvalue())
        self.assertNotIn("accepted", output.getvalue())

        receipt = store.session["launches"][0]
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["exit_code"], 7)
        self.assertEqual(receipt["project_id"], "project-123")
        self.assertEqual(receipt["method_digest"], "a" * 64)
        self.assertTrue(receipt["instructions_supplied"])
        self.assertEqual(receipt["instruction_status"], "supplied-via-native-argv")
        self.assertEqual(receipt["log_support"], "unsupported")
        self.assertNotIn("acknowledged", receipt)
        self.assertNotIn("accepted", receipt)
        snapshot_path = Path(receipt["instruction_snapshot"])
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(snapshot_path.stat().st_mode), 0o400)
        self.assertEqual(snapshot["prompt"], process_result["prompt"])
        self.assertEqual(snapshot["context"], self.context)
        self.assertEqual(snapshot["prompt_digest"], receipt["prompt_digest"])
        self.assertEqual(
            receipt["prompt_digest"],
            hashlib.sha256(process_result["prompt"].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(snapshot["context_digest"], receipt["context_digest"])
        self.assertEqual(snapshot["status"], "prepared")

    def test_missing_gemini_is_reported_before_a_receipt(self) -> None:
        store = ReceiptStore(self.session, self.root / "missing-store")
        with patch("counterfoil_session.launch.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "gemini provider is not installed"):
                launch(store, self.session["id"], "gemini")
        self.assertEqual(store.session["launches"], [])

    def test_real_project_bound_store_supplies_provider_context(self) -> None:
        manifest = initialize(self.project)
        result_path = self.root / "refreshed-result.json"
        fixture_path = self.root / "refreshed-fixture.py"
        fixture_path.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "Path(sys.argv[1]).write_text(json.dumps({'prompt': sys.argv[2]}))\n",
            encoding="utf-8",
        )
        manifest["providers"] = {
            "fixture": {
                "command": [
                    sys.executable,
                    str(fixture_path),
                    str(result_path),
                    "{prompt}",
                ]
            }
        }
        (self.project / ".counterfoil/project.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        store = Store(self.root / "external-session-state")
        session = store.create(self.project, "Bound launch", project_bound=True)
        before = store.for_launch(session["id"])
        method = dict(before["method"], WS02="Revised after session creation.")
        revise_method(self.project, before["method_revision"], method, "Provider refresh")
        with redirect_stderr(StringIO()):
            self.assertEqual(launch(store, session["id"], "fixture"), 0)
        refreshed = store.for_launch(session["id"])
        command_prompt = json.loads(result_path.read_text(encoding="utf-8"))["prompt"]
        receipt = store.read(session["id"])["launches"][0]
        launch_snapshot = json.loads(
            Path(receipt["instruction_snapshot"]).read_text(encoding="utf-8")
        )

        self.assertEqual(refreshed["project_id"], manifest["project_id"])
        self.assertEqual(refreshed["method_source"], "project")
        self.assertEqual(refreshed["method_revision"], 2)
        self.assertNotEqual(refreshed["method_digest"], before["method_digest"])
        self.assertNotEqual(refreshed["context"], before["context"])
        self.assertIn(str(self.project), refreshed["context"])
        self.assertEqual(refreshed["context"], project_context(self.project)["context"])
        self.assertIn(refreshed["context"], command_prompt)
        self.assertIn(refreshed["method_digest"], command_prompt)
        self.assertIn("Revised after session creation.", command_prompt)
        self.assertEqual(launch_snapshot["context"], refreshed["context"])
        self.assertEqual(launch_snapshot["prompt"], command_prompt)
        self.assertEqual(receipt["method_digest"], refreshed["method_digest"])


if __name__ == "__main__":
    unittest.main()
