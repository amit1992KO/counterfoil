from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import parser as root_parser
from counterfoil_session.project_cli import COMMANDS
from counterfoil_session.project_cli import dispatch as project_dispatch
from counterfoil_session.runtime_cli import (
    LEGACY_RECORDS_NOTICE,
    dispatch,
    read_request_file,
    standalone_parser,
)
from counterfoil_session.runtime_facade import FacadeResponse, RuntimeAuthContext

PROJECT_ID = "project-1"
REPLICA_ID = "replica-1"


class FakeFacade:
    def __init__(self) -> None:
        self.auth = RuntimeAuthContext(
            Path("/project"), PROJECT_ID, REPLICA_ID, "session-1", "local-cli"
        )
        self.calls: list[tuple[str, object]] = []

    def address(self, runtime_id: str):
        from counterfoil_session.runtime_contracts import RuntimeAddress

        return RuntimeAddress(PROJECT_ID, REPLICA_ID, runtime_id)

    def _result(self, operation: str, request: object, *, mutation: bool = False):
        self.calls.append((operation, request))
        return FacadeResponse.create(
            operation,
            {
                "schema": f"counterfoil-{operation}-v1",
                "project_id": PROJECT_ID,
                "replica_id": REPLICA_ID,
                "status": "ok",
                "payload": {"private": "must-not-appear-in-human-output"},
                "prompt": "private projection bytes",
                "items": [],
                "complete": True,
            },
            mutation=mutation,
        )

    def migration_preview(self):
        return self._result("migration-preview", None)

    def migration_apply(self, digest: str):
        return self._result("migration-apply", digest, mutation=True)

    def entity_resolve(self, **kwargs: object):
        return self._result("entity-resolve", kwargs)

    def entity_children(self, request: object):
        return self._result("entity-children", request)

    def entity_register(self, request: object):
        return self._result(
            "entity-register",
            request,
            mutation=bool(request.apply),  # type: ignore[attr-defined]
        )

    def entity_reparent(self, request: object):
        return self._result("entity-reparent", request, mutation=True)

    def entity_tombstone(self, request: object):
        return self._result("entity-tombstone", request, mutation=True)

    def entity_restore(self, request: object):
        return self._result("entity-restore", request, mutation=True)

    def runtime_status(self, request: object):
        return self._result("runtime-status", request)

    def runtime_activate(self, request: object):
        return self._result("runtime-activate", request, mutation=True)

    def runtime_release(self, request: object):
        return self._result("runtime-release", request, mutation=True)

    def runtime_drain(self, limit: int):
        return self._result("runtime-drain", limit, mutation=True)

    def message_page(self, request: object):
        return self._result("message-page", request)

    def message_enqueue(self, request: object):
        return self._result("message-enqueue", request, mutation=True)

    def message_import(self, request: object):
        return self._result("message-import", request, mutation=True)

    def message_status(self, message_id: str):
        return self._result("message-status", message_id)

    def projection_build(self, request: object):
        return self._result("projection-build", request, mutation=True)

    def projection_retrieve(self, request: object):
        return self._result("projection-retrieve", request)

    def projection_why(self, request: object):
        return self._result("projection-why", request)

    def projection_use_gate(self, request: object):
        return self._result("projection-use-gate", request)

    def invocation_prepare(self, request: object):
        return self._result("invocation-prepare", request, mutation=True)

    def invocation_focus(self, request: object):
        return self._result("invocation-focus", request, mutation=True)

    def invocation_status(self, invocation_id: str):
        return self._result("invocation-status", invocation_id)

    def terminal_prepare(self, request: object):
        return self._result("terminal-prepare", request, mutation=True)

    def terminal_status(self, invocation_id: str):
        return self._result("terminal-status", invocation_id)


def run(argv: list[str], facade: FakeFacade) -> tuple[int, str]:
    args = standalone_parser().parse_args(argv)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = dispatch(args, facade)
    return status, output.getvalue()


class RuntimeCliTests(unittest.TestCase):
    def test_project_cli_registers_runtime_groups_and_preserves_migrate(self) -> None:
        parser = root_parser()
        help_text = parser.format_help()
        for group in ("entity", "runtime", "message", "projection", "invocation", "terminal"):
            self.assertIn(group, help_text)
            self.assertIn(group, COMMANDS)
        migration = parser.parse_args(
            ["runtime", "migrate", "--apply", "--expected-digest", "a" * 64]
        )
        self.assertEqual(migration.runtime_action, "migrate")
        self.assertTrue(migration.apply)

    def test_interface_documents_runtime_wire_limits_and_provider_boundary(self) -> None:
        interface = (Path(__file__).parents[1] / "counterfoil_session/INTERFACE.md").read_text()
        for required in (
            "GET /api/runtimes",
            "GET /api/runtime",
            "GET /api/messages",
            "GET /api/projection",
            "POST /api/message",
            "POST /api/edit-request",
            "POST /api/runtime/focus",
            "counterfoil-runtime-message-request-v1",
            "counterfoil-runtime-focus-request-v1",
            "64,000",
            "max_page_size:100",
            "legacy v1 fallback interface",
            "never installs or repairs schema",
            "no runtime TUI route runs a provider",
        ):
            self.assertIn(required, interface)

    def test_project_cli_dispatch_composes_one_bound_facade_for_runtime_action(self) -> None:
        facade = FakeFacade()
        args = root_parser().parse_args(
            ["runtime", "status", "runtime-child", "--project", "/project", "--json"]
        )
        store = object()
        output = io.StringIO()
        with (
            patch(
                "counterfoil_session.runtime_facade.open_project_runtime_facade",
                return_value=facade,
            ) as opened,
            contextlib.redirect_stdout(output),
        ):
            status = project_dispatch(args, store, environment={})  # type: ignore[arg-type]

        self.assertEqual(status, 0)
        opened.assert_called_once_with(
            Path("/project"), mutation=False, session_id="cli", session_root=None
        )
        self.assertEqual(facade.calls[0][0], "runtime-status")

    def test_help_exposes_manual_terminal_surface_and_labels_records_legacy_v1(self) -> None:
        parser = standalone_parser()
        help_text = parser.format_help()
        for group in ("entity", "runtime", "message", "projection", "invocation", "terminal"):
            self.assertIn(group, help_text)
        self.assertIn(LEGACY_RECORDS_NOTICE, help_text)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
            parser.parse_args(["terminal", "prepare", "--help"])
        self.assertIn("--file", output.getvalue())

    def test_help_has_no_provider_execution_route(self) -> None:
        help_text = standalone_parser().format_help()
        self.assertNotIn("run-provider", help_text)
        self.assertIn("manual provider", help_text)

    def test_runtime_migration_preview_and_apply_keep_digest_gate(self) -> None:
        facade = FakeFacade()
        status, output = run(["runtime", "migrate", "--json"], facade)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["schema"], "counterfoil-migration-preview-v1")
        self.assertEqual(facade.calls[0], ("migration-preview", None))

        with self.assertRaises(ValueError):
            run(["runtime", "migrate", "--apply", "--json"], facade)
        with self.assertRaises(ValueError):
            run(
                ["runtime", "migrate", "--expected-digest", "a" * 64, "--json"],
                facade,
            )
        run(
            [
                "runtime",
                "migrate",
                "--apply",
                "--expected-digest",
                "a" * 64,
                "--json",
            ],
            facade,
        )
        self.assertEqual(facade.calls[-1], ("migration-apply", "a" * 64))

    def test_entity_children_routes_exact_bound_address_cursor_and_limit(self) -> None:
        facade = FakeFacade()

        status, output = run(
            [
                "entity",
                "children",
                "--parent",
                "runtime-root",
                "--cursor",
                "opaque",
                "--limit",
                "25",
                "--json",
            ],
            facade,
        )

        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["project_id"], PROJECT_ID)
        operation, request = facade.calls[0]
        self.assertEqual(operation, "entity-children")
        self.assertEqual(request.target.runtime_id, "runtime-root")
        self.assertEqual(request.cursor.value, "opaque")
        self.assertEqual(request.limit, 25)

    def test_human_output_is_bounded_and_excludes_payload_prompt_and_transcript(self) -> None:
        facade = FakeFacade()

        status, output = run(["runtime", "status", "runtime-child"], facade)

        self.assertEqual(status, 0)
        self.assertIn("runtime-status: ok", output)
        self.assertNotIn("must-not-appear", output)
        self.assertNotIn("projection bytes", output)
        self.assertNotIn("payload", output)
        self.assertNotIn("prompt", output)

    def test_strict_request_file_refuses_duplicate_fields_symlink_and_oversize(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            duplicate = root / "duplicate.json"
            duplicate.write_bytes(b'{"schema":"x","schema":"y"}')
            with self.assertRaises(ValueError):
                read_request_file(duplicate)

            symlink = root / "link.json"
            symlink.symlink_to(duplicate)
            with self.assertRaises(ValueError):
                read_request_file(symlink)

            oversized = root / "oversized.json"
            oversized.write_bytes(b"x" * 64001)
            with self.assertRaises(ValueError):
                read_request_file(oversized)

    def test_message_enqueue_file_rejects_provider_owned_fields_before_facade_use(self) -> None:
        body = {
            "schema": "counterfoil-runtime-message-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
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
        }
        facade = FakeFacade()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "message.json"
            path.write_text(json.dumps({**body, "provider_argv": ["codex"]}))

            with self.assertRaises(ValueError):
                run(["message", "enqueue", "--file", str(path), "--json"], facade)

        self.assertEqual(facade.calls, [])

    def test_terminal_prepare_is_manual_handoff_not_provider_execution(self) -> None:
        body = {
            "schema": "counterfoil-terminal-prepare-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "invocation_id": "invocation-1",
            "expected_revision": 0,
            "retry_key": "retry-1",
        }
        facade = FakeFacade()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "terminal.json"
            path.write_text(json.dumps(body))

            status, output = run(["terminal", "prepare", "--file", str(path), "--json"], facade)

        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["status"], "ok")
        self.assertEqual(facade.calls[0][0], "terminal-prepare")
        self.assertEqual(facade.calls[0][1].as_dict(), body)

    def test_invocation_focus_routes_one_strict_manual_handoff_request(self) -> None:
        body = {
            "schema": "counterfoil-runtime-focus-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "invocation_id": "invocation-1",
            "target_runtime_id": "runtime-child",
            "target_entity_id": "entity-1",
            "expected_revision": 2,
            "retry_key": "focus-retry-1",
        }
        facade = FakeFacade()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "focus.json"
            path.write_text(json.dumps(body))

            status, output = run(["invocation", "focus", "--file", str(path), "--json"], facade)

        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["status"], "ok")
        self.assertEqual(facade.calls[0][0], "invocation-focus")
        self.assertEqual(facade.calls[0][1].as_dict(), body)


if __name__ == "__main__":
    unittest.main()
