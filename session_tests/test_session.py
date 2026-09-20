from __future__ import annotations

import concurrent.futures
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from astra_session.app import make_server
from astra_session.cli import terminal_command
from astra_session.launch import launch, matching_codex_log, provider_command
from astra_session.store import DEFAULT_METHOD, RevisionConflict, Store


class SessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "a project with spaces"
        self.project.mkdir()
        self.store = Store(self.root / "external")
        self.session = self.store.create(self.project, "Operator test")
        self.sid = self.session["id"]

    def test_private_state_and_project_unchanged(self) -> None:
        self.assertEqual(list(self.project.iterdir()), [])
        path = self.store.directory(self.sid) / "session.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.store.read(self.sid)["purpose"], "Operator test")
        with self.assertRaises(ValueError):
            Store(self.project / "state").create(self.project)
        with self.assertRaises(ValueError):
            self.store.read("../../escape")

    def test_revision_race_has_one_winner_and_durable_history(self) -> None:
        method = dict(DEFAULT_METHOD, WS02="Stop when the material uncertainty is resolved.")

        def revise() -> str:
            try:
                self.store.revise(self.sid, 1, method, "Narrow stop condition")
                return "saved"
            except RevisionConflict:
                return "conflict"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: revise(), range(2)))
        self.assertCountEqual(results, ["saved", "conflict"])
        after = self.store.read(self.sid)
        self.assertEqual(after["method_revision"], 2)
        self.assertEqual(after["revisions"][0]["method"], DEFAULT_METHOD)
        self.assertEqual(after["method"], method)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_revision_validation_is_atomic(self) -> None:
        for expected, method, reason in (
            (True, DEFAULT_METHOD, "x"),
            (1, {}, "x"),
            (1, DEFAULT_METHOD, ""),
            (1, dict(DEFAULT_METHOD, WS03="x" * 8001), "x"),
        ):
            with self.assertRaises(ValueError):
                self.store.revise(self.sid, expected, method, reason)
        self.assertEqual(self.store.read(self.sid)["method_revision"], 1)

    def test_source_dedup_and_provider_validation(self) -> None:
        path = self.root / "session.jsonl"
        for _ in range(2):
            self.store.add_source(self.sid, "claude", path)
        self.assertEqual(len(self.store.read(self.sid)["sources"]), 1)
        with self.assertRaises(ValueError):
            self.store.add_source(self.sid, "claude", self.root / ".env")
        with self.assertRaises(ValueError):
            self.store.add_source(self.sid, "other", path)

    def test_native_child_preserves_environment_cwd_args_and_exit(self) -> None:
        fixture = self.root / "native-fixture.py"
        receipt = self.root / "receipt.json"
        fixture.write_text(
            "import os,sys,json\n"
            "from pathlib import Path\n"
            f"Path({str(receipt)!r}).write_text(json.dumps({{'cwd':os.getcwd(),"
            "'args':sys.argv[1:],'session':os.environ['ASTRA_SESSION_ID'],"
            "'revision':os.environ['ASTRA_METHOD_REVISION'],"
            "'inherited':os.environ['ASTRA_TEST_SENTINEL']}))\n"
            "sys.exit(7)\n"
        )
        with (
            patch(
                "astra_session.launch.provider_command",
                return_value=[sys.executable, str(fixture), "a b", "$(not-shell)"],
            ),
            patch.dict(os.environ, {"ASTRA_TEST_SENTINEL": "preserved"}),
        ):
            code = launch(self.store, self.sid, "claude")
        self.assertEqual(code, 7)
        result = json.loads(receipt.read_text())
        self.assertEqual(result["args"], ["a b", "$(not-shell)"])
        self.assertEqual(result["cwd"], str(self.project))
        self.assertEqual(result["inherited"], "preserved")
        self.assertEqual(result["revision"], "1")
        entry = self.store.read(self.sid)["launches"][0]
        self.assertEqual(entry["exit_code"], 7)
        self.assertEqual(entry["status"], "failed")
        self.assertTrue(entry["ended_at"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_provider_command_pins_revision_with_native_yolo_defaults(self) -> None:
        self.store.revise(
            self.sid, 1, dict(DEFAULT_METHOD, WS01="Test revised work contract"), "Test"
        )
        with patch(
            "astra_session.launch.shutil.which", side_effect=lambda name: f"/bin/{name}"
        ):
            for provider in ("claude", "codex"):
                command = provider_command(
                    provider, self.store.read(self.sid), "unique-marker", []
                )
                text = " ".join(command)
                self.assertIn("method revision 2", text)
                self.assertIn("Test revised work contract", text)
                self.assertIn("Astra attachment unique-marker.", text)
                expected = (
                    "--dangerously-skip-permissions"
                    if provider == "claude"
                    else "--dangerously-bypass-approvals-and-sandbox"
                )
                self.assertIn(expected, command)
                self.assertNotIn("--bare", text)
            with self.assertRaises(ValueError):
                provider_command("claude", self.session, "id", ["--resume", "old"])

    def test_multiplexer_argv_handles_spaces(self) -> None:
        with patch("astra_session.cli.shutil.which", side_effect=lambda name: f"/bin/{name}"):
            tmux = terminal_command(self.store, self.sid, "tmux")
            cmux = terminal_command(self.store, self.sid, "cmux")
        self.assertEqual(tmux[tmux.index("-c") + 1], str(self.project))
        self.assertIn("resume", tmux)
        import shlex

        self.assertEqual(shlex.split(cmux[-1])[-2:], ["resume", self.sid])

    def test_codex_association_requires_matching_project_and_unique_prompt(self) -> None:
        home = self.root / "home"
        folder = home / ".codex" / "sessions" / datetime.now(UTC).strftime("%Y/%m/%d")
        folder.mkdir(parents=True)
        path = folder / "rollout.jsonl"
        meta = {"type": "session_meta", "payload": {"cwd": str(self.project)}}
        prompt = {
            "type": "response_item",
            "payload": {
                "role": "user",
                "content": [{"type": "input_text", "text": "Astra attachment unique."}],
            },
        }
        path.write_text(json.dumps(meta) + "\n" + json.dumps(prompt) + "\n")
        with patch("astra_session.launch.Path.home", return_value=home):
            self.assertEqual(
                matching_codex_log(self.project, "Astra attachment unique.", 0), path
            )
            self.assertIsNone(matching_codex_log(self.project, "different", 0))
            self.assertIsNone(matching_codex_log(self.root, "Astra attachment unique.", 0))


class APITests(unittest.TestCase):
    def setUp(self) -> None:
        SessionTests.setUp(self)
        self.server = make_server(self.store, self.sid)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(
        self,
        path: str,
        payload: dict | None = None,
        headers: dict | None = None,
        auth: bool = True,
    ) -> tuple[int, dict]:
        fields = {"X-Astra-Token": self.server.astra_token} if auth else {}
        if payload is not None:
            fields["Content-Type"] = "application/json"
        fields.update(headers or {})
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers=fields,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_api_auth_origin_and_host(self) -> None:
        self.assertEqual(self.request("/api/health", auth=False)[0], 401)
        self.assertEqual(
            self.request("/api/health", headers={"Origin": "https://example.test"})[0], 403
        )
        self.assertEqual(self.request("/api/health", headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.request("/api/health")[1]["session"], self.sid)
        self.assertEqual(self.request("/api/file?path=/etc/passwd")[0], 404)

    def test_api_revision_persists_and_detects_stale_editor(self) -> None:
        data = {
            "expected_revision": 1,
            "method": dict(DEFAULT_METHOD, WS04="Check current owners"),
            "reason": "Resume gap",
        }
        self.assertEqual(self.request("/api/revision", data, auth=False)[0], 401)
        self.assertEqual(self.request("/api/revision", data)[1]["revision"], 2)
        self.assertEqual(self.request("/api/revision", data)[0], 409)
        self.assertEqual(self.store.read(self.sid)["method"]["WS04"], "Check current owners")
        self.assertEqual(list(self.project.iterdir()), [])

    def test_api_does_not_accept_extra_authority_fields(self) -> None:
        data = {
            "expected_revision": 1,
            "method": DEFAULT_METHOD,
            "reason": "test",
            "execute": "anything",
        }
        self.assertEqual(self.request("/api/revision", data)[0], 400)
        self.assertEqual(self.store.read(self.sid)["method_revision"], 1)


if __name__ == "__main__":
    unittest.main()
