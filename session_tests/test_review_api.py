"""Authenticated real-loopback review API and inspector version transitions."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from astra_session import __version__, assessment, cli, handoff
from astra_session.app import make_server
from astra_session.project import initialize
from astra_session.store import Store, atomic_json
from session_tests import test_session as api_fixtures

FIXTURE = Path(__file__).parent / "fixtures/assessment/structural.json"


class ReviewAPITests(unittest.TestCase):
    request = api_fixtures.APITests.request

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "documents/nested").mkdir(parents=True)
        owners = self.project / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "astra-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "documents/nested"}},
                }
            )
        )
        initialize(self.project, owners=owners)
        self.owner = self.project / "documents/nested/work.astra.json"
        self.owner.write_bytes(FIXTURE.read_bytes())
        self.ref = "file:documents/nested/work.astra.json"
        self.store = Store(self.root / "state")
        self.sid = self.store.project_session(self.project)["id"]
        self.pid = self.store.for_launch(self.sid)["project_id"]
        self.start_server()

    def start_server(self) -> None:
        self.server = make_server(self.store, self.sid)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def payload(self, **overrides: object) -> dict:
        return {
            "project_id": self.pid,
            "work_ref": self.ref,
            "persist": True,
            "input_file": None,
            **overrides,
        }

    def review(self, receipt: dict, **overrides: object) -> dict:
        return {
            "project_id": self.pid,
            "work_ref": self.ref,
            "assessment_id": receipt["id"],
            "expected_digest": receipt["digest"],
            "verdict": "accepted-with-gaps",
            "reviewer": "Local fixture reviewer",
            "rationale": "Continue only inside the named structural fixture limits.",
            **overrides,
        }

    def path(self, route: str, **kwargs: str) -> str:
        return route + "?" + urlencode({"work_ref": self.ref, **kwargs})

    def test_every_new_route_checks_auth_origin_and_host(self) -> None:
        self.assertEqual(self.request("/api/health")[1]["app_version"], __version__)
        routes = [
            ("/api/works", None),
            (self.path("/api/work"), None),
            (self.path("/api/assessments"), None),
            (self.path("/api/assessment", assessment_id="assessment:" + "0" * 32), None),
            ("/api/check", self.payload()),
            ("/api/review", {}),
            ("/api/handoff/preview", {}),
        ]
        for route, payload in routes:
            with self.subTest(route=route):
                self.assertEqual(self.request(route, payload, auth=False)[0], 401)
                self.assertEqual(
                    self.request(route, payload, headers={"Origin": "https://evil.test"})[0],
                    403,
                )
                self.assertEqual(
                    self.request(route, payload, headers={"Host": "evil.test"})[0], 403
                )
        self.assertEqual(assessment.assessment_history(self.project, self.ref), [])

    def test_reads_never_assess_persist_or_reassign_launch(self) -> None:
        other = self.project / "documents/nested/other.astra.json"
        other.write_text('{"title":"Other work"}')
        self.store.select_work(self.sid, self.ref, lane="launch-lane", worker="launch-worker")
        before = self.store.read(self.sid)
        with patch("astra_session.app.assessment.assess", wraps=assessment.assess) as check:
            status, index = self.request("/api/works")
            self.assertEqual(status, 200)
            self.assertEqual(len(index["works"]), 2)
            self.assertEqual(index["assignment"]["work_ref"], self.ref)
            status, detail = self.request(
                "/api/work?" + urlencode({"work_ref": "file:documents/nested/other.astra.json"})
            )
            self.assertEqual(status, 200)
            self.assertEqual(detail["history"], [])
            self.assertTrue(detail["snapshot"]["source_versions"])
            self.assertEqual(self.request(self.path("/api/assessments"))[1]["history"], [])
            check.assert_not_called()
        self.assertEqual(self.store.read(self.sid), before)
        state = self.request("/api/state")[1]
        self.assertEqual(state["session"]["work_ref"], self.ref)
        self.assertEqual(state["session"]["worker_ref"], "launch-worker")

    def test_mixed_owner_listing_exposes_coverage_and_keeps_supported_work(self) -> None:
        (self.owner.parent / "metadata.json").write_text('{"calendar":[1,2]}')
        status, listing = self.request("/api/works")
        self.assertEqual(status, 200)
        self.assertEqual([row["work_ref"] for row in listing["works"]], [self.ref])
        self.assertEqual(listing["coverage"]["status"], "partial")
        self.assertEqual(
            listing["coverage"]["omitted"][0]["path"], "documents/nested/metadata.json"
        )
        self.assertEqual(self.request(self.path("/api/work"))[0], 200)
        self.assertEqual(
            self.request(
                "/api/work?" + urlencode({"work_ref": "file:documents/nested/metadata.json"})
            )[0],
            400,
        )

    def test_check_review_and_preview_call_the_same_engines(self) -> None:
        before = self.owner.read_bytes()
        with patch("astra_session.app.assessment.assess", wraps=assessment.assess) as check:
            status, receipt = self.request("/api/check", self.payload())
            self.assertEqual(status, 200)
            check.assert_called_once_with(
                self.project, self.ref, sources=[], persist=True, input_file=None
            )
        self.assertEqual(
            receipt["findings"],
            assessment.read_assessment(self.project, receipt["id"])["findings"],
        )
        self.assertEqual(len(receipt["workstreams"]), 6)
        self.assertEqual(
            self.request("/api/review", self.review(receipt, verdict="accepted"))[0], 400
        )
        self.assertEqual(
            self.request("/api/review", self.review(receipt, rationale=" "))[0], 400
        )
        self.assertEqual(
            self.request("/api/review", self.review(receipt, reviewer=" "))[0], 400
        )
        with patch(
            "astra_session.app.assessment.review_assessment", wraps=assessment.review_assessment
        ) as review:
            status, decision = self.request("/api/review", self.review(receipt))
            self.assertEqual(status, 200)
            review.assert_called_once()
        self.assertEqual(decision["verdict"], "accepted-with-gaps")
        self.assertTrue(decision["unresolved_findings"])
        self.assertEqual(self.request("/api/review", self.review(receipt))[0], 400)
        with patch(
            "astra_session.app.handoff.preview_handoff", wraps=handoff.preview_handoff
        ) as preview:
            status, value = self.request(
                "/api/handoff/preview",
                {"project_id": self.pid, "work_ref": self.ref, "budget": 256000},
            )
            self.assertEqual(status, 200)
            preview.assert_called_once_with(self.project, self.ref, budget=256000)
        self.assertTrue(value["ready"])
        self.assertEqual(value["packet"]["review"]["id"], decision["id"])
        self.assertIn("omissions", value["packet"])
        self.assertEqual(self.owner.read_bytes(), before)

    def test_wrong_digest_stale_sources_and_wrong_work_refuse_review(self) -> None:
        receipt = self.request("/api/check", self.payload())[1]
        self.assertEqual(
            self.request("/api/review", self.review(receipt, expected_digest="0" * 64))[0], 409
        )
        other = self.project / "documents/nested/other.astra.json"
        other.write_text('{"title":"Other work"}')
        self.assertEqual(
            self.request(
                "/api/review",
                self.review(receipt, work_ref="file:documents/nested/other.astra.json"),
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                self.path("/api/assessment", assessment_id=receipt["id"]) + "&extra=1"
            )[0],
            400,
        )
        owner = json.loads(self.owner.read_text())
        owner["title"] = "Changed owner evidence"
        self.owner.write_text(json.dumps(owner))
        status, stale = self.request(self.path("/api/assessment", assessment_id=receipt["id"]))
        self.assertEqual(status, 200)
        self.assertTrue(stale["stale"])
        self.assertTrue(stale["stale_reasons"])
        self.assertEqual(self.request("/api/review", self.review(receipt))[0], 409)
        self.assertIsNone(assessment.read_assessment(self.project, receipt["id"])["review"])

    def test_explicit_unqualified_review_of_clean_structure_is_supported(self) -> None:
        self.owner.write_text(
            json.dumps(
                {
                    "title": "Deliberately narrow structural fixture",
                    "checks": {
                        family: {"not_applicable": True, "reason": "Outside fixture scope"}
                        for family in ("capabilities", "comparisons", "accounting", "learning")
                    },
                    "states": {
                        "artifact_acceptance": {
                            "status": "accepted",
                            "review_ref": "domain-owner-assertion",
                        }
                    },
                }
            )
        )
        status, receipt = self.request("/api/check", self.payload())
        self.assertEqual(status, 200)
        self.assertFalse(
            any(f["severity"] in {"error", "question"} for f in receipt["findings"])
        )
        status, decision = self.request("/api/review", self.review(receipt, verdict="accepted"))
        self.assertEqual(status, 200)
        self.assertEqual(decision["verdict"], "accepted")
        self.assertIn("no external-action permission", decision["authorization"])
        self.assertTrue(receipt["limits"])

    def test_review_module_is_served_with_local_csp(self) -> None:
        request = urllib.request.Request(self.url + "/review.js")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request, timeout=5
        ) as response:
            self.assertEqual(response.status, 200)
            self.assertIn("text/javascript", response.headers["Content-Type"])
            self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
            self.assertIn(b"export function createWorkReview", response.read())

    def test_descriptor_path_provenance_and_current_bindings(self) -> None:
        strict = {"title": "Strict existing work", "owner": "Domain owner"}
        self.owner.write_text(json.dumps(strict))
        descriptor = assessment.assessment_input_template(
            self.project, self.ref, sources=[], checks=json.loads(FIXTURE.read_text())["checks"]
        )
        relative = ".astra/review-inputs/fixture.json"
        path = self.project / relative
        path.parent.mkdir()
        path.write_text(json.dumps(descriptor))
        status, detail = self.request(self.path("/api/work"))
        self.assertEqual(status, 200)
        self.assertEqual(detail["inputs"][0]["path"], relative)
        self.assertIn(self.sid, detail["input_template"]["resume_command"])
        self.assertIn(str(self.store.root), detail["input_template"]["resume_command"])
        self.assertIn("--input-template --json", detail["input_template"]["shell_command"])
        self.assertEqual(detail["history"], [])
        status, checked = self.request("/api/check", self.payload(input_file=relative))
        self.assertEqual(status, 200)
        self.assertEqual(checked["snapshot"]["input_file"], relative)
        self.assertEqual(
            checked["snapshot"]["checks_provenance"], "assessment-input owner assertions"
        )
        self.assertIn(relative, [pin.get("path") for pin in checked["source_versions"]])
        self.assertEqual(json.loads(self.owner.read_text()), strict)
        self.assertEqual(
            self.request("/api/check", self.payload(input_file="/etc/passwd"))[0], 400
        )
        self.assertEqual(
            self.request(
                "/api/check", self.payload(input_file=".astra/review-inputs/../project.json")
            )[0],
            400,
        )
        self.owner.write_text('{"title":"Changed strict owner"}')
        self.assertEqual(self.request("/api/check", self.payload(input_file=relative))[0], 400)
        self.assertEqual(len(assessment.assessment_history(self.project, self.ref)), 1)

    def test_identity_and_mutation_shape_bounds_are_enforced(self) -> None:
        for body in [
            self.payload(project_id="other-project"),
            self.payload(persist="false"),
            self.payload(execute="run"),
            self.payload(input_file={}),
            self.payload(work_ref=""),
            [],
            self.payload(work_ref="x" * 65000),
        ]:
            with self.subTest(body_type=type(body).__name__):
                self.assertEqual(self.request("/api/check", body)[0], 400)
        for budget in [True, 0, 32000001, "100", 1.5]:
            self.assertEqual(
                self.request(
                    "/api/handoff/preview",
                    {"project_id": self.pid, "work_ref": self.ref, "budget": budget},
                )[0],
                400,
            )
        for route in [
            "/api/work",
            self.path("/api/work") + "&work_ref=other",
            "/api/works?execute=1",
            "/api/work?work_ref=" + "x" * 8300,
            "/api/work?work_ref=file%3A..%2Fescape.astra.json",
        ]:
            self.assertEqual(self.request(route)[0], 400)
        self.assertEqual(assessment.assessment_history(self.project, self.ref), [])

    def test_raw_json_duplicate_nonfinite_and_malformed_body_refused(self) -> None:
        for raw in [
            b'{"project_id":"x","project_id":"y"}',
            b'{"budget":NaN}',
            b'"text"',
            b"{",
            b"\xff",
        ]:
            request = urllib.request.Request(
                self.url + "/api/check",
                data=raw,
                headers={
                    "X-Astra-Token": self.server.astra_token,
                    "Content-Type": "application/json",
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    request, timeout=5
                )
            with caught.exception as response:
                self.assertEqual(response.code, 400)
                self.assertIn("error", json.load(response))

    def test_sources_keep_exact_launch_association_and_no_discovery(self) -> None:
        associated = {
            "provider": "codex",
            "path": str(self.root / "bound.jsonl"),
            "work_ref": self.ref,
            "run_id": "bound-run",
        }
        unassigned = {
            "provider": "claude",
            "path": str(self.root / "old.jsonl"),
            "work_ref": None,
        }

        def add(value: dict) -> None:
            value["sources"] = [associated, unassigned]

        self.store.update(self.sid, add)
        # The saved Astra run alias has no receipt/native identity in this fixture.
        # It stays historically linked but cannot assign any native event.
        mapped = {**associated, "launch_id": "bound-run", "provider_session_id": None}
        with patch(
            "astra_session.app.assessment.inspect_work", wraps=assessment.inspect_work
        ) as inspect:
            self.assertEqual(self.request(self.path("/api/work"))[0], 200)
            self.assertEqual(inspect.call_args_list[0].args, (self.project, self.ref))
            self.assertEqual(inspect.call_args_list[0].kwargs, {"sources": [mapped]})
            # History validates the owner separately with discovery explicitly off.
            self.assertEqual(inspect.call_args_list[1].kwargs, {"sources": []})
        with patch("astra_session.app.assessment.assess", wraps=assessment.assess) as assess:
            self.assertEqual(self.request("/api/check", self.payload())[0], 200)
            assess.assert_called_once_with(
                self.project, self.ref, sources=[mapped], persist=True, input_file=None
            )
        self.assertIsNone(self.store.read(self.sid)["work_ref"])
        self.assertEqual(self.store.read(self.sid)["sources"], [associated, unassigned])

    def test_foreign_assessment_and_replaced_project_identity_refused(self) -> None:
        other = self.root / "foreign"
        other.mkdir()
        initialize(other)
        (other / "documents/nested").mkdir(parents=True)
        (other / "documents/nested/work.astra.json").write_bytes(FIXTURE.read_bytes())
        foreign = assessment.assess(other, self.ref, sources=[])
        self.assertEqual(
            self.request(self.path("/api/assessment", assessment_id=foreign["id"]))[0], 400
        )
        manifest = self.project / ".astra/project.json"
        data = json.loads(manifest.read_text())
        data["project_id"] = "replaced-project-id"
        manifest.write_text(json.dumps(data))
        self.assertEqual(self.request("/api/works")[0], 400)
        self.assertEqual(self.request("/api/check", self.payload())[0], 400)

    def test_unadopted_unbound_preview_has_no_project_writes(self) -> None:
        # Replace only this synthetic test server; real projects are never used.
        self.close_server()
        self._cleanups.pop()
        self.project = self.root / "unadopted"
        self.project.mkdir()
        (self.project / "documents/nested").mkdir(parents=True)
        (self.project / "documents/nested/work.astra.json").write_bytes(FIXTURE.read_bytes())
        self.sid = self.store.create(self.project)["id"]
        self.start_server()
        before = {
            str(p.relative_to(self.project)): p.read_bytes()
            for p in self.project.rglob("*")
            if p.is_file()
        }
        status, index = self.request("/api/works")
        self.assertEqual(status, 200)
        self.pid = index["project_id"]
        self.assertFalse(index["adopted"])
        self.assertFalse(index["writable"])
        self.assertEqual(self.request(self.path("/api/work"))[0], 200)
        self.assertEqual(self.request("/api/check", self.payload())[0], 400)
        status, preview = self.request("/api/check", self.payload(persist=False))
        self.assertEqual(status, 200)
        self.assertFalse(preview["persisted"])
        self.assertEqual(self.request("/api/review", self.review(preview))[0], 400)
        after = {
            str(p.relative_to(self.project)): p.read_bytes()
            for p in self.project.rglob("*")
            if p.is_file()
        }
        self.assertEqual(before, after)
        self.assertFalse((self.project / ".astra").exists())
        self.assertEqual(self.request("/api/state")[0], 200)


class InspectorLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        project = self.root / "project"
        project.mkdir()
        self.store = Store(self.root / "state")
        self.sid = self.store.create(project)["id"]

    def old_server(self, version: str | None) -> dict:
        sid = self.sid
        token = "fixture-inspector-token"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def reply(self, data: dict) -> None:
                raw = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.headers.get("X-Astra-Token") != token:
                    self.send_error(401)
                    return
                data = {"session": sid, "status": "ready"}
                if version is not None:
                    data["app_version"] = version
                self.reply(data)

            def do_POST(self) -> None:
                if self.path != "/api/stop" or self.headers.get("X-Astra-Token") != token:
                    self.send_error(403)
                    return
                assert self.rfile.read(int(self.headers["Content-Length"])) == b"{}"
                self.reply({"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

        def run() -> None:
            try:
                server.serve_forever(poll_interval=0.05)
            finally:
                server.server_close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        info = {"port": server.server_address[1], "token": token, "session": self.sid}
        atomic_json(self.store.directory(self.sid) / "server.json", info)
        return info

    def transition(self, version: str | None) -> None:
        old = self.old_server(version)

        # Retain a native-worker receipt verbatim; inspector restart must not
        # signal a PID or touch worker/session records.
        def add(value: dict) -> None:
            value["launches"].append(
                {"id": "fixture-running-native-worker", "pid": os.getpid(), "status": "running"}
            )

        self.store.update(self.sid, add)
        before = copy.deepcopy(self.store.read(self.sid))
        children = []
        real_popen = cli.subprocess.Popen

        def spawn_server(*args: object, **kwargs: object):
            child = real_popen(*args, **kwargs)
            children.append(child)
            return child

        with patch("astra_session.cli.subprocess.Popen", side_effect=spawn_server) as spawn:
            info = cli.ensure_server(self.store, self.sid)
            self.assertEqual(spawn.call_count, 1)
        self.addCleanup(children[0].wait, 5)
        # Reap the real spawned inspector via its authenticated stop path.
        self.addCleanup(cli.stop_inspector, self.store, self.sid)
        self.assertEqual(info["app_version"], __version__)
        self.assertNotEqual(info["token"], old["token"])
        self.assertEqual(self.store.read(self.sid), before)
        with patch("astra_session.cli.subprocess.Popen") as spawn:
            self.assertEqual(cli.ensure_server(self.store, self.sid)["token"], info["token"])
            spawn.assert_not_called()
        cli.stop_inspector(self.store, self.sid)
        self.assertEqual(self.store.read(self.sid), before)

    def test_missing_version_server_is_replaced_without_touching_workers(self) -> None:
        self.transition(None)

    def test_older_version_server_is_replaced_without_touching_workers(self) -> None:
        self.transition("0.2.0")

    def test_legacy_shutdown_contract_remains_supported(self) -> None:
        self.old_server(None)
        cli.stop_inspector(self.store, self.sid)
        self.assertIsNone(cli.server_info(self.store, self.sid))
        self.assertEqual(self.store.read(self.sid)["id"], self.sid)

    def test_newer_unknown_and_wrong_session_servers_are_not_stopped(self) -> None:
        for version in ["99.0.0", "unknown", 42]:
            with (
                patch("astra_session.cli.server_info", return_value={"app_version": version}),
                patch("astra_session.cli._stop_server") as stop,
                patch("astra_session.cli.subprocess.Popen") as spawn,
            ):
                with self.assertRaisesRegex(RuntimeError, "newer or unknown"):
                    cli.ensure_server(self.store, self.sid)
                stop.assert_not_called()
                spawn.assert_not_called()
        self.old_server(None)
        wrong_sid = self.store.create(self.root / "project")["id"]
        info = json.loads((self.store.directory(self.sid) / "server.json").read_text())
        atomic_json(self.store.directory(wrong_sid) / "server.json", info)
        self.assertIsNone(cli.server_info(self.store, wrong_sid))

    def test_failed_old_shutdown_never_spawns_a_replacement(self) -> None:
        with (
            patch("astra_session.cli.server_info", return_value={"app_version": None}),
            patch("astra_session.cli._stop_server", side_effect=RuntimeError("not confirmed")),
            patch("astra_session.cli.subprocess.Popen") as spawn,
        ):
            with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                cli.ensure_server(self.store, self.sid)
            spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
