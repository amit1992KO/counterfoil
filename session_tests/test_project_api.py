from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from astra_session.app import make_server
from astra_session.project import initialize, project_context
from astra_session.store import Store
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


if __name__ == "__main__":
    unittest.main()
