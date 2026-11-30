"""Authenticated real-loopback review API and inspector version transitions."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from counterfoil_session import __version__, assessment, cli, handoff
from counterfoil_session.app import make_server
from counterfoil_session.project import initialize, primitive_store_for
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.replica import initialize_project_replica
from counterfoil_session.store import Store, atomic_json
from counterfoil_session.workspace_status import workspace_status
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
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "documents/nested"}},
                }
            )
        )
        initialize(self.project, owners=owners)
        self.owner = self.project / "documents/nested/work.counterfoil.json"
        self.owner.write_bytes(FIXTURE.read_bytes())
        self.ref = "file:documents/nested/work.counterfoil.json"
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

    def projection_path(self, **overrides: str) -> str:
        fields = {
            "project_id": self.pid,
            "replica_id": self.projection_ref.replica_id,
            "scope": "work",
            "work_ref": self.ref,
            **overrides,
        }
        return "/api/workstreams?" + urlencode(fields)

    def prepare_projection(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.owner.write_text(
            json.dumps({"title": "Scoped work", "outcome": "A result", "acceptance": ["done"]})
        )
        self.projection_ref = initialize_project_replica(
            resolve_project(self.project), "00000000-0000-4000-8000-000000000031"
        )

    def test_workstream_route_auth_query_identity_and_no_early_adapter_read(self) -> None:
        self.prepare_projection()
        path = self.projection_path()
        self.assertEqual(self.request(path, auth=False)[0], 401)
        self.assertEqual(self.request(path, headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.request(path, headers={"Origin": "https://evil.test"})[0], 403)
        for bad in (
            path + "&work_ref=record:other",
            path + "&unknown=1",
            path + "&limit=0",
            path + "&limit=101",
            path + "&limit=abc",
            path + "&cursor=" + "a" * 8001,
            path + "&ws=WS06",
            path + "&work_session_id=other",
            path + "&cursor=%GG",
            path + "&padding=" + "x" * 8200,
        ):
            with self.subTest(bad=bad[:100]):
                self.assertEqual(self.request(bad)[0], 400)
        with patch("counterfoil_session.app.project_workstreams") as projection:
            for bad in (
                self.projection_path(project_id="other-project"),
                self.projection_path(replica_id="00000000-0000-4000-8000-000000000032"),
                self.projection_path(work_ref="file:other-project/work.json"),
                self.projection_path(cursor="not-a-signed-cursor"),
            ):
                self.assertEqual(self.request(bad)[0], 400)
            projection.assert_not_called()
        saved = self.store.read(self.sid)
        saved["work_session_id"] = "missing-work-session"
        atomic_json(self.store.directory(self.sid) / "session.json", saved)
        with patch("counterfoil_session.app.project_workstreams") as projection:
            self.assertEqual(self.request(path), (400, {"error": "identity-mismatch"}))
            projection.assert_not_called()

    def test_workstream_limit_with_5000_decimal_digits_is_invalid_request(self) -> None:
        self.prepare_projection()
        self.assertEqual(
            self.request(self.projection_path(limit="9" * 5000)),
            (400, {"error": "invalid-request"}),
        )

    def test_workstream_page_is_read_only_scoped_and_cursor_paged(self) -> None:
        self.prepare_projection()
        prior = self.store.read(self.sid)
        with (
            patch.object(self.store, "update", side_effect=AssertionError("session write")),
            patch.object(self.store, "select_work", side_effect=AssertionError("selection")),
        ):
            status, page = self.request(self.projection_path(limit="1"))
        self.assertEqual(status, 200)
        self.assertEqual(page["schema"], "counterfoil-workstream-page-v1")
        self.assertEqual(page["scope"]["scope"], "work")
        self.assertEqual(page["scope"]["work_ref"], self.ref)
        self.assertEqual(page["project_id"], self.pid)
        self.assertEqual(page["replica_id"], self.projection_ref.replica_id)
        self.assertEqual(self.store.read(self.sid), prior)
        self.assertNotIn("source_changes", page)
        self.assertNotIn("sources", page)
        if page["next_cursor"]:
            next_path = self.projection_path(limit="1", cursor=page["next_cursor"])
            status, second = self.request(next_path)
            self.assertEqual(status, 200)
            first_ids = {item["id"] for ws in page["workstreams"] for item in ws["items"]}
            second_ids = {item["id"] for ws in second["workstreams"] for item in ws["items"]}
            self.assertFalse(first_ids & second_ids)
            self.assertEqual(
                self.request(self.projection_path(limit="2", cursor=page["next_cursor"]))[1][
                    "error"
                ],
                "invalid-cursor",
            )

    def test_workstream_read_preserves_security_headers_and_legacy_scope(self) -> None:
        self.prepare_projection()
        request = urllib.request.Request(
            self.url + self.projection_path(),
            headers={"X-Counterfoil-Token": self.server.counterfoil_token},
        )
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request
        ) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
            self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        static = urllib.request.Request(self.url + "/workstream_state.js")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            static
        ) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"export function acceptPage", response.read())
        legacy = self.request("/api/state")[1]
        self.assertEqual(legacy["scope"], "project")
        self.assertEqual(legacy["coverage"]["label"], "legacy-capped")
        self.assertFalse(legacy["coverage"]["total_known"])

    def test_workstream_project_view_and_stale_owner_cursor(self) -> None:
        self.prepare_projection()
        for index in range(3):
            (self.owner.parent / f"other-{index}.json").write_text(
                json.dumps(
                    {
                        "schema": "counterfoil-work-v1",
                        "title": f"Other {index}",
                        "outcome": "Another result",
                        "acceptance": ["done"],
                    }
                )
            )
        project_path = "/api/workstreams?" + urlencode(
            {
                "project_id": self.pid,
                "replica_id": self.projection_ref.replica_id,
                "scope": "project",
                "limit": "1",
            }
        )
        status, page = self.request(project_path)
        self.assertEqual(status, 200)
        self.assertEqual(page["scope"]["scope"], "project")
        self.assertTrue(page["next_cursor"])
        cursor_path = project_path + "&cursor=" + page["next_cursor"]
        self.assertEqual(self.request(cursor_path)[0], 200)
        self.owner.write_text('{"title":"Changed", "outcome":"Changed", "acceptance":["done"]}')
        self.assertEqual(self.request(cursor_path), (409, {"error": "stale-cursor"}))

    def test_unmatched_saved_native_source_is_unattributed_and_never_opened(self) -> None:
        self.prepare_projection()
        secret = self.root / "private-provider.jsonl"
        secret.write_text('{"secret":"SENTINEL_PRIVATE"}\n')
        self.store.update(
            self.sid,
            lambda saved: saved["sources"].append(
                {"provider": "codex", "path": str(secret), "work_ref": self.ref}
            ),
        )
        with patch(
            "counterfoil_session.review_cli.launch_source_binding",
            side_effect=AssertionError("legacy native source opened before preflight"),
        ):
            status, page = self.request(self.projection_path())
        self.assertEqual(status, 200)
        self.assertNotIn("SENTINEL_PRIVATE", json.dumps(page))
        self.assertFalse(any(pin.get("kind") == "native" for pin in page["source_pins"]))
        self.assertTrue(page["unattributed"])
        self.store.update(
            self.sid,
            lambda saved: saved["sources"][0].update(project_id="another-project"),
        )
        with patch("counterfoil_session.app.project_workstreams") as projection:
            self.assertEqual(
                self.request(self.projection_path()),
                (400, {"error": "identity-mismatch"}),
            )
            projection.assert_not_called()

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
        other = self.project / "documents/nested/other.counterfoil.json"
        other.write_text('{"title":"Other work"}')
        self.store.select_work(self.sid, self.ref, lane="launch-lane", worker="launch-worker")
        before = self.store.read(self.sid)
        with patch(
            "counterfoil_session.app.assessment.assess", wraps=assessment.assess
        ) as check:
            status, index = self.request("/api/works")
            self.assertEqual(status, 200)
            self.assertEqual(len(index["works"]), 2)
            self.assertEqual(index["assignment"]["work_ref"], self.ref)
            status, detail = self.request(
                "/api/work?"
                + urlencode({"work_ref": "file:documents/nested/other.counterfoil.json"})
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
        with patch(
            "counterfoil_session.app.assessment.assess", wraps=assessment.assess
        ) as check:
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
            "counterfoil_session.app.assessment.review_assessment",
            wraps=assessment.review_assessment,
        ) as review:
            status, decision = self.request("/api/review", self.review(receipt))
            self.assertEqual(status, 200)
            review.assert_called_once()
        self.assertEqual(decision["verdict"], "accepted-with-gaps")
        self.assertTrue(decision["unresolved_findings"])
        self.assertEqual(self.request("/api/review", self.review(receipt))[0], 400)
        with patch(
            "counterfoil_session.app.handoff.preview_handoff", wraps=handoff.preview_handoff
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
        other = self.project / "documents/nested/other.counterfoil.json"
        other.write_text('{"title":"Other work"}')
        self.assertEqual(
            self.request(
                "/api/review",
                self.review(receipt, work_ref="file:documents/nested/other.counterfoil.json"),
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
        relative = ".counterfoil/review-inputs/fixture.json"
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
                "/api/check",
                self.payload(input_file=".counterfoil/review-inputs/../project.json"),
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
            "/api/work?work_ref=file%3A..%2Fescape.counterfoil.json",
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
                    "X-Counterfoil-Token": self.server.counterfoil_token,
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
        # The saved Counterfoil run alias has no receipt/native identity in this fixture.
        # It stays historically linked but cannot assign any native event.
        mapped = {**associated, "launch_id": "bound-run", "provider_session_id": None}
        with patch(
            "counterfoil_session.app.assessment.inspect_work", wraps=assessment.inspect_work
        ) as inspect:
            self.assertEqual(self.request(self.path("/api/work"))[0], 200)
            self.assertEqual(inspect.call_args_list[0].args, (self.project, self.ref))
            self.assertEqual(inspect.call_args_list[0].kwargs, {"sources": [mapped]})
            # History validates the owner separately with discovery explicitly off.
            self.assertEqual(inspect.call_args_list[1].kwargs, {"sources": []})
        with patch(
            "counterfoil_session.app.assessment.assess", wraps=assessment.assess
        ) as assess:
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
        (other / "documents/nested/work.counterfoil.json").write_bytes(FIXTURE.read_bytes())
        foreign = assessment.assess(other, self.ref, sources=[])
        self.assertEqual(
            self.request(self.path("/api/assessment", assessment_id=foreign["id"]))[0], 400
        )
        manifest = self.project / ".counterfoil/project.json"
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
        (self.project / "documents/nested/work.counterfoil.json").write_bytes(
            FIXTURE.read_bytes()
        )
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
        self.assertFalse((self.project / ".counterfoil").exists())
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
                if self.headers.get("X-Counterfoil-Token") != token:
                    self.send_error(401)
                    return
                data = {"session": sid, "status": "ready"}
                if version is not None:
                    data["app_version"] = version
                self.reply(data)

            def do_POST(self) -> None:
                if self.path != "/api/stop" or self.headers.get("X-Counterfoil-Token") != token:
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

        with patch(
            "counterfoil_session.cli.subprocess.Popen", side_effect=spawn_server
        ) as spawn:
            info = cli.ensure_server(self.store, self.sid)
            self.assertEqual(spawn.call_count, 1)
        self.addCleanup(children[0].wait, 5)
        # Reap the real spawned inspector via its authenticated stop path.
        self.addCleanup(cli.stop_inspector, self.store, self.sid)
        self.assertEqual(info["app_version"], __version__)
        self.assertNotEqual(info["token"], old["token"])
        self.assertEqual(self.store.read(self.sid), before)
        with patch("counterfoil_session.cli.subprocess.Popen") as spawn:
            self.assertEqual(cli.ensure_server(self.store, self.sid)["token"], info["token"])
            spawn.assert_not_called()
        cli.stop_inspector(self.store, self.sid)
        self.assertEqual(self.store.read(self.sid), before)

    def test_inspector_binds_loopback_without_a_reverse_name_lookup(self) -> None:
        with patch("socket.getfqdn", side_effect=AssertionError("reverse lookup")):
            server = make_server(self.store, self.sid)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_name, "127.0.0.1")
        self.assertEqual(server.server_port, server.server_address[1])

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
                patch(
                    "counterfoil_session.cli.server_info", return_value={"app_version": version}
                ),
                patch("counterfoil_session.cli._stop_server") as stop,
                patch("counterfoil_session.cli.subprocess.Popen") as spawn,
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
            patch("counterfoil_session.cli.server_info", return_value={"app_version": None}),
            patch(
                "counterfoil_session.cli._stop_server",
                side_effect=RuntimeError("not confirmed"),
            ),
            patch("counterfoil_session.cli.subprocess.Popen") as spawn,
        ):
            with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                cli.ensure_server(self.store, self.sid)
            spawn.assert_not_called()


class InternalWorkstreamAPITests(unittest.TestCase):
    request = api_fixtures.APITests.request

    def test_main_alpha_beta_scope_and_cursor_do_not_cross_projects(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        repository = root / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        initialize(repository)
        for slug in ("alpha", "beta"):
            (repository / "content" / slug).mkdir(parents=True)
            directory = repository / ".counterfoil/projects" / slug
            directory.mkdir(parents=True)
            (directory / "METHOD.md").write_text(slug)
            (directory / "method.json").write_bytes(
                (repository / ".counterfoil/method.json").read_bytes()
            )
            (directory / "project.json").write_text(
                json.dumps(
                    {
                        "schema": "counterfoil-internal-project-v1",
                        "project_id": f"project-{slug}",
                        "slug": slug,
                        "display_name": slug,
                        "content_scope": [f"content/{slug}"],
                        "method_file": f".counterfoil/projects/{slug}/method.json",
                        "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                        "bindings": {},
                        "context_packages": {},
                        "loadouts": {},
                        "default_loadout_id": None,
                    }
                )
            )
        refs = [
            initialize_project_replica(resolve_project(repository, project_id), replica)
            for project_id, replica in (
                (None, "00000000-0000-4000-8000-000000000041"),
                ("project-alpha", "00000000-0000-4000-8000-000000000042"),
                ("project-beta", "00000000-0000-4000-8000-000000000043"),
            )
        ]
        store = Store(root / "sessions")
        pages = []
        for ref, marker in zip(refs, ("MAIN", "ALPHA", "BETA"), strict=True):
            primitive = primitive_store_for(ref)
            primitive.initialize()
            primitive.put(
                {
                    "id": "same-work",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": f"work-{marker}",
                    "body": {"outcome": marker, "acceptance": ["done"]},
                    "links": [],
                }
            )
            for index in range(3):
                primitive.put(
                    {
                        "id": f"e-{index}",
                        "kind": "evidence",
                        "expected_revision": 0,
                        "write_key": f"e-{marker}-{index}",
                        "body": {
                            "source": marker,
                            "observed_at": "2026-09-24",
                            "version": "1",
                            "work_ref": "record:same-work",
                        },
                        "links": [],
                    }
                )
            session = store.create(ref, project_bound=True)
            server = make_server(store, session["id"])
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def close(current_server=server, current_thread=thread) -> None:
                current_server.shutdown()
                current_server.server_close()
                current_thread.join(2)

            self.addCleanup(close)
            self.server = server
            self.url = f"http://127.0.0.1:{server.server_address[1]}"
            path = "/api/workstreams?" + urlencode(
                {
                    "project_id": ref.project_id,
                    "replica_id": ref.replica_id,
                    "scope": "work",
                    "work_ref": "record:same-work",
                    "limit": "1",
                }
            )
            with patch("counterfoil_session.app.project_workstreams") as projection:
                wrong = path.replace(ref.project_id, "wrong-project")
                self.assertEqual(self.request(wrong), (400, {"error": "identity-mismatch"}))
                projection.assert_not_called()
            scoped_key = asdict(
                workspace_status(store.root, repository).project(ref.project_id).key
            )
            scoped_path = "/api/workspace?" + urlencode(
                {key: value for key, value in scoped_key.items() if value is not None}
            )
            scoped_status, scoped_body = self.request(scoped_path)
            self.assertEqual(scoped_status, 200)
            scoped_rows = scoped_body["result"]["repositories"][0]["projects"]
            self.assertEqual(
                [row["key"]["project_id"] for row in scoped_rows], [ref.project_id]
            )
            if ref.kind == "internal":
                wrong_scope = scoped_path.replace(
                    ref.project_id, "project-beta" if marker == "ALPHA" else "project-alpha"
                )
                self.assertEqual(
                    self.request(wrong_scope), (400, {"error": "identity-mismatch"})
                )
            status, page = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn(marker, json.dumps(page["workstreams"]))
            self.assertTrue(page["next_cursor"])
            pages.append((ref, path, page["next_cursor"]))
        self.assertEqual(
            self.request(pages[2][1] + "&cursor=" + pages[1][2]),
            (400, {"error": "invalid-cursor"}),
        )


if __name__ == "__main__":
    unittest.main()
