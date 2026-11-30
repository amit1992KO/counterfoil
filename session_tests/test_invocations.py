"""Immutable invocation attribution independent of provider-owned sessions."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from counterfoil_session.invocations import (
    FocusChangeRequest,
    InvocationService,
    InvocationState,
    MemoryInvocationLedger,
    OpenInvocationRequest,
    ProjectionReference,
    RuntimeStoreInvocationLedger,
    TerminalReconciliationOutcome,
)
from counterfoil_session.projection import ProjectionBuilder
from counterfoil_session.runtime_contracts import (
    InvocationPrincipal,
    ProjectionRequest,
    RecordScope,
    RuntimeAddress,
)
from counterfoil_session.runtime_registry import RuntimeRegistry
from counterfoil_session.runtime_store import RuntimeStore


def _reserve_terminal_process(
    database_path: str,
    ready: object,
    start: object,
    results: object,
    token: str,
) -> None:
    store = RuntimeStore(Path(database_path), "project", "replica")
    service = InvocationService(
        RuntimeStoreInvocationLedger(store),
        clock=lambda: "2026-09-22T08:00:00+00:00",
    )
    ready.put(True)  # type: ignore[attr-defined]
    start.wait(timeout=10)  # type: ignore[attr-defined]
    try:
        reservation = service.begin_terminal_handoff(
            "invocation-a1",
            expected_revision=0,
            retry_key="terminal-a1",
            handoff_digest="b" * 64,
            acquisition_token=token,
            evidence_json='{"schema":"terminal-handoff-evidence-v1"}',
        )
        results.put(  # type: ignore[attr-defined]
            (reservation.acquired, reservation.acquisition_token, None)
        )
    except BaseException as exc:
        results.put((False, None, repr(exc)))  # type: ignore[attr-defined]


class InvocationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.address_a = RuntimeAddress("project", "replica", "runtime-a")
        self.address_b = RuntimeAddress("project", "replica", "runtime-b")
        self.ledger = MemoryInvocationLedger()
        self.service = InvocationService(
            self.ledger,
            clock=lambda: "2026-09-22T08:00:00+00:00",
        )

    def projection(
        self,
        invocation_id: str,
        address: RuntimeAddress,
        *,
        projection_id: str,
        digest: str,
        path: str,
        agent_id: str = "agent-a",
        work_ref: str = "work-1",
    ) -> ProjectionReference:
        return ProjectionReference(
            invocation_id=invocation_id,
            runtime=address,
            projection_id=projection_id,
            path=path,
            digest=digest,
            byte_count=12,
            agent_id=agent_id,
            work_ref=work_ref,
        )

    def test_open_keeps_one_governing_runtime_and_provider_identity_unknown(self) -> None:
        projection = self.projection(
            "invocation-a1",
            self.address_a,
            projection_id="projection-a1",
            digest="a" * 64,
            path="/tmp/projection-a1.txt",
        )

        receipt = self.service.open(
            OpenInvocationRequest(
                retry_key="open-a1",
                visible_thread_id="thread-1",
                projection=projection,
            )
        )

        self.assertEqual(receipt.runtime, self.address_a)
        self.assertEqual(receipt.projection, projection)
        self.assertEqual(receipt.invocation_id, "invocation-a1")
        self.assertEqual(receipt.agent_id, "agent-a")
        self.assertEqual(receipt.work_ref, "work-1")
        self.assertIsNone(receipt.provider)
        self.assertIsNone(receipt.provider_version)
        self.assertIsNone(receipt.provider_session_id)
        self.assertEqual(receipt.state, InvocationState.PREPARED)
        self.assertEqual(type(receipt).from_dict(receipt.as_dict()), receipt)
        with self.assertRaises(FrozenInstanceError):
            receipt.invocation_id = "changed"  # type: ignore[misc]

    def test_open_is_idempotent_and_rejects_retry_content_conflict(self) -> None:
        request = OpenInvocationRequest(
            retry_key="open-a1",
            visible_thread_id="thread-1",
            projection=self.projection(
                "invocation-a1",
                self.address_a,
                projection_id="projection-a1",
                digest="a" * 64,
                path="/tmp/projection-a1.txt",
            ),
        )

        first = self.service.open(request)
        replay = self.service.open(request)

        self.assertIs(replay, first)
        with self.assertRaisesRegex(ValueError, "retry key content conflict"):
            self.service.open(
                OpenInvocationRequest(
                    retry_key="open-a1",
                    visible_thread_id="thread-1",
                    projection=self.projection(
                        "invocation-a2",
                        self.address_a,
                        projection_id="projection-a2",
                        digest="b" * 64,
                        path="/tmp/projection-a2.txt",
                    ),
                )
            )

    def test_focus_change_checkpoints_old_and_creates_new_attribution(self) -> None:
        first = self.service.open(
            OpenInvocationRequest(
                retry_key="open-a1",
                visible_thread_id="thread-1",
                projection=self.projection(
                    "invocation-a1",
                    self.address_a,
                    projection_id="projection-a1",
                    digest="a" * 64,
                    path="/tmp/private-a-sentinel.txt",
                ),
            )
        )
        request = FocusChangeRequest(
            retry_key="focus-b1",
            current_invocation_id=first.invocation_id,
            expected_revision=first.revision,
            reason="operator-focus-change",
            projection=self.projection(
                "invocation-b1",
                self.address_b,
                projection_id="projection-b1",
                digest="b" * 64,
                path="/tmp/projection-b1.txt",
                agent_id="agent-b",
                work_ref="work-b",
            ),
        )

        new = self.service.change_focus(request)
        replay = self.service.change_focus(request)
        old = self.service.get("invocation-a1")

        self.assertEqual(old.state, InvocationState.CHECKPOINTED)
        self.assertEqual(old.checkpoint_reason, "operator-focus-change")
        self.assertEqual(new.runtime, self.address_b)
        self.assertEqual(new.predecessor_invocation_id, "invocation-a1")
        self.assertEqual(new.visible_thread_id, "thread-1")
        self.assertEqual(new.state, InvocationState.PREPARED)
        self.assertIs(replay, new)
        self.assertNotIn("private-a-sentinel", repr(new.as_dict()))

    def test_checkpoint_and_completion_are_revision_checked_and_idempotent(self) -> None:
        opened = self.service.open(
            OpenInvocationRequest(
                retry_key="open-a1",
                visible_thread_id="thread-1",
                projection=self.projection(
                    "invocation-a1",
                    self.address_a,
                    projection_id="projection-a1",
                    digest="a" * 64,
                    path="/tmp/projection-a1.txt",
                ),
            )
        )

        completed = self.service.complete(
            opened.invocation_id,
            expected_revision=opened.revision,
            retry_key="complete-a1",
            result_ref="result:1",
        )
        replay = self.service.complete(
            opened.invocation_id,
            expected_revision=opened.revision,
            retry_key="complete-a1",
            result_ref="result:1",
        )

        self.assertEqual(completed.state, InvocationState.COMPLETED)
        self.assertEqual(completed.result_ref, "result:1")
        self.assertIs(replay, completed)
        self.assertEqual(self.service.current_for_thread("thread-1"), completed)
        with self.assertRaisesRegex(ValueError, "terminal"):
            self.service.checkpoint(
                opened.invocation_id,
                expected_revision=completed.revision,
                retry_key="checkpoint-after-complete",
                reason="late",
            )

    def test_terminal_reservation_has_one_atomic_owner_and_uncertainty_is_frozen(self) -> None:
        opened = self.service.open(
            OpenInvocationRequest(
                retry_key="open-a1",
                visible_thread_id="thread-1",
                projection=self.projection(
                    "invocation-a1",
                    self.address_a,
                    projection_id="projection-a1",
                    digest="a" * 64,
                    path="/tmp/projection-a1.txt",
                ),
            )
        )

        first = self.service.begin_terminal_handoff(
            opened.invocation_id,
            expected_revision=opened.revision,
            retry_key="terminal-a1",
            handoff_digest="b" * 64,
            acquisition_token="owner-one",
            evidence_json='{"schema":"terminal-handoff-evidence-v1"}',
        )
        replay = self.service.begin_terminal_handoff(
            opened.invocation_id,
            expected_revision=opened.revision,
            retry_key="terminal-a1",
            handoff_digest="b" * 64,
            acquisition_token="owner-two",
            evidence_json='{"schema":"terminal-handoff-evidence-v1"}',
        )

        self.assertTrue(first.acquired)
        self.assertEqual(first.acquisition_token, "owner-one")
        self.assertFalse(replay.acquired)
        self.assertEqual(replay.acquisition_token, "owner-one")
        uncertain = self.service.mark_terminal_uncertain(
            opened.invocation_id,
            expected_revision=first.receipt.revision,
            retry_key="terminal-a1",
            acquisition_token="owner-one",
        )
        with self.assertRaisesRegex(ValueError, "uncertain"):
            self.service.checkpoint(
                opened.invocation_id,
                expected_revision=uncertain.revision,
                retry_key="checkpoint-a1",
            )
        with self.assertRaisesRegex(ValueError, "uncertain"):
            self.service.complete(
                opened.invocation_id,
                expected_revision=uncertain.revision,
                retry_key="complete-a1",
                result_ref="result:invalid",
            )
        reconciled = self.service.reconcile_terminal_handoff(
            opened.invocation_id,
            expected_revision=uncertain.revision,
            retry_key="reconcile-a1",
            outcome=TerminalReconciliationOutcome.ABANDONED,
            evidence_ref="operator:confirmed-no-terminal",
        )
        self.assertEqual(reconciled.state, InvocationState.PREPARED)
        self.assertEqual(
            reconciled.terminal_reconciliation_ref,
            "operator:confirmed-no-terminal",
        )

    def test_projection_authority_must_match_invocation_and_runtime(self) -> None:
        with self.assertRaisesRegex(ValueError, "absolute"):
            self.projection(
                "invocation-a1",
                self.address_a,
                projection_id="projection-a1",
                digest="a" * 64,
                path="relative.txt",
            )
        with self.assertRaisesRegex(ValueError, "same project replica"):
            first = self.service.open(
                OpenInvocationRequest(
                    retry_key="open-a1",
                    visible_thread_id="thread-1",
                    projection=self.projection(
                        "invocation-a1",
                        self.address_a,
                        projection_id="projection-a1",
                        digest="a" * 64,
                        path="/tmp/projection-a1.txt",
                    ),
                )
            )
            self.service.change_focus(
                FocusChangeRequest(
                    retry_key="focus-foreign",
                    current_invocation_id=first.invocation_id,
                    expected_revision=first.revision,
                    reason="operator-focus-change",
                    projection=self.projection(
                        "invocation-foreign",
                        RuntimeAddress("other", "replica", "runtime"),
                        projection_id="projection-foreign",
                        digest="c" * 64,
                        path="/tmp/projection-foreign.txt",
                    ),
                )
            )


class DurableInvocationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = RuntimeStore(self.root / "runtime-v2.db", "project", "replica")
        self.store.initialize_empty_for_migration()
        self.project = RuntimeAddress("project", "replica", "runtime:replica")
        self.address_a = RuntimeAddress("project", "replica", "runtime-a")
        self.address_b = RuntimeAddress("project", "replica", "runtime-b")
        with self.store.transaction(write=True) as database:
            database.executemany(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        self.project.runtime_id,
                        "project",
                        "project",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-22T00:00:00+00:00",
                    ),
                    (
                        self.address_a.runtime_id,
                        "entity-a",
                        "entity",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-22T00:00:00+00:00",
                    ),
                    (
                        self.address_b.runtime_id,
                        "entity-b",
                        "entity",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-22T00:00:00+00:00",
                    ),
                ),
            )
            database.executemany(
                "INSERT INTO runtime_structure VALUES (?, ?, ?, 0)",
                (
                    (self.address_a.runtime_id, self.project.runtime_id, 1),
                    (self.address_b.runtime_id, self.project.runtime_id, 2),
                ),
            )
        RuntimeRegistry(self.store)

    def projection(
        self,
        invocation_id: str,
        address: RuntimeAddress,
        agent_id: str,
    ) -> tuple[ProjectionReference, object]:
        principal = InvocationPrincipal(
            agent_id=agent_id,
            invocation_id=invocation_id,
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one",),
        )
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(database, address, principal)
        view = self.store.for_invocation(address, principal)
        built = ProjectionBuilder().build(
            view,
            ProjectionRequest(
                runtime=address,
                agent_id=agent_id,
                work_ref=f"work-{agent_id}",
                purpose="continue work",
                input_byte_budget=10_000,
            ),
        )
        path = self.root / ".counterfoil" / "projections" / f"{invocation_id}.txt"
        reference = ProjectionReference.materialize(built, path)
        return reference, view

    def service(self) -> InvocationService:
        return InvocationService(
            RuntimeStoreInvocationLedger(self.store),
            clock=lambda: "2026-09-22T08:00:00+00:00",
        )

    def test_runtime_store_ledger_survives_restart_and_keeps_current_focus(self) -> None:
        projection_a, _view_a = self.projection("invocation-a1", self.address_a, "agent-a")
        request = OpenInvocationRequest(
            retry_key="open-a1",
            visible_thread_id="thread-1",
            projection=projection_a,
        )
        first = self.service().open(request)

        restarted = self.service()
        self.assertEqual(restarted.get(first.invocation_id), first)
        self.assertEqual(restarted.open(request), first)
        self.assertEqual(restarted.current_for_thread("thread-1"), first)

        projection_b, _view_b = self.projection("invocation-b1", self.address_b, "agent-b")
        focused = restarted.change_focus(
            FocusChangeRequest(
                retry_key="focus-b1",
                current_invocation_id=first.invocation_id,
                expected_revision=first.revision,
                reason="operator-focus-change",
                projection=projection_b,
            )
        )

        reopened = self.service()
        self.assertEqual(
            reopened.get(first.invocation_id).state,
            InvocationState.CHECKPOINTED,
        )
        self.assertEqual(reopened.current_for_thread("thread-1"), focused)

    def test_focus_rolls_back_when_new_projection_is_not_task7_persisted(self) -> None:
        projection_a, _view_a = self.projection("invocation-a1", self.address_a, "agent-a")
        service = self.service()
        first = service.open(OpenInvocationRequest("open-a1", "thread-1", projection_a))
        missing = ProjectionReference(
            invocation_id="invocation-b1",
            runtime=self.address_b,
            projection_id="projection-missing",
            path=str(self.root / "missing.txt"),
            digest=hashlib.sha256(b"missing").hexdigest(),
            byte_count=7,
            agent_id="agent-b",
            work_ref="work-agent-b",
        )

        with self.assertRaisesRegex(ValueError, "persisted projection"):
            service.change_focus(
                FocusChangeRequest(
                    retry_key="focus-b1",
                    current_invocation_id=first.invocation_id,
                    expected_revision=first.revision,
                    reason="operator-focus-change",
                    projection=missing,
                )
            )

        self.assertEqual(service.get(first.invocation_id), first)
        self.assertEqual(service.current_for_thread("thread-1"), first)

    def test_materialized_projection_uses_exact_task7_bytes_and_private_mode(self) -> None:
        reference, view = self.projection("invocation-a1", self.address_a, "agent-a")
        built = view.get_projection(reference.projection_id, reference.digest)
        path = Path(reference.path)

        self.assertEqual(path.read_bytes(), built.prompt.encode("utf-8"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(reference.byte_count, len(built.prompt.encode("utf-8")))
        self.assertEqual(reference.digest, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_additive_unrelated_index_does_not_invalidate_ledger_schema(self) -> None:
        RuntimeStoreInvocationLedger(self.store)

    def test_runtime_store_terminal_acquisition_has_one_cross_process_owner(self) -> None:
        projection, _view = self.projection("invocation-a1", self.address_a, "agent-a")
        self.service().open(OpenInvocationRequest("open-a1", "thread-1", projection))
        context = multiprocessing.get_context("spawn")
        ready = context.Queue()
        results = context.Queue()
        start = context.Event()
        processes = tuple(
            context.Process(
                target=_reserve_terminal_process,
                args=(str(self.store.path), ready, start, results, f"owner-{index}"),
            )
            for index in (1, 2)
        )
        for process in processes:
            process.start()
        try:
            self.assertTrue(ready.get(timeout=10))
            self.assertTrue(ready.get(timeout=10))
            start.set()
            observed = (results.get(timeout=10), results.get(timeout=10))
        finally:
            start.set()
            for process in processes:
                process.join(timeout=10)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

        self.assertEqual([item[0] for item in observed].count(True), 1)
        self.assertEqual({item[1] for item in observed}, {observed[0][1]})
        self.assertEqual({item[2] for item in observed}, {None})
        with self.store.transaction(write=True) as database:
            database.execute(
                "CREATE INDEX task8_test_extra_receipt_index "
                "ON runtime_invocation_receipts(state, invocation_id)"
            )

        RuntimeStoreInvocationLedger(self.store)


if __name__ == "__main__":
    unittest.main()
