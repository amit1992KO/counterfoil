from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from counterfoil_session.app import make_server
from counterfoil_session.project import initialize, project_context
from counterfoil_session.store import Store
from counterfoil_session.workspace_status import workspace_status
from session_tests import test_session as api_fixtures


class ProjectAPITests(unittest.TestCase):
    request = api_fixtures.APITests.request

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        initialize(self.project)
        self.store = Store(root / "state")
        self.sid = self.store.project_session(self.project)["id"]
        self.server = make_server(self.store, self.sid)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def scoped_path(self, route: str, **overrides: str) -> str:
        if not (self.project / ".git").exists():
            subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        project_id = self.store.read(self.sid)["project_id"]
        key = asdict(workspace_status(self.store.root, self.project).project(project_id).key)
        fields = {name: value for name, value in key.items() if value is not None}
        fields.update(overrides)
        return route + "?" + urlencode(fields)

    def snapshot(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.project)): path.read_bytes()
            for path in self.project.rglob("*")
            if path.is_file() and not path.is_symlink()
        }

    def test_editor_saves_project_draft_without_applying_policy(self) -> None:
        before = project_context(self.project)
        desired = dict(before["method"], WS02="Check which alternatives the control separates.")
        payload = {
            "expected_revision": 1,
            "method": desired,
            "reason": "Observed control defect",
        }
        self.assertEqual(self.request("/api/revision", payload, auth=False)[0], 401)
        status, saved = self.request("/api/revision", payload)
        self.assertEqual(status, 200)
        self.assertTrue(saved["draft"])
        self.assertIn("--session", saved["apply_command"])
        self.assertEqual(project_context(self.project), before)
        self.assertEqual(self.store.for_launch(self.sid)["method"], before["method"])
        status, state = self.request("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["session"]["method_source"], "project")
        self.assertTrue(state["session"]["has_method_draft"])
        self.assertEqual(state["session"]["method"], before["method"])
        self.assertEqual(self.request("/api/revision", payload)[0], 409)

    def test_scoped_workspace_project_and_loadout_reads_are_versioned_and_read_only(
        self,
    ) -> None:
        paths = {
            name: self.scoped_path(f"/api/{name}")
            for name in ("workspace", "project", "loadouts")
        }
        paths["loadout"] = self.scoped_path("/api/loadout", loadout_id="default")
        before = self.snapshot()
        saved = self.store.read(self.sid)
        with (
            patch.object(self.store, "update", side_effect=AssertionError("session write")),
            patch.object(
                self.store, "select_work", side_effect=AssertionError("work selection")
            ),
        ):
            responses = {name: self.request(path) for name, path in paths.items()}
        self.assertEqual(
            {name: status for name, (status, _) in responses.items()},
            {
                "workspace": 200,
                "project": 200,
                "loadouts": 200,
                "loadout": 200,
            },
        )
        workspace = responses["workspace"][1]
        self.assertEqual(workspace["schema"], "counterfoil-workspace-view-v1")
        self.assertEqual(len(workspace["result"]["repositories"]), 1)
        self.assertEqual(len(workspace["result"]["repositories"][0]["projects"]), 1)
        self.assertEqual(
            workspace["result"]["repositories"][0]["projects"][0]["key"]["project_id"],
            saved["project_id"],
        )
        project = responses["project"][1]
        self.assertEqual(project["schema"], "counterfoil-project-detail-v1")
        self.assertEqual(project["project"]["key"]["project_id"], saved["project_id"])
        self.assertEqual(project["declaration"]["kind"], "main")
        loadouts = responses["loadouts"][1]
        self.assertEqual(loadouts["schema"], "counterfoil-loadout-list-v1")
        self.assertEqual(loadouts["result"]["default_loadout_id"], "default")
        self.assertEqual(
            loadouts["result"]["loadouts"],
            [{"loadout_id": "default", "revision": None, "virtual": True}],
        )
        resolution = responses["loadout"][1]
        self.assertEqual(resolution["schema"], "counterfoil-loadout-resolution-v1")
        self.assertEqual(resolution["result"]["project_id"], saved["project_id"])
        self.assertNotIn("supplied_text", json.dumps(resolution))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.read(self.sid), saved)

    def test_scoped_reads_require_auth_and_exact_project_key_before_owner_reads(self) -> None:
        path = self.scoped_path("/api/workspace")
        for route in ("workspace", "project", "loadouts", "loadout"):
            scoped = self.scoped_path(
                f"/api/{route}", **({"loadout_id": "default"} if route == "loadout" else {})
            )
            with self.subTest(route=route):
                self.assertEqual(self.request(scoped, auth=False)[0], 401)
                self.assertEqual(self.request(scoped, headers={"Host": "evil.test"})[0], 403)
                self.assertEqual(
                    self.request(scoped, headers={"Origin": "https://evil.test"})[0],
                    403,
                )
        for bad in (
            "/api/workspace",
            path + "&unknown=1",
            path + "&project_id=other",
            path.replace("project_id=", "project_id=other-", 1),
            path.replace("repository_id=", "repository_id=other-", 1),
            path.replace("checkout_id=", "checkout_id=other-", 1),
            path + "&replica_id=other",
            path + "&padding=" + "x" * 8200,
            path + "&bad=%GG",
        ):
            with self.subTest(bad=bad[:100]):
                self.assertEqual(self.request(bad)[0], 400)

    def test_corrupt_sibling_project_is_not_disclosed_or_promoted(self) -> None:
        other = self.project / ".counterfoil/projects/other-secret"
        other.mkdir(parents=True)
        (other / "project.json").write_text('{"display_name":"private name",bad')
        path = self.scoped_path("/api/workspace")
        status, body = self.request(path)
        self.assertEqual(status, 200)
        serialized = json.dumps(body)
        self.assertNotIn("other-secret", serialized)
        self.assertNotIn("private name", serialized)
        self.assertNotIn("invalid:other-secret", serialized)
        self.assertEqual(len(body["result"]["repositories"][0]["projects"]), 1)

    def test_non_git_project_refuses_scoped_reads_before_status_or_loadout(self) -> None:
        saved = self.store.read(self.sid)
        with patch("counterfoil_session.app.selected_workspace_status") as status_service:
            for route in ("workspace", "project", "loadouts", "loadout"):
                fields = {
                    "project_id": saved["project_id"],
                    "repository_id": "other",
                    "checkout_id": "other",
                }
                if route == "loadout":
                    fields["loadout_id"] = "default"
                with self.subTest(route=route):
                    self.assertEqual(
                        self.request(f"/api/{route}?{urlencode(fields)}"),
                        (400, {"error": "identity-mismatch"}),
                    )
            status_service.assert_not_called()


if __name__ == "__main__":
    unittest.main()
