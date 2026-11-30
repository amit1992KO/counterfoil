from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from counterfoil_session.project import initialize
from counterfoil_session.replica import load_or_create_replica
from counterfoil_session.runtime_contracts import RuntimeAddress
from counterfoil_session.runtime_facade import (
    EntityRegistrationRequest,
    FacadeError,
    InvocationFocusRequest,
    InvocationPrepareRequest,
    MessageImportRequest,
    MessageSubmission,
    OpaqueCursor,
    PageRequest,
    ProjectionBuildRequest,
    RuntimeAuthContext,
    RuntimeFacade,
    StrictJson,
    TerminalPrepareRequest,
    map_facade_error,
    open_project_runtime_facade,
)
from counterfoil_session.runtime_migration import (
    apply_runtime_migration,
    preview_runtime_migration,
)

PROJECT_ID = "project-1"
REPLICA_ID = "replica-1"
ROOT = RuntimeAddress(PROJECT_ID, REPLICA_ID, "runtime-root")
CHILD = RuntimeAddress(PROJECT_ID, REPLICA_ID, "runtime-child")


class ReadServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def entity_resolve(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_resolve", request))
        return {
            "schema": "counterfoil-runtime-detail-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "runtime": CHILD.as_dict(),
        }

    def entity_children(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_children", request))
        return {
            "schema": "counterfoil-runtime-page-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "items": [],
            "next_cursor": None,
            "complete": True,
        }

    def entity_registration_preview(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_registration_preview", request))
        return {
            "schema": "counterfoil-entity-registration-preview-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "ready": True,
        }

    def runtime_status(self, request: object) -> dict[str, object]:
        self.calls.append(("runtime_status", request))
        return {
            "schema": "counterfoil-runtime-status-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "active": False,
        }

    def message_page(self, request: object) -> dict[str, object]:
        self.calls.append(("message_page", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "items": []}

    def message_status(self, request: object) -> dict[str, object]:
        self.calls.append(("message_status", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "state": "pending"}

    def projection_retrieve(self, request: object) -> dict[str, object]:
        self.calls.append(("projection_retrieve", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "items": []}

    def projection_why(self, request: object) -> dict[str, object]:
        self.calls.append(("projection_why", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "reasons": []}

    def projection_use_gate(self, request: object) -> dict[str, object]:
        self.calls.append(("projection_use_gate", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "status": "allowed"}

    def invocation_status(self, request: object) -> dict[str, object]:
        self.calls.append(("invocation_status", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "state": "prepared"}

    def terminal_status(self, request: object) -> dict[str, object]:
        self.calls.append(("terminal_status", request))
        return {
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "transport": "manual-terminal",
        }

    def migration_preview(self) -> dict[str, object]:
        self.calls.append(("migration_preview", None))
        return {"schema": "counterfoil-runtime-migration-v2", "ready": True}


class MutationServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def migration_apply(self, request: object) -> dict[str, object]:
        self.calls.append(("migration_apply", request))
        return {"schema": "counterfoil-runtime-migration-v2", "applied": True}

    def entity_register(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_register", request))
        return {
            "schema": "counterfoil-entity-registration-preview-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "ready": True,
        }

    def entity_reparent(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_reparent", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "revision": 2}

    def entity_tombstone(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_tombstone", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "revision": 2}

    def entity_restore(self, request: object) -> dict[str, object]:
        self.calls.append(("entity_restore", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "revision": 3}

    def runtime_activate(self, request: object) -> dict[str, object]:
        self.calls.append(("runtime_activate", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "active": True}

    def runtime_release(self, request: object) -> dict[str, object]:
        self.calls.append(("runtime_release", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "active": False}

    def runtime_drain(self, request: object) -> dict[str, object]:
        self.calls.append(("runtime_drain", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "processed": 0}

    def message_enqueue(self, request: object) -> dict[str, object]:
        self.calls.append(("message_enqueue", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "state": "pending"}

    def message_import(self, request: object) -> dict[str, object]:
        self.calls.append(("message_import", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "state": "pending"}

    def projection_build(self, request: object) -> dict[str, object]:
        self.calls.append(("projection_build", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "status": "ready"}

    def invocation_prepare(self, request: object) -> dict[str, object]:
        self.calls.append(("invocation_prepare", request))
        return {"project_id": PROJECT_ID, "replica_id": REPLICA_ID, "state": "prepared"}

    def invocation_focus(self, request: object) -> dict[str, object]:
        self.calls.append(("invocation_focus", request))
        return {
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "state": "terminal-opened",
            "provider_started": False,
        }

    def terminal_prepare(self, request: object) -> dict[str, object]:
        self.calls.append(("terminal_prepare", request))
        return {
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "transport": "manual-terminal",
            "provider_started": False,
        }


def auth() -> RuntimeAuthContext:
    return RuntimeAuthContext(
        project_root=Path("/project"),
        project_id=PROJECT_ID,
        replica_id=REPLICA_ID,
        session_id="session-1",
        actor="local-inspector",
    )


class RuntimeFacadeBoundaryTests(unittest.TestCase):
    def test_open_existing_runtime_reads_do_not_install_or_mutate_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            initialize(project)
            load_or_create_replica(project)
            session_root = project / "session-state"
            preview = preview_runtime_migration(project, session_root=session_root)
            apply_runtime_migration(
                project, preview["expected_digest"], session_root=session_root
            )
            database = project / ".counterfoil/state/runtime-v2.db"
            before = database.read_bytes()

            facade = open_project_runtime_facade(
                project, mutation=False, session_id="session-1"
            )
            root_id = f"runtime:{facade.auth.replica_id}"
            detail = facade.runtime_status(facade.address(root_id)).as_dict()
            registration = facade.entity_register(
                EntityRegistrationRequest(
                    entity_id="entity-1",
                    parent=facade.address(root_id),
                    owner_ref="owner:runtime-local",
                    retry_key="register-1",
                )
            ).as_dict()

            self.assertEqual(detail["runtime"]["runtime_id"], root_id)
            self.assertEqual(registration["owner_status"], "available")
            self.assertEqual(database.read_bytes(), before)

    def test_read_only_facade_has_no_mutation_or_install_path(self) -> None:
        reads = ReadServices()
        facade = RuntimeFacade.for_read(auth(), reads)

        response = facade.entity_children(PageRequest(ROOT, None, 100))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.as_dict()["schema"], "counterfoil-runtime-page-v1")
        self.assertEqual([name for name, _ in reads.calls], ["entity_children"])
        with self.assertRaises(FacadeError) as raised:
            facade.runtime_activate(CHILD)
        self.assertEqual(raised.exception.code, "runtime-unavailable")

    def test_registration_preview_uses_only_read_services(self) -> None:
        reads = ReadServices()
        request = EntityRegistrationRequest(
            entity_id="entity-1",
            parent=ROOT,
            owner_ref="local:project",
            retry_key="retry-1",
        )

        response = RuntimeFacade.for_read(auth(), reads).entity_register(request)

        self.assertFalse(response.mutation)
        self.assertEqual([name for name, _ in reads.calls], ["entity_registration_preview"])

    def test_facade_refuses_cross_replica_addresses_before_service_use(self) -> None:
        reads = ReadServices()
        facade = RuntimeFacade.for_read(auth(), reads)
        foreign = RuntimeAddress(PROJECT_ID, "replica-2", "runtime-child")

        with self.assertRaises(FacadeError) as raised:
            facade.runtime_status(foreign)

        self.assertEqual(raised.exception.code, "identity-mismatch")
        self.assertEqual(reads.calls, [])

    def test_auth_context_is_mandatory_and_strict(self) -> None:
        with self.assertRaises(ValueError):
            RuntimeFacade.for_read(None, ReadServices())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            RuntimeAuthContext(Path("relative"), PROJECT_ID, REPLICA_ID, "session-1", "actor")

    def test_page_and_cursor_reject_bool_zero_and_oversize(self) -> None:
        self.assertEqual(PageRequest(ROOT, OpaqueCursor("abc"), 100).limit, 100)
        for value in (True, 0, 101):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PageRequest(ROOT, None, value)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            OpaqueCursor("x" * 8001)

    def test_registration_apply_requires_exact_digest_pair(self) -> None:
        base = {
            "entity_id": "entity-1",
            "parent": ROOT,
            "owner_ref": "local:project",
            "retry_key": "retry-1",
        }
        preview = EntityRegistrationRequest(**base)
        self.assertFalse(preview.apply)
        for apply, digest in ((True, None), (False, "a" * 64)):
            with self.subTest(apply=apply), self.assertRaises(ValueError):
                EntityRegistrationRequest(**base, apply=apply, expected_digest=digest)
        applied = EntityRegistrationRequest(**base, apply=True, expected_digest="a" * 64)
        self.assertTrue(applied.apply)

    def test_strict_json_rejects_duplicate_nonfinite_deep_and_oversize_bodies(self) -> None:
        valid = StrictJson.object(
            b'{"schema":"x","payload":{"safe":true}}',
            expected_fields=frozenset({"schema", "payload"}),
        )
        self.assertEqual(valid["payload"], {"safe": True})
        for raw in (
            b'{"schema":"x","schema":"y","payload":{}}',
            b'{"schema":"x","payload":NaN}',
            (b'{"schema":"x","payload":' + b"[" * 33 + b"0" + b"]" * 33 + b"}"),
            b"x" * 64001,
        ):
            with self.subTest(raw=raw[:30]), self.assertRaises(FacadeError):
                StrictJson.object(raw, expected_fields=frozenset({"schema", "payload"}))

    def test_message_request_has_exact_fields_and_no_provider_authority(self) -> None:
        body = {
            "schema": "counterfoil-runtime-message-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "invocation_id": "invocation-1",
            "target_runtime_id": CHILD.runtime_id,
            "target_entity_id": "entity-1",
            "message_id": "message-1",
            "retry_key": "retry-1",
            "kind": "query",
            "payload": {"question": "safe"},
            "related_work_refs": [],
            "related_record_refs": [],
            "source_revision": None,
            "expected_target_revision": None,
            "response_to_message_id": None,
        }
        request = MessageSubmission.from_dict(auth(), body)
        self.assertEqual(request.target, CHILD)
        self.assertEqual(request.as_dict(), body)
        with self.assertRaises(FacadeError) as raised:
            MessageSubmission.from_dict(auth(), {**body, "provider_argv": ["codex"]})
        self.assertEqual(raised.exception.code, "invalid-request")

    def test_projection_build_request_is_identity_pinned_before_service_use(self) -> None:
        body = {
            "schema": "counterfoil-runtime-projection-build-request-v1",
            "runtime": CHILD.as_dict(),
            "agent_id": "agent-1",
            "work_ref": "work-1",
            "purpose": "prepare local context",
            "input_byte_budget": 4096,
            "invocation_id": "invocation-1",
        }
        request = ProjectionBuildRequest.from_dict(auth(), body)
        self.assertEqual(request.runtime, CHILD)
        self.assertEqual(request.as_dict(), body)

        foreign = {
            **body,
            "runtime": {**CHILD.as_dict(), "replica_id": "replica-2"},
        }
        with self.assertRaises(FacadeError) as raised:
            ProjectionBuildRequest.from_dict(auth(), foreign)
        self.assertEqual(raised.exception.code, "identity-mismatch")
        with self.assertRaises(FacadeError):
            ProjectionBuildRequest.from_dict(auth(), {**body, "provider_argv": ["codex"]})

    def test_prepare_and_import_dtos_exclude_provider_owned_controls(self) -> None:
        invocation = {
            "schema": "counterfoil-invocation-prepare-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "target_runtime_id": CHILD.runtime_id,
            "target_entity_id": "entity-1",
            "invocation_id": "invocation-1",
            "projection_id": "projection-1",
            "expected_digest": "a" * 64,
            "visible_thread_id": "thread-1",
            "retry_key": "retry-1",
        }
        prepared = InvocationPrepareRequest.from_dict(auth(), invocation)
        self.assertEqual(prepared.target, CHILD)
        with self.assertRaises(FacadeError):
            InvocationPrepareRequest.from_dict(
                auth(), {**invocation, "provider_session_id": "native-1"}
            )

        terminal = {
            "schema": "counterfoil-terminal-prepare-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "invocation_id": "invocation-1",
            "expected_revision": 0,
            "retry_key": "retry-2",
        }
        self.assertEqual(TerminalPrepareRequest.from_dict(auth(), terminal).as_dict(), terminal)
        with self.assertRaises(FacadeError):
            TerminalPrepareRequest.from_dict(auth(), {**terminal, "provider": "codex"})

        imported = {
            "schema": "counterfoil-runtime-message-import-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "envelope": {},
            "routing": {},
        }
        self.assertEqual(MessageImportRequest.from_dict(auth(), imported).as_dict(), imported)
        with self.assertRaises(FacadeError):
            MessageImportRequest.from_dict(auth(), {**imported, "owner_adapter": "shell"})

    def test_focus_request_is_identity_pinned_and_only_prepares_manual_handoff(self) -> None:
        body = {
            "schema": "counterfoil-runtime-focus-request-v1",
            "project_id": PROJECT_ID,
            "replica_id": REPLICA_ID,
            "invocation_id": "invocation-1",
            "target_runtime_id": CHILD.runtime_id,
            "target_entity_id": "entity-1",
            "expected_revision": 2,
            "retry_key": "focus-retry-1",
        }
        request = InvocationFocusRequest.from_dict(auth(), body)
        mutations = MutationServices()

        response = RuntimeFacade.for_mutation(
            auth(), ReadServices(), mutations
        ).invocation_focus(request)

        self.assertTrue(response.mutation)
        self.assertFalse(response.as_dict()["provider_started"])
        self.assertEqual(mutations.calls, [("invocation_focus", request)])
        with self.assertRaises(FacadeError):
            InvocationFocusRequest.from_dict(auth(), {**body, "provider": "codex"})

    def test_error_mapping_is_typed_and_does_not_leak_unknown_exception_text(self) -> None:
        expected = map_facade_error(FacadeError("retry-conflict", 409, "Retry conflict"))
        self.assertEqual(
            expected,
            {"status": 409, "body": {"error": "Retry conflict", "code": "retry-conflict"}},
        )
        unknown = map_facade_error(RuntimeError("token=secret /private/path payload"))
        self.assertEqual(unknown["status"], 500)
        self.assertEqual(
            unknown["body"],
            {"error": "Local runtime operation failed", "code": "local-operation-failed"},
        )


if __name__ == "__main__":
    unittest.main()
