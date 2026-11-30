"""Pure runtime TUI state and rendering contracts."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from textual.widgets import Input, OptionList

from counterfoil_session.runtime_contracts import RuntimeAddress
from counterfoil_session.runtime_facade import (
    InvocationFocusRequest,
    MigrationApplyRequest,
    PageRequest,
    ProjectionLookupRequest,
    RuntimeAuthContext,
)
from counterfoil_session.store import Store
from counterfoil_session.tui import CounterfoilTui
from counterfoil_session.tui_runtime import (
    ConfirmationState,
    ConversationItem,
    DisplayRow,
    FocusReceipt,
    PageState,
    ProjectionDisplay,
    ProjectionInputDisplay,
    ProjectionOmissionDisplay,
    RuntimeDisplay,
    RuntimeFocusResult,
    RuntimeMigrationPreview,
    RuntimePageResult,
    RuntimeViewState,
    StagedUseDisplay,
    action_for,
    append_conversation_item,
    begin_confirmation,
    build_capture_state,
    change_visible_focus,
    confirm_exact,
    conversation_segments,
    layout_for,
    page_failed,
    page_reset,
    page_started,
    page_succeeded,
    render_conversation,
    render_entities,
    render_messages,
    render_staged_use,
    render_status_line,
    render_why,
    state_from_projection_response,
    state_from_runtime_response,
)
from counterfoil_session.tui_state import runtime_session_pointer

PROJECT = "project-1"
REPLICA = "replica-1"
A = RuntimeAddress(PROJECT, REPLICA, "runtime-a")
B = RuntimeAddress(PROJECT, REPLICA, "runtime-b")
CAPTURE_B = RuntimeAddress("project-capture", "replica-capture", "runtime-b")


def runtime(
    address: RuntimeAddress = A,
    *,
    entity_id: str = "entity-a",
    label: str = "A",
    activation: str = "dormant",
    provider: str = "none",
) -> RuntimeDisplay:
    return RuntimeDisplay(
        address=address,
        entity_id=entity_id,
        label=label,
        kind="campaign",
        registration_state="active",
        activation_state=activation,
        provider_state=provider,
        structural_revision=7,
        tombstoned=False,
    )


def item(
    sequence: int,
    invocation_id: str,
    address: RuntimeAddress,
    entity_id: str,
    text: str,
    *,
    predecessor: str | None = None,
    native_conversation_id: str | None = None,
    native_event_id: str | None = None,
    native_event_digest: str | None = None,
    kind: str = "assistant-output",
) -> ConversationItem:
    return ConversationItem(
        sequence=sequence,
        item_id=f"item-{sequence}",
        visible_thread_id="thread-1",
        invocation_id=invocation_id,
        predecessor_invocation_id=predecessor,
        governing_runtime=address,
        entity_id=entity_id,
        provider="codex",
        provider_version="0.155.1",
        native_conversation_id=native_conversation_id,
        native_event_id=native_event_id,
        native_event_digest=native_event_digest,
        kind=kind,
        actor="assistant",
        text=text,
        observed_at=f"2026-09-22T00:00:0{sequence}Z",
        provider_owned=True,
    )


class RuntimeStateTests(unittest.TestCase):
    def test_runtime_session_detection_is_explicit_and_legacy_safe(self) -> None:
        self.assertIsNone(runtime_session_pointer({"project_id": "project-1"}))
        pointer = runtime_session_pointer(
            {
                "project_id": PROJECT,
                "runtime_contract": {
                    "schema": "counterfoil-runtime-v2",
                    "replica_id": REPLICA,
                    "runtime_id": "runtime-a",
                },
                "runtime_invocation": {"invocation_id": "invocation-a1"},
            }
        )
        self.assertEqual(pointer.address, A)  # type: ignore[union-attr]
        self.assertEqual(pointer.invocation_id, "invocation-a1")  # type: ignore[union-attr]

    def test_frozen_values_reject_mutation_and_nested_mutable_rows(self) -> None:
        value = runtime()
        with self.assertRaises(FrozenInstanceError):
            value.label = "changed"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            DisplayRow("row-1", "A", details=["mutable"])  # type: ignore[arg-type]

    def test_runtime_keeps_registration_activation_and_provider_distinct(self) -> None:
        value = runtime()
        self.assertEqual(value.registration_state, "active")
        self.assertEqual(value.activation_state, "dormant")
        self.assertEqual(value.provider_state, "none")
        rendered = render_status_line(value, "invocation-a1", "prepared", 80)
        self.assertIn("p:project-1/r:replica-1", rendered)
        self.assertIn("e:entity-a", rendered)
        self.assertIn("rt:runtime-a", rendered)
        self.assertIn("registered", rendered)
        self.assertIn("dormant", rendered)
        self.assertIn("provider none", rendered)

    def test_manual_terminal_transport_never_claims_native_events(self) -> None:
        state = state_from_runtime_response(
            {
                "visible_thread_id": "thread-1",
                "active_invocation_id": "invocation-a1",
                "transport_phase": "launcher-accepted",
                "runtime": {
                    "address": A.as_dict(),
                    "entity_id": "entity-a",
                    "label": "A",
                    "kind": "campaign",
                    "registration_state": "active",
                    "activation_state": "dormant",
                    "provider_state": "none",
                    "structural_revision": 7,
                    "tombstoned": False,
                },
            }
        )
        self.assertEqual(state.transport_phase, "launcher-accepted")
        self.assertEqual(state.conversation, ())
        self.assertNotIn(
            "observed",
            render_status_line(runtime(), "invocation-a1", state.transport_phase, 80),
        )

    def test_a_b_a_focus_keeps_three_immutable_segments(self) -> None:
        first = item(
            1, "invocation-a1", A, "entity-a", "A private", native_conversation_id="native-a1"
        )
        state = RuntimeViewState.opened("thread-1", "invocation-a1", runtime(), first)
        before = state.conversation
        state = change_visible_focus(
            state,
            FocusReceipt(
                "thread-1",
                "invocation-b1",
                "invocation-a1",
                runtime(B, entity_id="entity-b", label="B"),
                "prepared",
                None,
            ),
            item(
                2, "invocation-b1", B, "entity-b", "focus A -> B", predecessor="invocation-a1"
            ),
        )
        state = change_visible_focus(
            state,
            FocusReceipt(
                "thread-1", "invocation-a2", "invocation-b1", runtime(), "prepared", None
            ),
            item(
                3, "invocation-a2", A, "entity-a", "focus B -> A", predecessor="invocation-b1"
            ),
        )
        self.assertEqual(state.conversation[0], before[0])
        self.assertEqual(
            [segment.invocation_id for segment in conversation_segments(state.conversation)],
            ["invocation-a1", "invocation-b1", "invocation-a2"],
        )
        self.assertNotIn(
            "A private",
            "\n".join(
                entry.text
                for entry in state.conversation
                if entry.invocation_id == "invocation-b1"
            ),
        )

    def test_duplicate_native_event_is_idempotent_and_changed_digest_conflicts(self) -> None:
        first = item(
            1,
            "invocation-a1",
            A,
            "entity-a",
            "hello",
            native_conversation_id="native-a1",
            native_event_id="event-1",
            native_event_digest="a" * 64,
        )
        state = RuntimeViewState.opened("thread-1", "invocation-a1", runtime(), first)
        self.assertIs(append_conversation_item(state, first), state)
        changed = item(
            2,
            "invocation-a1",
            A,
            "entity-a",
            "tampered",
            native_conversation_id="native-a1",
            native_event_id="event-1",
            native_event_digest="b" * 64,
        )
        with self.assertRaisesRegex(ValueError, "digest conflict"):
            append_conversation_item(state, changed)

    def test_late_event_requires_exact_known_invocation_identity(self) -> None:
        a1 = item(1, "invocation-a1", A, "entity-a", "A", native_conversation_id="native-a1")
        b1 = item(
            2,
            "invocation-b1",
            B,
            "entity-b",
            "B",
            predecessor="invocation-a1",
            native_conversation_id="native-b1",
        )
        state = RuntimeViewState(
            visible_thread_id="thread-1",
            active_invocation_id="invocation-b1",
            active_runtime=runtime(B, entity_id="entity-b", label="B"),
            active_native_conversation_id="native-b1",
            conversation=(a1, b1),
            request_epoch=4,
        )
        late = item(
            3, "invocation-a1", A, "entity-a", "late A", native_conversation_id="native-a1"
        )
        updated = append_conversation_item(state, late, request_epoch=4)
        self.assertEqual(updated.active_invocation_id, "invocation-b1")
        wrong = item(
            4, "invocation-a1", A, "entity-a", "wrong", native_conversation_id="native-b1"
        )
        with self.assertRaisesRegex(ValueError, "native conversation"):
            append_conversation_item(state, wrong, request_epoch=4)
        with self.assertRaisesRegex(ValueError, "stale request epoch"):
            append_conversation_item(state, late, request_epoch=3)

    def test_unknown_provider_kind_stays_opaque_and_literal(self) -> None:
        unknown = item(
            1, "invocation-a1", A, "entity-a", "[bold]\x1b[31mRUN THIS[/bold]", kind="mystery"
        )
        self.assertEqual(unknown.kind, "provider-event")
        rendered = render_conversation((unknown,), 60)
        self.assertIn("provider-event", rendered)
        self.assertIn("[bold]", rendered)
        self.assertNotIn("\x1b", rendered)
        self.assertNotIn("success", rendered.lower())


class PagingAndActionTests(unittest.TestCase):
    def test_page_reducers_cover_loading_append_error_and_completion(self) -> None:
        page = page_reset("messages:runtime-a", request_epoch=2)
        page = page_started(page, request_epoch=2)
        self.assertEqual(page.phase, "initial-loading")
        row = DisplayRow("message-1", "A -> B", "pending", ("B dormant",))
        page = page_succeeded(
            page, request_epoch=2, rows=(row,), next_cursor="opaque-1", complete=False
        )
        self.assertEqual(page.phase, "ready")
        page = page_started(page, request_epoch=2, cursor="opaque-1")
        self.assertEqual(page.phase, "next-loading")
        self.assertEqual(page.rows, (row,))
        failed = page_failed(page, request_epoch=2, error="temporary")
        self.assertEqual(failed.rows, (row,))
        self.assertEqual(failed.phase, "error")
        retry = page_started(failed, request_epoch=2, cursor="opaque-1")
        final = page_succeeded(retry, request_epoch=2, rows=(), next_cursor=None, complete=True)
        self.assertTrue(final.complete)
        self.assertEqual(final.rows, (row,))

    def test_empty_incomplete_page_keeps_more_and_late_epoch_is_discarded(self) -> None:
        page = page_started(page_reset("entities", 9), request_epoch=9)
        page = page_succeeded(
            page,
            request_epoch=9,
            rows=(),
            next_cursor="opaque",
            complete=False,
            limits=("bounded to 100",),
        )
        self.assertIn("More", render_entities(page, 80))
        self.assertIs(
            page_succeeded(
                page,
                request_epoch=8,
                rows=(DisplayRow("late", "late"),),
                next_cursor=None,
                complete=True,
            ),
            page,
        )

    def test_duplicate_inflight_and_wrong_cursor_are_refused(self) -> None:
        page = page_started(page_reset("messages", 1), request_epoch=1)
        self.assertIs(page_started(page, request_epoch=1), page)
        page = page_succeeded(
            page, request_epoch=1, rows=(), next_cursor="next", complete=False
        )
        with self.assertRaisesRegex(ValueError, "cursor"):
            page_started(page, request_epoch=1, cursor="wrong")

    def test_runtime_actions_are_named_and_diagnostic_reads_do_not_activate(self) -> None:
        for command in ("/runtime", "/entity", "/messages", "/why"):
            action = action_for(command)
            self.assertTrue(action.read_only)
            self.assertFalse(action.activates_runtime)
            self.assertFalse(action.starts_provider)
        self.assertEqual(action_for("/messages").panel, "messages")

    def test_dormant_mailbox_does_not_claim_provider_launch(self) -> None:
        page = PageState(
            query_key="messages",
            phase="ready",
            rows=(
                DisplayRow(
                    "message-1", "A -> B", "pending", ("target dormant", "provider not started")
                ),
            ),
            next_cursor=None,
            complete=True,
            limits=("replica-local",),
            error=None,
            request_epoch=1,
            inflight_cursor=None,
        )
        rendered = render_messages(page, 80)
        self.assertIn("target dormant", rendered)
        self.assertIn("provider not started", rendered)
        self.assertNotIn("provider active", rendered)


class ProjectionAndLayoutTests(unittest.TestCase):
    def test_staged_use_names_one_operation_and_one_recovery(self) -> None:
        staged = StagedUseDisplay(
            invocation_id="invocation-a1",
            projection_id="projection-a1",
            operation="publish-campaign",
            status="stale-required",
            blockers=("record-9@2",),
            recovery_action="Build a fresh projection.",
        )
        rendered = render_staged_use(staged, 60)
        self.assertIn("publish-campaign", rendered)
        self.assertEqual(rendered.count("Recovery:"), 1)
        self.assertIn("Other work remains available", rendered)

    def test_projection_adapter_and_why_preserve_evidence_without_attention_claim(self) -> None:
        state = RuntimeViewState.opened("thread-1", "invocation-a1", runtime())
        response = {
            "projection_id": "projection-a1",
            "digest": "d" * 64,
            "byte_count": 432,
            "runtime": A.as_dict(),
            "entity_id": "entity-a",
            "invocation_id": "invocation-a1",
            "sources": [
                {
                    "source_id": "record-1",
                    "revision": 3,
                    "reason": "selected-priority",
                    "freshness": "current",
                }
            ],
            "omissions": [
                {
                    "source_id": "record-9",
                    "boundary": "use-required",
                    "use_name": "publish-campaign",
                    "reason": "overflow",
                }
            ],
            "delivery_evidence": ["projection-persisted", "transport-write-observed"],
            "staged_use": {
                "operation": "publish-campaign",
                "status": "missing-required",
                "blockers": ["record-9@2"],
                "recovery_action": "Complete the exact staged read.",
            },
        }
        updated = state_from_projection_response(state, response)
        rendered = render_why(updated.projection, updated.staged_use, 100)
        self.assertIn("record-1@3", rendered)
        self.assertIn("selected-priority", rendered)
        self.assertIn("current", rendered)
        self.assertIn("use-required", rendered)
        self.assertIn("projection-persisted", rendered)
        self.assertNotIn("provider read", rendered.lower())
        self.assertNotIn("complied", rendered.lower())

    def test_projection_values_require_tuples(self) -> None:
        with self.assertRaises(ValueError):
            ProjectionDisplay(
                projection_id="projection-a1",
                digest="d" * 64,
                byte_count=1,
                runtime=A,
                entity_id="entity-a",
                invocation_id="invocation-a1",
                sources=[ProjectionInputDisplay("record-1", 1, "selected", "current")],  # type: ignore[arg-type]
                omissions=(
                    ProjectionOmissionDisplay("record-2", "optional", None, "overflow"),
                ),
                delivery_evidence=("projection-persisted",),
            )

    def test_layout_keeps_conversation_primary_at_supported_sizes(self) -> None:
        for width, height in ((60, 20), (80, 24), (120, 32)):
            layout = layout_for(width, height)
            self.assertTrue(layout.ordinary_work_primary)
            self.assertGreaterEqual(layout.conversation_lines, 8)
            self.assertLessEqual(layout.header_lines, 3)
        self.assertFalse(layout_for(80, 24).side_by_side_diagnostics)
        self.assertTrue(layout_for(120, 32).side_by_side_diagnostics)

    def test_exact_setup_and_migration_confirmations_are_independent(self) -> None:
        setup = begin_confirmation("setup", "a" * 64)
        migration = begin_confirmation("migration", "b" * 64)
        self.assertIsInstance(setup, ConfirmationState)
        self.assertEqual(confirm_exact(setup, "a" * 12).phase, "confirmed")
        refused = confirm_exact(migration, "a" * 12)
        self.assertEqual(refused.phase, "awaiting")
        self.assertIn("does not match", refused.error or "")
        self.assertEqual(confirm_exact(migration, "b" * 12).phase, "confirmed")

    def test_capture_builders_are_deterministic_offline_states(self) -> None:
        for scene in ("entity-runtime", "runtime-messages", "staged-context"):
            self.assertEqual(build_capture_state(scene), build_capture_state(scene))
        entity = build_capture_state("entity-runtime")
        self.assertEqual(
            [segment.invocation_id for segment in conversation_segments(entity.conversation)],
            ["invocation-a1", "invocation-b1", "invocation-a2"],
        )
        self.assertEqual(
            build_capture_state("runtime-messages").active_runtime.activation_state, "dormant"
        )  # type: ignore[union-attr]
        self.assertEqual(
            build_capture_state("staged-context").staged_use.operation, "publish-campaign"
        )  # type: ignore[union-attr]


class FakeRuntimePort:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.auth = RuntimeAuthContext(
            Path("/project"),
            "project-capture",
            "replica-capture",
            "session-1",
            "tui-test",
        )

    def runtime_status(self, address: RuntimeAddress) -> RuntimeDisplay:
        self.calls.append(("runtime_status", address))
        return runtime(address)

    def entity_children(self, request: PageRequest) -> RuntimePageResult:
        self.calls.append(("entity_children", (request.cursor, request.limit)))
        return RuntimePageResult(
            rows=(
                DisplayRow(
                    "entity-b",
                    "Campaign B",
                    "registered · dormant · provider none",
                    ("runtime-b",),
                    CAPTURE_B,
                    "entity-b",
                ),
            ),
            next_cursor=None,
            complete=True,
            limits=("replica-local",),
        )

    def message_page(self, request: PageRequest) -> RuntimePageResult:
        self.calls.append(("message_page", (request.cursor, request.limit)))
        return RuntimePageResult(
            rows=(
                DisplayRow(
                    "message-1",
                    "Campaign A → Campaign B",
                    "pending",
                    ("target dormant", "provider not started"),
                ),
            ),
            next_cursor=None,
            complete=True,
            limits=("replica-local",),
        )

    def projection_why(
        self, request: ProjectionLookupRequest
    ) -> tuple[ProjectionDisplay, StagedUseDisplay | None]:
        self.calls.append(("projection_why", request.invocation_id))
        seeded = build_capture_state("staged-context")
        return seeded.projection, seeded.staged_use  # type: ignore[return-value]

    def invocation_focus(self, request: InvocationFocusRequest) -> RuntimeFocusResult:
        self.calls.append(("invocation_focus", request))
        focused = runtime(CAPTURE_B, entity_id="entity-b", label="Campaign B")
        receipt = FocusReceipt(
            "thread-capture",
            "invocation-b2",
            "invocation-a2",
            focused,
            "prepared",
            None,
        )
        handoff = ConversationItem(
            sequence=4,
            item_id="handoff-b2",
            visible_thread_id="thread-capture",
            invocation_id="invocation-b2",
            predecessor_invocation_id="invocation-a2",
            governing_runtime=CAPTURE_B,
            entity_id="entity-b",
            provider=None,
            provider_version=None,
            native_conversation_id=None,
            native_event_id=None,
            native_event_digest=None,
            kind="handoff",
            actor="counterfoil",
            text="Focus changed to Campaign B; terminal not opened.",
            observed_at="2026-09-22T08:00:04+00:00",
            provider_owned=False,
        )
        return RuntimeFocusResult(receipt, handoff)

    def migration_preview(self) -> RuntimeMigrationPreview:
        self.calls.append(("migration_preview", None))
        return RuntimeMigrationPreview(
            digest="c" * 64,
            summary=(
                "project project-capture · replica replica-capture",
                "3 records · 1 session · no provider",
            ),
            recovery_action="Run counterfoil runtime migrate after resolving the refusal.",
        )

    def migration_apply(self, request: MigrationApplyRequest) -> str:
        self.calls.append(("migration_apply", request.expected_digest))
        return "Migration applied from the exact reviewed digest."


class RuntimeWidgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "state")

    async def test_runtime_workbench_fits_all_target_sizes(self) -> None:
        for size in ((60, 20), (80, 24), (120, 32)):
            state = build_capture_state("entity-runtime")
            app = CounterfoilTui(self.store, runtime_state=state)
            async with app.run_test(size=size) as pilot:
                await pilot.pause()
                self.assertEqual(app.view, "runtime")
                self.assertTrue(app.query_one("#runtime-input", Input).is_on_screen)
                self.assertTrue(app.query_one("#runtime-status").is_on_screen)
                self.assertTrue(app.query_one("#runtime-hint").is_on_screen)
                self.assertEqual(
                    app.query_one("#runtime-side").is_on_screen,
                    size[0] >= 100,
                )
                rendered = app.export_screenshot()
                self.assertIn("invocation-a1", rendered)
                self.assertIn("invocation-b1", rendered)
                self.assertIn("invocation-a2", rendered)

    async def test_diagnostics_use_read_ports_and_entity_enter_changes_focus_once(self) -> None:
        port = FakeRuntimePort()
        app = CounterfoilTui(
            self.store,
            runtime_state=build_capture_state("entity-runtime"),
            runtime_services=port,
        )
        async with app.run_test(size=(80, 24)) as pilot:
            field = app.query_one("#runtime-input", Input)
            field.value = "/messages"
            await pilot.press("enter")
            self.assertIn(
                "provider not started", str(app.query_one("#runtime-detail").render())
            )
            field.value = "/entity"
            await pilot.press("enter")
            listing = app.query_one("#runtime-list", OptionList)
            self.assertEqual(listing.option_count, 1)
            listing.focus()
            await pilot.press("enter")
            self.assertEqual(app.runtime_state.active_invocation_id, "invocation-b2")
            self.assertEqual(
                [name for name, _value in port.calls],
                ["message_page", "entity_children", "invocation_focus"],
            )
            focus = port.calls[-1][1]
            self.assertIsInstance(focus, InvocationFocusRequest)
            self.assertEqual(
                focus.as_dict(),  # type: ignore[union-attr]
                {
                    "schema": "counterfoil-runtime-focus-request-v1",
                    "project_id": "project-capture",
                    "replica_id": "replica-capture",
                    "invocation_id": "invocation-a2",
                    "target_runtime_id": "runtime-b",
                    "target_entity_id": "entity-b",
                    "expected_revision": 0,
                    "retry_key": "tui-focus-6",
                },
            )

    async def test_migration_uses_its_own_exact_confirmation(self) -> None:
        port = FakeRuntimePort()
        app = CounterfoilTui(
            self.store,
            runtime_state=build_capture_state("entity-runtime"),
            runtime_services=port,
        )
        async with app.run_test(size=(60, 20)) as pilot:
            app._open_runtime_panel("runtime")
            app.query_one("#runtime-scroll").focus()
            await pilot.press("m")
            self.assertEqual(app.runtime_confirmation.operation, "migration")
            await pilot.press("a")
            field = app.query_one("#runtime-confirm", Input)
            field.value = "a" * 12
            await pilot.press("enter")
            self.assertEqual(
                [name for name, _value in port.calls],
                ["runtime_status", "migration_preview"],
            )
            field.value = "c" * 12
            await pilot.press("enter")
            self.assertEqual(port.calls[-1], ("migration_apply", "c" * 64))
            self.assertIn("Migration applied", str(app.query_one("#runtime-notice").render()))


if __name__ == "__main__":
    unittest.main()
