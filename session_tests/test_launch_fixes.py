"""Targeted launch, orphaned-worker and authenticated inspector-stop regressions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.app import Inspector, make_server
from counterfoil_session.launch import (
    ProcessProbe,
    launch,
    matching_codex_log,
    observed_launch,
    process_probe,
    provider_command,
)
from counterfoil_session.project import initialize
from counterfoil_session.store import Store


class LaunchFixTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.store = Store(self.root / "state")
        self.session = self.store.create(self.project)

    def test_codex_config_overrides_forward_but_claude_continue_rejects(self) -> None:
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/provider"):
            for args in (
                ["-c", 'model_reasoning_effort="high"'],
                ["--config", "x=1"],
                ["-c=x=1"],
            ):
                command = provider_command("codex", self.session, "marker", args)
                self.assertEqual(command[2:-1], args)
                self.assertEqual(command[1], "--dangerously-bypass-approvals-and-sandbox")
                self.assertIn("Counterfoil attachment marker.", command[-1])
            for arg in ("-c", "--continue", "--continue=true"):
                with self.subTest(arg=arg), self.assertRaisesRegex(ValueError, "new worker"):
                    provider_command("claude", self.session, "marker", [arg])

    def test_session_identity_flags_reject_equals_bypass(self) -> None:
        with patch("counterfoil_session.launch.shutil.which", return_value="/native/provider"):
            for provider in ("claude", "codex"):
                for args in (
                    ["--resume", "old"],
                    ["--resume=old"],
                    ["--session-id", "old"],
                    ["--session-id=old"],
                    ["-r", "old"],
                    ["resume", "old"],
                ):
                    with (
                        self.subTest(provider=provider, args=args),
                        self.assertRaises(ValueError),
                    ):
                        provider_command(provider, self.session, "marker", args)

    def test_launch_snapshot_measures_its_immutable_rendered_prompt(self) -> None:
        initialize(self.project)
        session = self.store.create(self.project, project_bound=True)
        with patch(
            "counterfoil_session.launch.provider_command",
            return_value=[sys.executable, "-c", "pass"],
        ):
            self.assertEqual(launch(self.store, session["id"], "codex"), 0)

        receipt = self.store.read(session["id"])["launches"][0]
        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text(encoding="utf-8"))
        self.assertEqual(
            snapshot["context_budget"]["prompt"]["utf8_bytes"],
            len(snapshot["prompt"].encode("utf-8")),
        )
        self.assertEqual(receipt["context_budget_digest"], snapshot["context_budget_digest"])
        self.assertEqual(receipt["context_budget_status"], "not-evaluated")

    def test_unbound_session_keeps_session_only_budget_after_project_adoption(self) -> None:
        with patch(
            "counterfoil_session.launch.provider_command",
            return_value=[sys.executable, "-c", "pass"],
        ):
            self.assertEqual(launch(self.store, self.session["id"], "codex"), 0)
            initialize(self.project)
            self.assertEqual(launch(self.store, self.session["id"], "codex"), 0)

        receipt = self.store.read(self.session["id"])["launches"][-1]
        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text(encoding="utf-8"))
        self.assertIsNone(snapshot["context_budget"]["session"]["project_id"])
        self.assertEqual(snapshot["context_budget"]["sources"], [])

    def test_project_bound_launch_keeps_pending_setup_refusal(self) -> None:
        initialize(self.project)
        session = self.store.create(self.project, project_bound=True)
        (self.project / ".counterfoil/state/.setup-apply.json").write_text("{}")

        with self.assertRaisesRegex(ValueError, "setup apply"):
            launch(self.store, session["id"], "codex")

    def test_unbound_launch_keeps_pending_setup_refusal_after_adoption(self) -> None:
        initialize(self.project)
        (self.project / ".counterfoil/state/.setup-apply.json").write_text("{}")

        with (
            patch(
                "counterfoil_session.launch.provider_command",
                side_effect=AssertionError(
                    "pending setup must refuse before provider preparation"
                ),
            ),
            self.assertRaisesRegex(ValueError, "setup apply"),
        ):
            launch(self.store, self.session["id"], "codex")

    def test_pending_setup_refuses_before_legacy_inventory_fallback(self) -> None:
        pending = self.project / ".counterfoil/state/.setup-apply.json"
        pending.parent.mkdir(parents=True)
        pending.write_text("{}")
        legacy = dict(self.session, method_source="project", project_id="legacy-project")
        self.store.update(self.session["id"], lambda _: legacy)

        with (
            patch(
                "counterfoil_session.launch.provider_command",
                side_effect=AssertionError(
                    "pending setup must refuse before provider preparation"
                ),
            ),
            self.assertRaisesRegex(ValueError, "setup apply"),
        ):
            launch(self.store, self.session["id"], "codex")

    def test_codex_log_uses_child_environment_and_requires_exact_launch(self) -> None:
        folder = self.root / "codex-home" / "sessions" / datetime.now(UTC).strftime("%Y/%m/%d")
        folder.mkdir(parents=True)
        path = folder / "rollout-fixture.jsonl"
        meta = {"type": "session_meta", "payload": {"cwd": str(self.project)}}
        user = {
            "type": "response_item",
            "payload": {
                "role": "user",
                "content": [{"text": "Counterfoil attachment marker."}],
            },
        }
        path.write_text(json.dumps(meta) + "\n" + json.dumps(user) + "\n")
        environment = {"CODEX_HOME": str(self.root / "codex-home")}
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "wrong-home")}):
            self.assertEqual(
                matching_codex_log(
                    self.project, "Counterfoil attachment marker.", 0, environment
                ),
                path,
            )
            self.assertIsNone(matching_codex_log(self.project, "unrelated", 0, environment))
            self.assertIsNone(matching_codex_log(self.root, "marker", 0, environment))
        with patch.dict(os.environ, environment):
            self.assertEqual(matching_codex_log(self.project, "marker", 0), path)
        relative = {"CODEX_HOME": "../codex-home"}
        self.assertEqual(
            matching_codex_log(self.project, "marker", 0, relative).resolve(), path
        )
        self.assertIsNone(
            matching_codex_log(self.project, "marker", time.time() + 60, environment)
        )

    def test_live_probe_has_stable_kernel_start_identity_without_arguments(self) -> None:
        if sys.platform != "darwin" and not sys.platform.startswith("linux"):
            self.skipTest("Kernel start identity supported on macOS and Linux")
        with patch(
            "counterfoil_session.launch.subprocess.run", side_effect=AssertionError("No ps")
        ):
            first = process_probe(os.getpid())
            second = process_probe(os.getpid())
        self.assertEqual(first.state, "present")
        self.assertTrue(first.fingerprint)
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(process_probe(-1).state, "unknown")

    def test_pid_reuse_legacy_and_unavailable_probes_never_claim_running(self) -> None:
        receipt = {
            "status": "running",
            "pid": 123,
            "process_fingerprint": "original-start",
            "ended_at": None,
            "exit_code": None,
        }
        for probe, expected_status in (
            (ProcessProbe("present", "different-start"), "not-running"),
            (ProcessProbe("unknown", reason="Unavailable"), "unknown"),
            (ProcessProbe("not-running"), "not-running"),
            (ProcessProbe("present", "original-start"), "running"),
        ):
            with (
                self.subTest(probe=probe),
                patch("counterfoil_session.launch.process_probe", return_value=probe),
            ):
                result = observed_launch(receipt)
                self.assertEqual(result["status"], expected_status)
                self.assertEqual(result["recorded_status"], "running")
                self.assertEqual(result["recorded"], receipt)
                self.assertIsNone(result["exit_code"])
                self.assertIsNone(result["ended_at"])
        with patch(
            "counterfoil_session.launch.process_probe",
            return_value=ProcessProbe("present", "new"),
        ):
            legacy = observed_launch(dict(receipt, process_fingerprint=None))
        self.assertEqual(legacy["status"], "unknown")
        self.assertEqual(receipt["status"], "running")

    def test_recorded_exit_is_preserved_without_probe(self) -> None:
        receipt = {"status": "failed", "pid": 123, "exit_code": 7, "ended_at": "recorded-time"}
        with patch(
            "counterfoil_session.launch.process_probe", side_effect=AssertionError("History")
        ):
            result = observed_launch(receipt)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(result["ended_at"], "recorded-time")

    def test_launcher_loss_reconciles_live_then_exited_fixture_without_rewriting_receipt(
        self,
    ) -> None:
        if sys.platform != "darwin" and not sys.platform.startswith("linux"):
            self.skipTest("Kernel start identity supported on macOS and Linux")
        gate = self.root / "finish"
        worker = self.root / "worker.py"
        worker.write_text(
            "import time\nfrom pathlib import Path\n"
            "deadline = time.monotonic() + 10\n"
            f"while not Path({str(gate)!r}).exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
        )
        helper = self.root / "launcher.py"
        package_root = Path(__file__).resolve().parents[1]
        helper.write_text(
            "import sys\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
            f"sys.path.insert(0, {str(package_root)!r})\n"
            "from counterfoil_session.launch import launch\n"
            "from counterfoil_session.store import Store\n"
            "with patch('counterfoil_session.launch.provider_command', "
            f"return_value=[sys.executable, {str(worker)!r}]):\n"
            f"    launch(Store(Path({str(self.store.root)!r})), "
            f"{self.session['id']!r}, 'claude')\n"
        )
        helper_process = subprocess.Popen(
            [sys.executable, str(helper)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            deadline = time.monotonic() + 5
            receipt = None
            while time.monotonic() < deadline:
                entries = self.store.read(self.session["id"])["launches"]
                if entries and entries[0]["status"] == "running":
                    receipt = entries[0]
                    break
                time.sleep(0.02)
            self.assertIsNotNone(receipt, "Fixture launcher did not record running")
            self.assertTrue(receipt["process_fingerprint"])
            helper_process.terminate()
            helper_process.wait(timeout=3)
            live = observed_launch(receipt)
            self.assertEqual(live["status"], "running")
            self.assertEqual(live["launcher_observation"]["state"], "not-running")
            gate.touch()
            deadline = time.monotonic() + 5
            while (
                time.monotonic() < deadline and observed_launch(receipt)["status"] == "running"
            ):
                time.sleep(0.02)
            with patch("counterfoil_session.observer.snapshot", return_value={"sources": []}):
                state = Inspector(self.store, self.session["id"]).state()
            result = state["launches"][0]
            self.assertEqual(result["status"], "not-running")
            self.assertEqual(result["recorded_status"], "running")
            self.assertEqual(result["recorded"], receipt)
            self.assertIsNone(result["exit_code"])
            self.assertIsNone(result["ended_at"])
            self.assertEqual(self.store.read(self.session["id"])["launches"][0], receipt)
            self.assertEqual(list(self.project.iterdir()), [])
        finally:
            gate.touch()
            if helper_process.poll() is None:
                helper_process.terminate()
            helper_process.wait(timeout=3)


class InspectorStopTests(unittest.TestCase):
    def test_stop_is_authenticated_bounded_and_leaves_workers_and_session_intact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "state")
            session = store.create(project)
            server = make_server(store, session["id"])
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_address[1]}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def post(payload: object, **headers: str) -> tuple[int, dict]:
                fields = {
                    "Content-Type": "application/json",
                    "X-Counterfoil-Token": server.counterfoil_token,
                }
                fields.update(headers)
                request = urllib.request.Request(
                    url + "/api/stop", data=json.dumps(payload).encode(), headers=fields
                )
                try:
                    with opener.open(request, timeout=3) as response:
                        return response.status, json.load(response)
                except urllib.error.HTTPError as exc:
                    with exc:
                        return exc.code, json.load(exc)

            worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
            try:
                self.assertEqual(post({}, **{"X-Counterfoil-Token": "invalid"})[0], 401)
                self.assertEqual(post({}, Origin="https://example.test")[0], 403)
                self.assertEqual(post({}, Host="invalid.test")[0], 403)
                for payload in ({"pid": worker.pid}, [], None):
                    self.assertEqual(post(payload)[0], 400)
                self.assertTrue(thread.is_alive())
                self.assertEqual(post({}), (200, {"status": "stopping"}))
                thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertIsNone(worker.poll())
                self.assertEqual(store.read(session["id"]), session)
                self.assertEqual(list(project.iterdir()), [])
                server.server_close()
                replacement = make_server(store, session["id"])
                replacement.server_close()
            finally:
                if thread.is_alive():
                    server.shutdown()
                    thread.join(3)
                server.server_close()
                worker.terminate()
                worker.wait(timeout=3)


if __name__ == "__main__":
    unittest.main()
