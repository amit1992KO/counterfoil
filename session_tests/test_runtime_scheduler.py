from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.owner_adapters import LocalOwnerAdapter
from counterfoil_session.runtime import RuntimeManager
from counterfoil_session.runtime_contracts import MessageEnvelope, MessageKind, RuntimeAddress
from counterfoil_session.runtime_cutover import CUTOVER_META_KEY, CUTOVER_META_VALUE
from counterfoil_session.runtime_messages import MessageService
from counterfoil_session.runtime_registry import RuntimeRegistry
from counterfoil_session.runtime_store import RuntimeStore


class MutableClock:
    def __init__(self, current: float) -> None:
        self.current = current

    def __call__(self) -> float:
        return self.current


class RuntimeFixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = RuntimeStore(self.root / "runtime-v2.db", "project-one", "replica-one")
        self.store.initialize_empty_for_migration()
        self.project_runtime_id = "runtime:replica-one"
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    self.project_runtime_id,
                    "project-one",
                    "project",
                    json.dumps({"manifest": ".counterfoil/project.json"}),
                    "active",
                    "2026-09-22T00:00:00+00:00",
                ),
            )
        self.registry = RuntimeRegistry(self.store)
        self.owner = LocalOwnerAdapter(self.store)
        self.source = self.registry.register_entity(
            entity_id="entity-source",
            parent_runtime_id=self.project_runtime_id,
            owner=self.owner,
            retry_key="create-source",
        )
        self.target = self.registry.register_entity(
            entity_id="entity-target",
            parent_runtime_id=self.project_runtime_id,
            owner=self.owner,
            retry_key="create-target",
        )
        self.messages = MessageService(
            self.store,
            self.registry,
            owners={self.owner.owner_ref: self.owner},
        )

    def enqueue_event(
        self,
        *,
        message_id: str = "message-one",
        payload: dict[str, object] | None = None,
    ) -> MessageEnvelope:
        envelope = MessageEnvelope.new(
            message_id=message_id,
            retry_key=f"retry:{message_id}",
            source=self.source.runtime,
            target=self.target.runtime,
            source_entity_id=self.source.entity_id,
            target_entity_id=self.target.entity_id,
            kind=MessageKind.EVENT,
            payload=payload or {"event": "updated"},
        )
        self.messages.enqueue(envelope)
        return envelope

    def enqueue_command(
        self,
        *,
        message_id: str = "command-one",
        payload: dict[str, object] | None = None,
    ) -> MessageEnvelope:
        if payload is None:
            payload = {
                "operation": "put-record",
                "basis": "reviewed parent maintenance",
                "expected_structural_revision": self.registry.structural_revision(),
                "record": {
                    "id": "shared-record",
                    "runtime_id": self.target.runtime.runtime_id,
                    "expected_revision": 0,
                    "retry_key": "effect:shared-record:0",
                    "scope": "entity-specific",
                    "semantic_class": "information",
                    "provenance": ["message:runtime-scheduler-test"],
                    "applicability": {},
                    "uncertainty": [],
                    "corrections": [],
                    "owner_ref": self.owner.owner_ref,
                    "agent_id": None,
                    "body": {"kind": "note", "value": "sibling request"},
                },
            }
        envelope = MessageEnvelope.new(
            message_id=message_id,
            retry_key=f"retry:{message_id}",
            source=self.source.runtime,
            target=self.target.runtime,
            source_entity_id=self.source.entity_id,
            target_entity_id=self.target.entity_id,
            kind=MessageKind.COMMAND,
            payload=payload,
        )
        self.messages.enqueue(envelope)
        return envelope


class RuntimeActivationTests(RuntimeFixture):
    def test_activation_is_targeted_bounded_and_dormant_rows_start_nothing(self) -> None:
        with self.store.transaction(write=True) as database:
            database.executemany(
                "INSERT INTO runtime_entities VALUES (?, ?, 'evergreen', '{}', "
                "'dormant', '2026-09-22T00:00:00+00:00')",
                (
                    (f"runtime:dormant:{number}", f"entity:dormant:{number}")
                    for number in range(100_000)
                ),
            )
            for number in range(4):
                database.execute(
                    "INSERT INTO runtime_records("
                    "id, revision, runtime_id, scope, semantic_class, provenance, "
                    "applicability, uncertainty, corrections, legacy, body, recorded_at"
                    ") VALUES (?, 1, ?, 'entity-specific', 'information', '[]', '{}', "
                    "'[]', '[]', NULL, ?, '2026-09-22T00:00:00+00:00')",
                    (
                        f"record:{number}",
                        self.target.runtime.runtime_id,
                        json.dumps({"kind": "note", "number": number}),
                    ),
                )
                sequence = database.execute("SELECT last_insert_rowid()").fetchone()[0]
                database.execute(
                    "INSERT INTO runtime_heads VALUES (?, 1, ?, 'entity-specific', "
                    "'information', ?)",
                    (f"record:{number}", self.target.runtime.runtime_id, sequence),
                )
        self.enqueue_event()
        manager = RuntimeManager(
            self.store,
            self.registry,
            self.messages,
            head_limit=2,
            pending_limit=1,
        )

        with patch("subprocess.Popen") as process:
            runtime = manager.activate(self.target.runtime)

        self.assertEqual(manager.active_count, 1)
        self.assertEqual(runtime.address, self.target.runtime)
        self.assertEqual(
            tuple(head.record_id for head in runtime.heads),
            ("record:0", "record:1"),
        )
        self.assertFalse(runtime.heads_complete)
        self.assertEqual(tuple(work.work_id for work in runtime.pending_work), ("message-one",))
        self.assertFalse(process.called)

    def test_release_persists_before_eviction_and_reactivation_has_no_transient_leak(
        self,
    ) -> None:
        manager = RuntimeManager(self.store, self.registry, self.messages)
        first = manager.activate(self.target.runtime)
        self.assertIs(manager.activate(self.target.runtime), first)
        first.note_transient("private", {"mutable": ["sentinel"]})

        manager.release(self.target.runtime)
        self.assertEqual(manager.active_count, 1)
        self.assertTrue(first.is_active)
        manager.release(self.target.runtime)
        second = manager.activate(self.target.runtime)

        self.assertIsNot(second, first)
        self.assertEqual(second.address, first.address)
        self.assertNotIn("private", second.transient)
        self.assertIsNotNone(second.restored_checkpoint)
        assert second.restored_checkpoint is not None
        self.assertEqual(second.restored_checkpoint.state["last_message_id"], None)

    def test_failed_checkpoint_keeps_actor_active_and_cached(self) -> None:
        manager = RuntimeManager(self.store, self.registry, self.messages)
        runtime = manager.activate(self.target.runtime)

        with (
            patch.object(
                self.store, "save_runtime_checkpoint", side_effect=RuntimeError("disk")
            ),
            self.assertRaisesRegex(RuntimeError, "disk"),
        ):
            manager.release(self.target.runtime)

        self.assertEqual(manager.active_count, 1)
        self.assertTrue(runtime.is_active)
        self.assertIs(manager.activate(self.target.runtime), runtime)

    def test_cache_hit_revalidates_migration_journal_and_cutover_identity(self) -> None:
        manager = RuntimeManager(self.store, self.registry, self.messages)
        manager.activate(self.target.runtime)
        journal = self.store.path.parent / ".runtime-migration.json"
        journal.write_text("{}")

        with self.assertRaisesRegex(ValueError, "migration is incomplete"):
            manager.activate(self.target.runtime)

        journal.unlink()
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_meta(key, value) VALUES (?, ?)",
                (CUTOVER_META_KEY, CUTOVER_META_VALUE),
            )
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            manager.activate(self.target.runtime)

    def test_cache_hit_revalidates_registration_tombstone_and_runtime_state(self) -> None:
        manager = RuntimeManager(self.store, self.registry, self.messages)
        manager.activate(self.target.runtime)
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_registrations SET state='prepared' WHERE runtime_id=?",
                (self.target.runtime.runtime_id,),
            )
        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            manager.activate(self.target.runtime)

        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_registrations SET state='runtime-registered' "
                "WHERE runtime_id=?",
                (self.target.runtime.runtime_id,),
            )
        self.registry.tombstone(
            self.target.runtime.runtime_id,
            expected_structural_revision=self.registry.structural_revision(),
        )
        with self.assertRaisesRegex(ValueError, "tombstoned"):
            manager.activate(self.target.runtime)

        self.registry.restore(
            self.target.runtime.runtime_id,
            expected_structural_revision=self.registry.structural_revision(),
        )
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='unavailable' WHERE runtime_id=?",
                (self.target.runtime.runtime_id,),
            )
        with self.assertRaisesRegex(ValueError, "unavailable"):
            manager.activate(self.target.runtime)

    def test_one_release_cannot_invalidate_another_active_acquisition(self) -> None:
        envelope = self.enqueue_event()
        claimed = self.messages.claim_next("worker-one", now_at=100.0)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        manager = RuntimeManager(self.store, self.registry, self.messages)
        first = manager.activate(self.target.runtime)
        second = manager.activate(self.target.runtime)

        manager.release(self.target.runtime)
        handled = second.handle_message(claimed, "worker-one", now_at=100.0)
        manager.release(self.target.runtime)

        self.assertIs(first, second)
        self.assertEqual(handled.state.value, "resolved")
        self.assertEqual(handled.envelope.message_id, envelope.message_id)
        self.assertEqual(manager.active_count, 0)

    def test_exactly_full_mailbox_reports_omitted_provider_work(self) -> None:
        self.enqueue_event()
        self.store.save_provider_work(
            self.target.runtime,
            "provider-one",
            {"requires_provider": True, "source": "validated-handler"},
        )
        manager = RuntimeManager(
            self.store,
            self.registry,
            self.messages,
            pending_limit=1,
        )

        runtime = manager.activate(self.target.runtime)

        self.assertEqual(tuple(work.work_id for work in runtime.pending_work), ("message-one",))
        self.assertFalse(runtime.pending_work_complete)

    def test_activation_refuses_wrong_replica_incomplete_tombstoned_and_unavailable(
        self,
    ) -> None:
        manager = RuntimeManager(self.store, self.registry, self.messages)
        wrong = RuntimeAddress("project-one", "replica-two", self.target.runtime.runtime_id)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            manager.activate(wrong)

        incomplete_id = "runtime:incomplete"
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_registrations VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)",
                (
                    "create-incomplete",
                    "entity-incomplete",
                    incomplete_id,
                    self.project_runtime_id,
                    self.owner.owner_ref,
                    "prepared",
                    "2026-09-22T00:00:00+00:00",
                    "2026-09-22T00:00:00+00:00",
                ),
            )
        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            manager.activate(RuntimeAddress("project-one", "replica-one", incomplete_id))

        self.registry.tombstone(
            self.target.runtime.runtime_id,
            expected_structural_revision=self.registry.structural_revision(),
        )
        with self.assertRaisesRegex(ValueError, "tombstoned"):
            manager.activate(self.target.runtime)
        self.registry.restore(
            self.target.runtime.runtime_id,
            expected_structural_revision=self.registry.structural_revision(),
        )
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='unavailable' WHERE runtime_id=?",
                (self.target.runtime.runtime_id,),
            )
        with self.assertRaisesRegex(ValueError, "unavailable"):
            manager.activate(self.target.runtime)

    def test_activation_validates_limits_without_accepting_bool(self) -> None:
        for value in (True, 0, -1, 1_001):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "limit"):
                RuntimeManager(
                    self.store,
                    self.registry,
                    self.messages,
                    head_limit=value,  # type: ignore[arg-type]
                )


class SchedulerRecoveryTests(RuntimeFixture):
    def scheduler(self, *, clock: MutableClock | None = None, handler=None):
        from counterfoil_session.runtime_scheduler import RuntimeScheduler

        options = {} if handler is None else {"handler": handler}
        manager = RuntimeManager(self.store, self.registry, self.messages, **options)
        return RuntimeScheduler(
            manager,
            self.messages,
            lease_owner="scheduler:test",
            clock=clock or MutableClock(100.0),
        )

    def reopen(self, *, lease_seconds: float = 30.0) -> None:
        self.store = RuntimeStore(self.store.path, "project-one", "replica-one")
        self.registry = RuntimeRegistry(self.store)
        self.owner = LocalOwnerAdapter(self.store)
        self.messages = MessageService(
            self.store,
            self.registry,
            lease_seconds=lease_seconds,
            owners={self.owner.owner_ref: self.owner},
        )

    def test_restart_recovers_preclaim_work_once_without_a_provider(self) -> None:
        envelope = self.enqueue_event()
        self.reopen()
        scheduler = self.scheduler()

        with (
            patch("counterfoil_session.launch.launch") as launch,
            patch("subprocess.Popen") as process,
        ):
            recovered = scheduler.recover()
            duplicate = scheduler.recover()

        self.assertEqual(recovered.processed, 1)
        self.assertEqual(recovered.terminal_count, 1)
        self.assertTrue(recovered.recovered)
        self.assertEqual(recovered.receipts[0].envelope.message_id, envelope.message_id)
        self.assertEqual(recovered.receipts[0].state.value, "resolved")
        self.assertEqual(duplicate.processed, 0)
        self.assertFalse(launch.called)
        self.assertFalse(process.called)

    def test_expired_abandoned_lease_is_recovered_after_restart(self) -> None:
        envelope = self.enqueue_event()
        self.messages = MessageService(
            self.store,
            self.registry,
            lease_seconds=5.0,
            owners={self.owner.owner_ref: self.owner},
        )
        self.assertIsNotNone(self.messages.claim_next("crashed-worker", now_at=100.0))
        self.reopen(lease_seconds=5.0)

        recovered = self.scheduler(clock=MutableClock(106.0)).recover()

        self.assertEqual(recovered.processed, 1)
        self.assertEqual(recovered.receipts[0].envelope.message_id, envelope.message_id)
        self.assertEqual(recovered.receipts[0].attempt_count, 2)

    def test_drain_is_bounded_and_duplicate_terminal_work_is_idempotent(self) -> None:
        for number in range(3):
            self.enqueue_event(message_id=f"message-{number}")
        scheduler = self.scheduler()

        first = scheduler.drain(limit=2)
        second = scheduler.drain(limit=2)
        third = scheduler.drain(limit=2)

        self.assertEqual(first.processed, 2)
        self.assertEqual(second.processed, 1)
        self.assertEqual(third.processed, 0)
        self.assertEqual(
            tuple(receipt.envelope.message_id for receipt in first.receipts),
            ("message-0", "message-1"),
        )

    def test_unavailable_host_stays_pending(self) -> None:
        envelope = self.enqueue_event()
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='unavailable' WHERE runtime_id=?",
                (self.target.runtime.runtime_id,),
            )

        receipt = self.scheduler().drain()

        self.assertEqual(receipt.processed, 0)
        self.assertEqual(self.messages.get(envelope.message_id).state.value, "pending")

    def test_requires_provider_is_durable_terminal_work_without_launch(self) -> None:
        from counterfoil_session.runtime import MessageHandlingOutcome

        envelope = self.enqueue_event(payload={"operation": "draft-analysis"})
        scheduler = self.scheduler(
            handler=lambda _receipt: MessageHandlingOutcome(
                result={"operation": "draft-analysis"},
                requires_provider=True,
            )
        )

        with (
            patch("counterfoil_session.launch.launch") as launch,
            patch("subprocess.Popen") as process,
        ):
            drained = scheduler.drain()

        self.assertEqual(drained.processed, 1)
        self.assertEqual(drained.provider_required, (envelope.message_id,))
        self.assertEqual(drained.receipts[0].result["status"], "requires-provider")
        durable = self.store.get_provider_work(envelope.message_id)
        self.assertIsNotNone(durable)
        assert durable is not None
        self.assertEqual(durable["runtime_id"], self.target.runtime.runtime_id)
        self.assertEqual(durable["state"], "requires-provider")
        self.assertFalse(launch.called)
        self.assertFalse(process.called)

        self.reopen()
        self.assertIsNotNone(self.store.get_provider_work(envelope.message_id))
        self.assertEqual(self.scheduler().recover().processed, 0)

    def test_raw_provider_flag_without_handler_outcome_stays_local(self) -> None:
        envelope = self.enqueue_event(payload={"requires_provider": True})

        drained = self.scheduler().drain()

        self.assertEqual(drained.provider_required, ())
        self.assertEqual(drained.receipts[0].result["status"], "handled")
        self.assertIsNone(self.store.get_provider_work(envelope.message_id))

    def test_malformed_command_cannot_stage_raw_provider_request(self) -> None:
        envelope = self.enqueue_command(payload={"requires_provider": True})

        drained = self.scheduler().drain()

        self.assertEqual(drained.receipts[0].state.value, "refused")
        self.assertEqual(drained.receipts[0].refusal_reason, "policy-refused")
        self.assertEqual(drained.provider_required, ())
        self.assertIsNone(self.store.get_provider_work(envelope.message_id))

    def test_sibling_command_authority_runs_before_provider_handler(self) -> None:
        from counterfoil_session.runtime import MessageHandlingOutcome

        envelope = self.enqueue_command()
        scheduler = self.scheduler(
            handler=lambda _receipt: MessageHandlingOutcome(
                result={"operation": "draft-analysis"},
                requires_provider=True,
            )
        )

        drained = scheduler.drain()

        self.assertEqual(drained.receipts[0].state.value, "refused")
        self.assertEqual(drained.receipts[0].refusal_reason, "stale-parent")
        self.assertEqual(drained.provider_required, ())
        self.assertIsNone(self.store.get_provider_work(envelope.message_id))

    def test_transient_handler_failure_releases_actor_for_lease_recovery(self) -> None:
        from counterfoil_session.runtime import MessageHandlingOutcome

        attempts = 0

        def transient_handler(_receipt):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("transient handler failure")
            return MessageHandlingOutcome(result={"attempt": attempts})

        self.enqueue_event()
        clock = MutableClock(100.0)
        scheduler = self.scheduler(clock=clock, handler=transient_handler)

        with self.assertRaisesRegex(RuntimeError, "transient handler failure"):
            scheduler.drain()
        self.assertEqual(scheduler.manager.active_count, 0)
        clock.current = 131.0

        recovered = scheduler.drain()

        self.assertEqual(recovered.processed, 1)
        self.assertEqual(recovered.receipts[0].attempt_count, 2)
        self.assertEqual(scheduler.manager.active_count, 0)

    def test_drain_rejects_bool_nonpositive_and_over_bound_limits(self) -> None:
        scheduler = self.scheduler()
        for value in (True, 0, -1, 1_001):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "limit"):
                scheduler.drain(limit=value)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
