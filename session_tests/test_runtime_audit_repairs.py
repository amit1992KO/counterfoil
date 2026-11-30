from __future__ import annotations

import unittest
from unittest.mock import patch

from counterfoil_session.projection import ProjectionBuilder
from counterfoil_session.runtime import MessageHandlingOutcome
from counterfoil_session.runtime_contracts import RequirementBoundary
from counterfoil_session.runtime_facade import (
    ExistingRuntimeReads,
    RuntimeAuthContext,
    UseGateRequest,
)
from counterfoil_session.runtime_retrieval import RetrievalService
from session_tests import test_projection as projection_cases
from session_tests import test_runtime_scheduler as scheduler_cases


class PublicNamedUseTests(projection_cases.ProjectionFixture):
    def reads(self) -> ExistingRuntimeReads:
        return ExistingRuntimeReads(
            RuntimeAuthContext(self.root, "project-one", "replica-one", "test", "test"),
            self.store,
        )

    def test_changed_required_revision_blocks_public_gate(self) -> None:
        self.put(
            self.record(
                "required",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish",
                value="old",
            )
        )
        built = ProjectionBuilder().build(self.view, self.request())
        self.put(
            self.record(
                "required",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish",
                value="new",
                revision=1,
            )
        )
        result = self.reads().projection_use_gate(
            UseGateRequest("invocation-a", "publish", built.receipt.projection_id)
        )
        self.assertFalse(result["ready"])
        self.assertEqual(result["status"], "stale-required")

    def test_staged_read_and_omitted_projection_resolve_latest(self) -> None:
        self.put(
            self.record(
                "large",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish",
                value="x" * 8000,
            )
        )
        built = ProjectionBuilder().build(self.view, self.request(4000))
        RetrievalService(self.view).complete_staged_read(
            built.receipt.projection_id, "publish", byte_budget=20000
        )
        result = self.reads().projection_use_gate(UseGateRequest("invocation-a", "publish"))
        self.assertTrue(result["ready"])
        self.assertEqual(result["projection_id"], built.receipt.projection_id)

    def test_unrelated_invocation_cannot_use_projection(self) -> None:
        built = ProjectionBuilder().build(self.view, self.request())
        with self.assertRaises(ValueError):
            self.reads().projection_use_gate(
                UseGateRequest("unrelated", "publish", built.receipt.projection_id)
            )

    def test_empty_applicable_requirements_are_allowed(self) -> None:
        ProjectionBuilder().build(self.view, self.request())
        result = self.reads().projection_use_gate(UseGateRequest("invocation-a", "publish"))
        self.assertTrue(result["ready"])

    def test_not_applicable_inputs_do_not_block(self) -> None:
        record = self.record(
            "other-work", boundary=RequirementBoundary.USE_REQUIRED, use_name="publish"
        )
        record["applicability"]["projection"]["work_refs"] = ["different-work"]
        self.put(record)
        ProjectionBuilder().build(self.view, self.request())
        self.assertTrue(
            self.reads().projection_use_gate(UseGateRequest("invocation-a", "publish"))["ready"]
        )

    def test_new_named_requirement_changes_membership(self) -> None:
        built = ProjectionBuilder().build(self.view, self.request())
        self.put(
            self.record("new", boundary=RequirementBoundary.USE_REQUIRED, use_name="publish")
        )
        result = self.reads().projection_use_gate(
            UseGateRequest("invocation-a", "publish", built.receipt.projection_id)
        )
        self.assertEqual(result["status"], "stale-required")

    def test_saved_other_principal_cannot_read_foreign_invocation_projection(self) -> None:
        from dataclasses import replace

        built = ProjectionBuilder().build(self.view, self.request())
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(
                database, self.runtime, replace(self.principal, invocation_id="other-saved")
            )
        with self.assertRaises(ValueError):
            self.reads().projection_use_gate(
                UseGateRequest("other-saved", "publish", built.receipt.projection_id)
            )


class CompletionTransactionTests(scheduler_cases.RuntimeFixture):
    scheduler = scheduler_cases.SchedulerRecoveryTests.scheduler

    def test_handler_crossing_lease_deadline_cannot_complete(self) -> None:
        clock = scheduler_cases.MutableClock(100)
        self.enqueue_event()

        def handler(_receipt):
            clock.current = 131
            return MessageHandlingOutcome(result={"value": "late"}, requires_provider=True)

        with self.assertRaisesRegex(ValueError, "lease"):
            self.scheduler(clock=clock, handler=handler).drain(1)
        self.assertEqual(self.messages.get("message-one").state.value, "processing")
        self.assertIsNone(self.store.get_provider_work("message-one"))

    def test_provider_work_and_completion_rollback_together(self) -> None:
        self.enqueue_event()
        clock = scheduler_cases.MutableClock(100)
        scheduler = self.scheduler(
            clock=clock,
            handler=lambda receipt: MessageHandlingOutcome(
                result={"attempt": receipt.attempt_count}, requires_provider=True
            ),
        )
        with patch(
            "counterfoil_session.runtime_messages._effect_checkpoint",
            side_effect=RuntimeError("publication crash"),
        ):
            with self.assertRaisesRegex(RuntimeError, "publication crash"):
                scheduler.drain(1)
        self.assertIsNone(self.store.get_provider_work("message-one"))
        self.assertEqual(self.messages.get("message-one").state.value, "processing")
        clock.current = 131
        result = scheduler.recover()
        self.assertEqual(result.receipts[0].state.value, "resolved")
        self.assertEqual(
            self.store.get_provider_work("message-one")["body"]["handler_result"],
            {"attempt": 2},
        )


class ProductionFixture(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        from counterfoil_session.project import initialize
        from counterfoil_session.replica import load_or_create_replica
        from counterfoil_session.runtime_facade import open_project_runtime_facade
        from counterfoil_session.runtime_migration import (
            apply_runtime_migration,
            preview_runtime_migration,
        )

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        initialize(self.root)
        load_or_create_replica(self.root)
        preview = preview_runtime_migration(self.root, session_root=self.root / "sessions")
        apply_runtime_migration(
            self.root, preview["expected_digest"], session_root=self.root / "sessions"
        )
        self.facade = open_project_runtime_facade(self.root, mutation=True)
        self.auth = self.facade.auth
        self.runtime = self.facade.address("runtime:" + self.auth.replica_id)

    def build_data(self, **changes: object) -> dict[str, object]:
        return {
            "schema": "counterfoil-runtime-projection-build-request-v1",
            "runtime": self.runtime.as_dict(),
            "agent_id": None,
            "work_ref": None,
            "purpose": "Explicit synthetic operator request",
            "input_byte_budget": 20000,
            "invocation_id": "operator-1",
            **changes,
        }

    def message_data(self, **changes: object) -> dict[str, object]:
        return {
            "schema": "counterfoil-runtime-message-request-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "invocation_id": "operator-1",
            "target_runtime_id": self.runtime.runtime_id,
            "target_entity_id": self.auth.project_id,
            "message_id": "message-1",
            "retry_key": "message-retry-1",
            "kind": "event",
            "payload": {"event": "test"},
            "related_work_refs": ["work:one"],
            "related_record_refs": ["record:one"],
            "source_revision": None,
            "expected_target_revision": None,
            "response_to_message_id": None,
            **changes,
        }

    def build(self) -> dict[str, object]:
        from counterfoil_session.runtime_facade import ProjectionBuildRequest

        return self.facade.projection_build(
            ProjectionBuildRequest.from_dict(self.auth, self.build_data())
        ).as_dict()


class ProductionCompositionTests(ProductionFixture):
    def test_real_cli_factory_builds_prepares_and_enqueues_without_port_or_provider(
        self,
    ) -> None:
        import contextlib
        import io
        import json

        from counterfoil_session.cli import parser
        from counterfoil_session.project_cli import dispatch
        from counterfoil_session.runtime_facade import (
            InvocationPrepareRequest,
            MessageSubmission,
            TerminalPrepareRequest,
        )

        request_file = self.root / "build.json"
        request_file.write_text(json.dumps(self.build_data()))
        args = parser().parse_args(
            [
                "projection",
                "build",
                "--file",
                str(request_file),
                "--project",
                str(self.root),
                "--json",
            ]
        )
        output = io.StringIO()
        with patch("subprocess.Popen") as provider, contextlib.redirect_stdout(output):
            from counterfoil_session.store import Store

            self.assertEqual(
                dispatch(
                    args, Store(self.root / "sessions"), project=self.root, environment={}
                ),
                0,
            )
            built = json.loads(output.getvalue())
            prepared = self.facade.invocation_prepare(
                InvocationPrepareRequest.from_dict(
                    self.auth,
                    {
                        "schema": "counterfoil-invocation-prepare-request-v1",
                        "project_id": self.auth.project_id,
                        "replica_id": self.auth.replica_id,
                        "target_runtime_id": self.runtime.runtime_id,
                        "target_entity_id": self.auth.project_id,
                        "invocation_id": "operator-1",
                        "projection_id": built["projection_id"],
                        "expected_digest": built["digest"],
                        "visible_thread_id": "thread-1",
                        "retry_key": "prepare-1",
                    },
                )
            ).as_dict()
            self.assertEqual(prepared["state"], "prepared")
            terminal = self.facade.terminal_prepare(
                TerminalPrepareRequest.from_dict(
                    self.auth,
                    {
                        "schema": "counterfoil-terminal-prepare-request-v1",
                        "project_id": self.auth.project_id,
                        "replica_id": self.auth.replica_id,
                        "invocation_id": "operator-1",
                        "expected_revision": 0,
                        "retry_key": "terminal-1",
                    },
                )
            ).as_dict()
            self.assertEqual(terminal["delivery"], "unknown")
            self.assertEqual(terminal["state"], "prepared")
            self.assertEqual(terminal["reason_code"], "capability-selection-required")
            self.assertEqual(terminal["environment"]["COUNTERFOIL_INVOCATION_ID"], "operator-1")
            queued = self.facade.message_enqueue(
                MessageSubmission.from_dict(self.auth, self.message_data())
            ).as_dict()
            self.assertEqual(queued["state"], "pending")
            provider.assert_not_called()

    def test_bootstrap_cannot_add_agent_or_child_authority(self) -> None:
        from counterfoil_session.runtime_facade import FacadeError, ProjectionBuildRequest

        with self.assertRaises(FacadeError):
            self.facade.projection_build(
                ProjectionBuildRequest.from_dict(
                    self.auth, self.build_data(agent_id="other-agent")
                )
            )
        other = self.facade.address("runtime:unowned")
        with self.assertRaises(FacadeError):
            self.facade.projection_build(
                ProjectionBuildRequest.from_dict(
                    self.auth, self.build_data(runtime=other.as_dict())
                )
            )

    def test_unsaved_message_source_and_foreign_project_are_refused(self) -> None:
        from counterfoil_session.runtime_facade import FacadeError, MessageSubmission

        with self.assertRaises(ValueError):
            self.facade.message_enqueue(
                MessageSubmission.from_dict(
                    self.auth, self.message_data(invocation_id="unsaved")
                )
            )
        with self.assertRaises(FacadeError):
            MessageSubmission.from_dict(self.auth, self.message_data(project_id="foreign"))

    def test_existing_principal_cannot_be_replaced_by_projection_request(self) -> None:
        from counterfoil_session.runtime_facade import ProjectionBuildRequest

        self.build()
        with self.assertRaises(ValueError):
            self.facade.projection_build(
                ProjectionBuildRequest.from_dict(
                    self.auth, self.build_data(agent_id="other-agent")
                )
            )

    def test_v1_read_open_refuses_without_migration_or_database_writes(self) -> None:
        import tempfile
        from pathlib import Path

        from counterfoil_session.project import initialize, load_project
        from counterfoil_session.runtime_facade import FacadeError, open_project_runtime_facade

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            initialize(root)
            manifest = load_project(root)
            database = root / manifest["database"]
            before = database.read_bytes()
            with self.assertRaises(FacadeError):
                open_project_runtime_facade(root, mutation=False)
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse((root / ".counterfoil/state/runtime-v2.db").exists())


class BoundedProjectionPagesTests(projection_cases.ProjectionFixture):
    def test_large_ledger_reads_only_page_and_small_metadata_including_legacy_header(
        self,
    ) -> None:
        import json

        from counterfoil_session.runtime_facade import OpaqueCursor, ProjectionLookupRequest

        with self.store.transaction(write=True) as database:
            for index in range(1000):
                self.store.put_record_in_transaction(database, self.record(f"item-{index}"))
        built = ProjectionBuilder().build(self.view, self.request())
        reads = ExistingRuntimeReads(
            RuntimeAuthContext(self.root, "project-one", "replica-one", "test", "test"),
            self.store,
        )
        request = ProjectionLookupRequest(
            "invocation-a", built.receipt.projection_id, built.receipt.digest, limit=1
        )
        row, inputs = reads._projection(request)
        self.assertEqual(len(inputs), 2)
        self.assertEqual(row["input_count"], 1001)
        self.assertNotIn("prompt_text", row.keys())
        self.assertLess(len(row["receipt_json"]), 4000)
        before_normalized_read = self.store.path.read_bytes()
        first = reads.projection_retrieve(request)
        second = reads.projection_retrieve(
            ProjectionLookupRequest(
                "invocation-a",
                built.receipt.projection_id,
                built.receipt.digest,
                OpaqueCursor(first["next_cursor"]),
                1,
            )
        )
        self.assertEqual(self.store.path.read_bytes(), before_normalized_read)
        self.assertEqual(first["items"][0]["ordinal"], 0)
        self.assertEqual(second["items"][0]["ordinal"], 1)
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_projections SET receipt_json=? WHERE projection_id=?",
                (json.dumps(built.receipt.as_dict()), built.receipt.projection_id),
            )
        before_legacy_read = self.store.path.read_bytes()
        legacy_row, legacy_inputs = reads._projection(request)
        self.assertEqual(len(legacy_inputs), 2)
        self.assertLess(len(legacy_row["receipt_json"]), 4000)
        self.assertEqual(self.store.path.read_bytes(), before_legacy_read)


class AdditionalRecoveryTests(scheduler_cases.RuntimeFixture):
    def scheduler(self, clock, handler, owner="worker-1"):
        from counterfoil_session.runtime import RuntimeManager
        from counterfoil_session.runtime_scheduler import RuntimeScheduler

        return RuntimeScheduler(
            RuntimeManager(self.store, self.registry, self.messages, handler=handler),
            clock=clock,
            lease_owner=owner,
        )

    def test_reclaimed_lease_refuses_old_provider_outcome(self) -> None:
        clock = scheduler_cases.MutableClock(100)
        self.enqueue_event()

        def handler(_receipt):
            clock.current = 131
            self.messages.claim_next("worker-2", now_at=clock.current)
            return MessageHandlingOutcome(result={"old": True}, requires_provider=True)

        with self.assertRaisesRegex(ValueError, "lease owner"):
            self.scheduler(clock, handler).drain(1)
        self.assertIsNone(self.store.get_provider_work("message-one"))
        self.assertEqual(self.messages.get("message-one").lease_owner, "worker-2")

    def test_previously_staged_exact_outcome_recovers_without_reexecuting_handler(self) -> None:
        clock = scheduler_cases.MutableClock(100)
        envelope = self.enqueue_event()
        claimed = self.messages.claim_next("crashed-worker", now_at=100)
        self.store.save_provider_work(
            envelope.target,
            envelope.message_id,
            {
                "digest": claimed.digest,
                "envelope": claimed.envelope.as_dict(),
                "handler_result": {"attempt": 1},
                "requires_provider": True,
            },
        )
        clock.current = 131
        handler = unittest.mock.Mock(side_effect=AssertionError("must not replay"))
        result = self.scheduler(clock, handler).recover()
        handler.assert_not_called()
        self.assertEqual(result.receipts[0].result["handler_result"]["attempt"], 1)

    def test_second_scheduler_completion_rejects_the_expired_first_handler(self) -> None:
        clock = scheduler_cases.MutableClock(100)
        self.enqueue_event()
        rival = self.scheduler(
            clock,
            lambda _receipt: MessageHandlingOutcome(result={"winner": "second"}),
            owner="worker-2",
        )

        def first_handler(_receipt):
            clock.current = 131
            rival.drain(1)
            return MessageHandlingOutcome(result={"winner": "first"}, requires_provider=True)

        with self.assertRaisesRegex(ValueError, "immutable"):
            self.scheduler(clock, first_handler).drain(1)
        self.assertIsNone(self.store.get_provider_work("message-one"))
        receipt = self.messages.get("message-one")
        self.assertEqual(receipt.attempt_count, 2)
        self.assertEqual(receipt.result["handler_result"]["winner"], "second")

    def test_local_record_effect_crossing_deadline_rolls_back(self) -> None:
        from dataclasses import replace

        from counterfoil_session.runtime_contracts import RuntimeAddress

        clock = scheduler_cases.MutableClock(100)
        template = self.enqueue_command(message_id="template")
        parent_command = replace(
            template,
            message_id="parent-command",
            retry_key="parent-retry",
            source=RuntimeAddress("project-one", "replica-one", self.project_runtime_id),
            source_entity_id="project-one",
        )
        self.messages.enqueue(parent_command)

        def after_effect(boundary):
            if boundary == "after-record":
                clock.current = 131

        with patch(
            "counterfoil_session.runtime_messages._effect_checkpoint", side_effect=after_effect
        ):
            with self.assertRaisesRegex(ValueError, "lease"):
                self.scheduler(clock, lambda _receipt: MessageHandlingOutcome(result={})).drain(
                    2
                )
        with self.store.transaction() as database:
            self.assertIsNone(
                database.execute(
                    "SELECT 1 FROM runtime_heads WHERE id='shared-record'"
                ).fetchone()
            )
        self.assertEqual(self.messages.get("parent-command").state.value, "processing")


class InspectorProductionTests(unittest.TestCase):
    setUp = ProductionFixture.setUp
    build_data = ProductionFixture.build_data
    message_data = ProductionFixture.message_data
    build = ProductionFixture.build

    def test_default_inspector_factory_enqueues_with_exact_saved_source(self) -> None:
        import json
        import threading
        from urllib.request import Request, urlopen

        from counterfoil_session.app import make_server
        from counterfoil_session.store import Store

        self.build()
        import tempfile

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        from pathlib import Path

        sessions = Store(Path(temporary.name) / "inspector-sessions")
        session_id = sessions.project_session(self.root)["id"]
        server = make_server(sessions, session_id)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{server.server_address[1]}/api/message",
                data=json.dumps(self.message_data()).encode(),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Counterfoil-Token": server.counterfoil_token,
                },
            )
            with patch("subprocess.Popen") as provider, urlopen(request) as response:
                self.assertEqual(response.status, 201)
                self.assertEqual(json.load(response)["state"], "pending")
                provider.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


class ProductionFocusTests(ProductionFixture):
    def test_focus_preserves_grants_filters_unowned_records_and_replays_exact_receipt(
        self,
    ) -> None:
        from counterfoil_session.runtime_facade import (
            EntityRegistrationRequest,
            InvocationFocusRequest,
            InvocationPrepareRequest,
        )
        from counterfoil_session.runtime_store import RuntimeStore

        preview = self.facade.entity_register(
            EntityRegistrationRequest(
                "child-1", self.runtime, "owner:runtime-local", "register-1"
            )
        ).as_dict()
        child = self.facade.entity_register(
            EntityRegistrationRequest(
                "child-1",
                self.runtime,
                "owner:runtime-local",
                "register-1",
                True,
                preview["expected_digest"],
            )
        ).as_dict()
        target = self.facade.address(child["runtime"]["runtime_id"])
        store = RuntimeStore(
            self.root / ".counterfoil/state/runtime-v2.db",
            self.auth.project_id,
            self.auth.replica_id,
        )
        with store.transaction(write=True) as database:
            store.put_record_in_transaction(
                database,
                {
                    "id": "owned-secret",
                    "runtime_id": target.runtime_id,
                    "expected_revision": 0,
                    "retry_key": "record-1",
                    "scope": "entity-specific",
                    "semantic_class": "information",
                    "provenance": ["synthetic-owner"],
                    "applicability": {},
                    "uncertainty": [],
                    "corrections": [],
                    "agent_id": None,
                    "invocation_id": None,
                    "owner_ref": "owner:runtime-local",
                    "body": {"kind": "note", "value": "private"},
                },
            )
        built = self.build()
        self.facade.invocation_prepare(
            InvocationPrepareRequest.from_dict(
                self.auth,
                {
                    "schema": "counterfoil-invocation-prepare-request-v1",
                    "project_id": self.auth.project_id,
                    "replica_id": self.auth.replica_id,
                    "target_runtime_id": self.runtime.runtime_id,
                    "target_entity_id": self.auth.project_id,
                    "invocation_id": "operator-1",
                    "projection_id": built["projection_id"],
                    "expected_digest": built["digest"],
                    "visible_thread_id": "thread-1",
                    "retry_key": "prepare-1",
                },
            )
        )
        request = InvocationFocusRequest.from_dict(
            self.auth,
            {
                "schema": "counterfoil-runtime-focus-request-v1",
                "project_id": self.auth.project_id,
                "replica_id": self.auth.replica_id,
                "invocation_id": "operator-1",
                "target_runtime_id": target.runtime_id,
                "target_entity_id": "child-1",
                "expected_revision": 0,
                "retry_key": "focus-1",
            },
        )
        focused = self.facade.invocation_focus(request).as_dict()
        view = store.saved_invocation_view(focused["invocation_id"])
        self.assertEqual(view.address, target)
        self.assertEqual(view.principal.owner_refs, ())
        self.assertIsNone(view.get_record_head("owned-secret"))
        self.assertEqual(focused, self.facade.invocation_focus(request).as_dict())
        self.assertEqual(focused["state"], "prepared")


if __name__ == "__main__":
    unittest.main()
