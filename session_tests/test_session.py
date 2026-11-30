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

from counterfoil_session.app import make_server
from counterfoil_session.cli import terminal_command
from counterfoil_session.launch import launch, matching_codex_log, provider_command
from counterfoil_session.project import initialize, project_context
from counterfoil_session.store import (
    DEFAULT_METHOD,
    RevisionConflict,
    Store,
    session_root_generation,
)
from counterfoil_session.work_session import WorkSessionIdentity
from counterfoil_session.work_session_store import WorkSessionStore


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

    def _managed_session(self, work_session_id: str = "work-123") -> dict:
        initialize(self.project)
        identity = WorkSessionIdentity(
            work_session_id=work_session_id,
            project_id=project_context(self.project)["project_id"],
            project_path=str(self.project),
            work_ref="file:work/example.json",
            integration_ref="refs/heads/main",
            publication="local-only",
        )
        WorkSessionStore(self.store.root).create(
            identity, request_digest="a" * 64, retry_key="create-1"
        )
        return self.store.create(
            self.project, project_bound=True, work_session_id=work_session_id
        )

    def test_private_state_and_project_unchanged(self) -> None:
        self.assertEqual(list(self.project.iterdir()), [])
        path = self.store.directory(self.sid) / "session.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.store.read(self.sid)["purpose"], "Operator test")
        with self.assertRaises(ValueError):
            Store(self.project / "state").create(self.project)
        with self.assertRaises(ValueError):
            self.store.read("../../escape")

    def test_managed_binding_is_opt_in_and_validated_at_create(self) -> None:
        original = (self.store.directory(self.sid) / "session.json").read_bytes()
        self.assertNotIn("work_session_id", self.store.read(self.sid))
        with self.assertRaises(ValueError):
            self.store.create(self.project, work_session_id="work-123")
        managed = self._managed_session()
        self.assertEqual(managed["work_session_id"], "work-123")
        self.assertEqual(self.store.read(managed["id"])["work_session_id"], "work-123")
        self.assertEqual(
            (self.store.directory(self.sid) / "session.json").read_bytes(), original
        )
        for invalid in ("", "../escape", "x" * 81, 7):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.create(self.project, project_bound=True, work_session_id=invalid)

    def test_managed_binding_requires_matching_existing_journal(self) -> None:
        initialize(self.project)
        with self.assertRaisesRegex(ValueError, "existing work session"):
            self.store.create(self.project, project_bound=True, work_session_id="absent")
        identity = WorkSessionIdentity(
            work_session_id="wrong-path",
            project_id=project_context(self.project)["project_id"],
            project_path=str(self.root / "another-project"),
            work_ref="file:work/example.json",
            integration_ref="refs/heads/main",
            publication="local-only",
        )
        WorkSessionStore(self.store.root).create(
            identity, request_digest="a" * 64, retry_key="create-1"
        )
        with self.assertRaises(ValueError):
            self.store.create(self.project, project_bound=True, work_session_id="wrong-path")

    def test_managed_binding_is_one_saved_session_per_work_attempt(self) -> None:
        first = self._managed_session()
        with self.assertRaises(ValueError):
            self.store.create(self.project, project_bound=True, work_session_id="work-123")
        self.assertEqual(self.store.read(first["id"])["work_session_id"], "work-123")

    def test_update_cannot_rebind_project_path_or_work_session(self) -> None:
        managed = self._managed_session()
        for session_id, changed in (
            (managed["id"], {"work_session_id": "other-work"}),
            (managed["id"], {"project": str(self.root)}),
            (managed["id"], {"project_id": "invented"}),
            (managed["id"], {"id": "other-session"}),
            (self.sid, {"work_session_id": "work-123"}),
        ):
            with self.subTest(changed=changed):
                path = self.store.directory(session_id) / "session.json"
                before = path.read_bytes()
                generation = session_root_generation(self.store.root)
                with self.assertRaises(ValueError):
                    self.store.update(
                        session_id, lambda value, changed=changed: value.update(changed)
                    )
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(session_root_generation(self.store.root), generation)

    def test_update_cannot_delete_managed_binding(self) -> None:
        managed = self._managed_session()
        session_id = managed["id"]
        before = self.store.read(session_id)
        with self.assertRaises(ValueError):
            self.store.update(session_id, lambda value: value.pop("work_session_id"))
        self.assertEqual(self.store.read(session_id), before)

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
            "'args':sys.argv[1:],'session':os.environ['COUNTERFOIL_SESSION_ID'],"
            "'revision':os.environ['COUNTERFOIL_METHOD_REVISION'],"
            "'launch':os.environ['COUNTERFOIL_LAUNCH_ID'],"
            "'project':os.environ.get('COUNTERFOIL_PROJECT_ID'),"
            "'work':os.environ.get('COUNTERFOIL_WORK_REF'),"
            "'runtime':{k:os.environ.get(k) for k in "
            "['COUNTERFOIL_REPLICA_ID','COUNTERFOIL_RUNTIME_ID','COUNTERFOIL_INVOCATION_ID',"
            "'COUNTERFOIL_PROJECTION_PATH','COUNTERFOIL_PROJECTION_DIGEST']},"
            "'inherited':os.environ['COUNTERFOIL_TEST_SENTINEL']}))\n"
            "sys.exit(7)\n"
        )
        with (
            patch(
                "counterfoil_session.launch.provider_command",
                return_value=[sys.executable, str(fixture), "a b", "$(not-shell)"],
            ),
            patch.dict(
                os.environ,
                {
                    "COUNTERFOIL_TEST_SENTINEL": "preserved",
                    "COUNTERFOIL_LAUNCH_ID": "parent-launch",
                    "COUNTERFOIL_PROJECT_ID": "parent-project",
                    "COUNTERFOIL_WORK_REF": "file:parent/work.json",
                    "COUNTERFOIL_REPLICA_ID": "parent-replica",
                    "COUNTERFOIL_RUNTIME_ID": "parent-runtime",
                    "COUNTERFOIL_INVOCATION_ID": "parent-invocation",
                    "COUNTERFOIL_PROJECTION_PATH": "/parent/projection.txt",
                    "COUNTERFOIL_PROJECTION_DIGEST": "0" * 64,
                },
            ),
        ):
            code = launch(self.store, self.sid, "claude")
        self.assertEqual(code, 7)
        result = json.loads(receipt.read_text())
        self.assertEqual(result["args"], ["a b", "$(not-shell)"])
        self.assertEqual(result["cwd"], str(self.project))
        self.assertEqual(result["inherited"], "preserved")
        self.assertEqual(result["revision"], "1")
        entry = self.store.read(self.sid)["launches"][0]
        self.assertEqual(result["launch"], entry["id"])
        self.assertIsNone(result["project"])
        self.assertIsNone(result["work"])
        self.assertTrue(all(value is None for value in result["runtime"].values()))
        self.assertEqual(entry["exit_code"], 7)
        self.assertEqual(entry["status"], "failed")
        self.assertTrue(entry["ended_at"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_provider_command_pins_revision_with_native_yolo_defaults(self) -> None:
        self.store.revise(
            self.sid, 1, dict(DEFAULT_METHOD, WS01="Test revised work contract"), "Test"
        )
        with patch(
            "counterfoil_session.launch.shutil.which", side_effect=lambda name: f"/bin/{name}"
        ):
            for provider in ("claude", "codex"):
                command = provider_command(
                    provider, self.store.read(self.sid), "unique-marker", []
                )
                text = " ".join(command)
                self.assertIn("method revision 2", text)
                self.assertIn("Test revised work contract", text)
                self.assertIn("Counterfoil attachment unique-marker.", text)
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
        with patch(
            "counterfoil_session.cli.shutil.which", side_effect=lambda name: f"/bin/{name}"
        ):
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
                "content": [{"type": "input_text", "text": "Counterfoil attachment unique."}],
            },
        }
        path.write_text(json.dumps(meta) + "\n" + json.dumps(prompt) + "\n")
        with patch("counterfoil_session.launch.Path.home", return_value=home):
            self.assertEqual(
                matching_codex_log(self.project, "Counterfoil attachment unique.", 0), path
            )
            self.assertIsNone(matching_codex_log(self.project, "different", 0))
            self.assertIsNone(
                matching_codex_log(self.root, "Counterfoil attachment unique.", 0)
            )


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
        fields = {"X-Counterfoil-Token": self.server.counterfoil_token} if auth else {}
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
