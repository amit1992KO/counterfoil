from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode

from counterfoil_session.app import make_server
from counterfoil_session.project import initialize
from counterfoil_session.runtime_contracts import RuntimeAddress
from counterfoil_session.runtime_facade import FacadeResponse, RuntimeAuthContext
from counterfoil_session.store import Store
from session_tests import test_session as api_fixtures


class FakeRuntimeFacade:
    def __init__(self, auth: RuntimeAuthContext, *, mutation: bool) -> None:
        self.auth = auth
        self.mutation = mutation
        self.calls: list[tuple[str, object]] = []

    def address(self, runtime_id: str) -> RuntimeAddress:
        return RuntimeAddress(self.auth.project_id, self.auth.replica_id, runtime_id)

    def _reply(
        self, operation: str, request: object, body: dict[str, object], *, status: int = 200
    ) -> FacadeResponse:
        self.calls.append((operation, request))
        return FacadeResponse.create(
            operation,
            {
                "project_id": self.auth.project_id,
                "replica_id": self.auth.replica_id,
                **body,
            },
            mutation=self.mutation,
            status_code=status,
        )

    def entity_children(self, request: object) -> FacadeResponse:
        return self._reply(
            "entity-children",
            request,
            {
                "schema": "counterfoil-runtime-page-v1",
                "items": [],
                "next_cursor": None,
                "complete": True,
            },
        )

    def runtime_status(self, request: object) -> FacadeResponse:
        return self._reply(
            "runtime-status",
            request,
            {"schema": "counterfoil-runtime-detail-v1", "active": False},
        )

    def message_page(self, request: object) -> FacadeResponse:
        return self._reply(
            "message-page",
            request,
            {
                "schema": "counterfoil-runtime-message-page-v1",
                "items": [],
                "next_cursor": None,
                "complete": True,
            },
        )

    def projection_retrieve(self, request: object) -> FacadeResponse:
        return self._reply(
            "projection-retrieve",
            request,
            {
                "schema": "counterfoil-runtime-projection-page-v1",
                "items": [],
                "next_cursor": None,
                "complete": True,
            },
        )

    def message_enqueue(self, request: object) -> FacadeResponse:
        return self._reply(
            "message-enqueue",
            request,
            {"schema": "counterfoil-runtime-message-receipt-v1", "state": "pending"},
            status=201,
        )

    def invocation_focus(self, request: object) -> FacadeResponse:
        return self._reply(
            "invocation-focus",
            request,
            {
                "schema": "counterfoil-runtime-invocation-receipt-v1",
                "state": "terminal-opened",
                "provider_started": False,
            },
            status=201,
        )


class RuntimeAPITests(unittest.TestCase):
    request = api_fixtures.APITests.request

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        manifest = initialize(self.project)
        self.store = Store(root / "state")
        self.sid = self.store.project_session(self.project)["id"]
        self.auth = RuntimeAuthContext(
            self.project,
            manifest["project_id"],
            "replica-1",
            self.sid,
            "inspector",
        )
        self.read_facade = FakeRuntimeFacade(self.auth, mutation=False)
        self.mutation_facade = FakeRuntimeFacade(self.auth, mutation=True)
        self.factory_calls: list[bool] = []

        def factory(mutation: bool):
            self.factory_calls.append(mutation)
            return self.mutation_facade if mutation else self.read_facade

        self.server = make_server(
            self.store,
            self.sid,
            runtime_facade_factory=factory,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def message(self, **overrides: object) -> dict[str, object]:
        return {
            "schema": "counterfoil-runtime-message-request-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "invocation_id": "invocation-1",
            "target_runtime_id": "runtime-child",
            "target_entity_id": "entity-1",
            "message_id": "message-1",
            "retry_key": "retry-1",
            "kind": "query",
            "payload": {},
            "related_work_refs": [],
            "related_record_refs": [],
            "source_revision": None,
            "expected_target_revision": None,
            "response_to_message_id": None,
            **overrides,
        }

    def test_runtime_gets_require_auth_and_use_only_read_facade(self) -> None:
        self.store.update(
            self.sid,
            lambda value: value.update(
                work_ref="work-1", lane_ref="lane-1", worker_ref="worker-1"
            ),
        )
        before = self.store.read(self.sid)
        routes = (
            "/api/runtimes?" + urlencode({"parent_runtime_id": "runtime-root"}),
            "/api/runtime?" + urlencode({"runtime_id": "runtime-child"}),
            "/api/messages?" + urlencode({"runtime_id": "runtime-child"}),
            "/api/projection?"
            + urlencode(
                {
                    "invocation_id": "invocation-1",
                    "projection_id": "projection-1",
                    "expected_digest": "a" * 64,
                }
            ),
        )
        for route in routes:
            with self.subTest(route=route):
                self.assertEqual(self.request(route, auth=False)[0], 401)
                self.assertEqual(self.request(route)[0], 200)
        self.assertEqual(self.factory_calls, [False, False, False, False])
        self.assertEqual(self.mutation_facade.calls, [])
        self.assertEqual(self.store.read(self.sid), before)

    def test_runtime_queries_are_strict_and_bounded_before_service_use(self) -> None:
        routes = (
            "/api/runtimes?parent_runtime_id=runtime-root&limit=0",
            "/api/runtimes?parent_runtime_id=runtime-root&limit=101",
            "/api/runtimes?parent_runtime_id=runtime-root&limit=1&limit=2",
            "/api/runtimes?parent_runtime_id=runtime-root&extra=1",
            "/api/runtime?runtime_id=",
            "/api/runtime?runtime_id=runtime%ZZ",
        )
        for route in routes:
            with self.subTest(route=route):
                status, body = self.request(route)
                self.assertEqual(status, 400)
                self.assertEqual(body["code"], "invalid-request")
        self.assertEqual(self.read_facade.calls, [])

    def test_message_and_focus_posts_use_only_explicit_mutation_facade(self) -> None:
        status, receipt = self.request("/api/message", self.message())
        self.assertEqual(status, 201)
        self.assertEqual(receipt["state"], "pending")
        edit = self.message(message_id="message-2", retry_key="retry-2", kind="edit-request")
        self.assertEqual(self.request("/api/edit-request", edit)[0], 201)
        focus = {
            "schema": "counterfoil-runtime-focus-request-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "invocation_id": "invocation-1",
            "target_runtime_id": "runtime-child",
            "target_entity_id": "entity-1",
            "expected_revision": 0,
            "retry_key": "focus-retry-1",
        }
        status, result = self.request("/api/runtime/focus", focus)
        self.assertEqual(status, 201)
        self.assertFalse(result["provider_started"])
        self.assertEqual(self.factory_calls, [True, True, True])
        self.assertEqual(self.read_facade.calls, [])

    def test_runtime_posts_reject_extra_authority_and_wrong_route_kind(self) -> None:
        self.assertEqual(
            self.request("/api/message", self.message(provider_argv=["codex"]))[0], 400
        )
        self.assertEqual(self.request("/api/edit-request", self.message(kind="query"))[0], 400)
        self.assertEqual(self.mutation_facade.calls, [])


if __name__ == "__main__":
    unittest.main()
