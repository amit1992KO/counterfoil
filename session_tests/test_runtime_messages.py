from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from astra_session.owner_adapters import (
    LocalOwnerAdapter,
    OwnerCreateRequest,
    OwnerRecord,
)
from astra_session.runtime_contracts import (
    CrossReplicaEnvelope,
    MessageEnvelope,
    MessageKind,
    MessageState,
    RecordPin,
    RuntimeAddress,
)
from astra_session.runtime_messages import MessageService
from astra_session.runtime_registry import RuntimeRegistry
from astra_session.runtime_store import RuntimeStore


def _digest(value: object) -> str:
    encoded = json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class MessagingFixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = RuntimeStore(
            self.root / "runtime-v2.db",
            project_id="project-one",
            replica_id="replica-one",
        )
        self.store.initialize_empty_for_migration()
        self.project_runtime_id = "runtime:replica-one"
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    self.project_runtime_id,
                    "project-one",
                    "project",
                    json.dumps({"manifest": ".astra/project.json"}),
                    "active",
                    "2026-09-21T00:00:00+00:00",
                ),
            )
        self.registry = RuntimeRegistry(self.store)
        self.local_owner = LocalOwnerAdapter(self.store)
        self.parent = self.registry.register_entity(
            entity_id="entity-parent",
            parent_runtime_id=self.project_runtime_id,
            owner=self.local_owner,
            retry_key="create-parent",
        )
        self.child = self.registry.register_entity(
            entity_id="entity-child",
            parent_runtime_id=self.parent.runtime.runtime_id,
            owner=self.local_owner,
            retry_key="create-child",
        )
        self.service = MessageService(
            self.store,
            self.registry,
            lease_seconds=0.01,
            max_attempts=2,
            owners={self.local_owner.owner_ref: self.local_owner},
        )

    def message(
        self,
        *,
        message_id: str = "message-one",
        retry_key: str = "message-retry-one",
        source: RuntimeAddress | None = None,
        target: RuntimeAddress | None = None,
        kind: MessageKind = MessageKind.EVENT,
        payload: dict[str, object] | None = None,
    ) -> MessageEnvelope:
        source = source or self.parent.runtime
        target = target or self.child.runtime
        local = (self.store.project_id, self.store.replica_id)
        source_entity = (
            self.registry.require_registered(source.runtime_id).entity_id
            if (source.project_id, source.replica_id) == local
            else "entity-source"
        )
        target_entity = self.registry.require_registered(target.runtime_id).entity_id
        return MessageEnvelope.new(
            message_id=message_id,
            retry_key=retry_key,
            source=source,
            target=target,
            source_entity_id=source_entity,
            target_entity_id=target_entity,
            kind=kind,
            payload=payload or {"event": "updated"},
        )


class MessageLifecycleTests(MessagingFixture):
    def test_same_replica_enqueue_is_durable_and_replay_is_idempotent(self) -> None:
        envelope = self.message()

        first = self.service.enqueue(envelope)
        replay = self.service.enqueue(envelope)

        self.assertEqual(first, replay)
        self.assertEqual(first.state, MessageState.PENDING)
        self.assertEqual(first.envelope.source, self.parent.runtime)
        self.assertEqual(first.envelope.target, self.child.runtime)
        with self.store.transaction() as database:
            stored = database.execute(
                "SELECT count(*) FROM runtime_mailbox WHERE message_id=?",
                (envelope.message_id,),
            ).fetchone()[0]
        self.assertEqual(stored, 1)

    def test_retry_key_or_message_id_with_changed_content_conflicts(self) -> None:
        original = self.message()
        self.service.enqueue(original)

        with self.assertRaisesRegex(ValueError, "retry key.*different content"):
            self.service.enqueue(replace(original, payload={"event": "different"}))
        with self.assertRaisesRegex(ValueError, "message ID.*different content"):
            self.service.enqueue(
                self.message(
                    retry_key="different-retry",
                    payload={"event": "different"},
                )
            )

    def test_ordinary_enqueue_never_bridges_project_or_replica(self) -> None:
        for target in (
            RuntimeAddress("project-one", "replica-two", self.child.runtime.runtime_id),
            RuntimeAddress("project-two", "replica-one", self.child.runtime.runtime_id),
        ):
            with (
                self.subTest(target=target),
                self.assertRaisesRegex(ValueError, "explicit reviewed import"),
            ):
                self.service.enqueue(self.message(target=target))

    def test_enqueue_requires_both_entity_identities_not_only_runtime_addresses(self) -> None:
        incomplete = replace(self.message(), source_entity_id=None)

        with self.assertRaisesRegex(ValueError, "entity identities"):
            self.service.enqueue(incomplete)

    def test_dormant_target_accepts_enqueue_but_unavailable_target_stays_pending(self) -> None:
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='dormant' WHERE runtime_id=?",
                (self.child.runtime.runtime_id,),
            )
        dormant = self.service.enqueue(self.message())
        self.assertEqual(dormant.state, MessageState.PENDING)
        self.assertIsNotNone(self.service.claim_next("worker-one"))

        unavailable = self.message(message_id="message-two", retry_key="message-retry-two")
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='unavailable' WHERE runtime_id=?",
                (self.child.runtime.runtime_id,),
            )
        receipt = self.service.enqueue(unavailable)
        self.assertEqual(receipt.state, MessageState.PENDING)
        self.assertIsNone(self.service.claim_next("worker-two"))
        self.assertEqual(self.service.get(unavailable.message_id).state, MessageState.PENDING)

    def test_claims_follow_sequence_expired_lease_reclaims_and_attempts_are_bounded(
        self,
    ) -> None:
        first = self.message()
        second = self.message(message_id="message-two", retry_key="message-retry-two")
        self.service.enqueue(first)
        self.service.enqueue(second)

        claimed = self.service.claim_next("worker-one", now_at=100.0)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed.envelope.message_id, first.message_id)
        self.assertEqual(claimed.attempt_count, 1)
        self.assertIsNone(self.service.claim_next("worker-two", now_at=100.005))

        reclaimed = self.service.claim_next("worker-two", now_at=100.02)
        self.assertIsNotNone(reclaimed)
        assert reclaimed is not None
        self.assertEqual(reclaimed.envelope.message_id, first.message_id)
        self.assertEqual(reclaimed.attempt_count, 2)
        self.service.fail(
            first.message_id,
            "worker-two",
            {"reason": "exhausted"},
            now_at=100.025,
        )

        next_claim = self.service.claim_next("worker-two", now_at=100.03)
        self.assertIsNotNone(next_claim)
        assert next_claim is not None
        self.assertEqual(next_claim.envelope.message_id, second.message_id)

    def test_terminal_receipts_are_immutable_and_never_reclaimed(self) -> None:
        envelope = self.message()
        self.service.enqueue(envelope)
        self.service.claim_next("worker-one", now_at=100.0)
        terminal = self.service.acknowledge(
            envelope.message_id,
            "worker-one",
            {"response": "observed"},
            now_at=100.005,
        )

        self.assertEqual(terminal.state, MessageState.RESOLVED)
        self.assertIsNone(self.service.claim_next("worker-two", now_at=200.0))
        with self.assertRaisesRegex(ValueError, "terminal receipt is immutable"):
            self.service.fail(envelope.message_id, "worker-one", {"reason": "late"})
        self.assertEqual(self.service.get(envelope.message_id), terminal)

    def test_import_resolves_exact_reviewed_handoff_pins_expiry_and_target_owner(self) -> None:
        source = RuntimeAddress("project-one", "replica-two", "runtime-source")
        message = self.message(source=source)
        message_digest = _digest(message.as_dict())
        exported = {"record": "source fact", "revision": 7}
        pin = RecordPin("source-record", 7, _digest(exported))
        expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        route = CrossReplicaEnvelope(
            source=source,
            target=self.child.runtime,
            exported_record_pins=(pin,),
            authority_refs=("owner:runtime-local", "review:accepted"),
            digest=message_digest,
            expiry=expiry,
            reviewed_handoff_ref="handoff-one",
        )
        self._save_reviewed_handoff(route, exported)

        receipt = self.service.import_envelope(message, route)

        self.assertEqual(receipt.state, MessageState.PENDING)
        self.assertEqual(receipt.import_handoff_ref, "handoff-one")
        mutations = (
            replace(route, target=self.parent.runtime),
            replace(route, digest="f" * 64),
            replace(route, expiry="2000-01-01T00:00:00+00:00"),
            replace(route, authority_refs=("owner:wrong", "review:accepted")),
            replace(
                route,
                exported_record_pins=(RecordPin("source-record", 7, "f" * 64),),
            ),
            replace(route, reviewed_handoff_ref="handoff-missing"),
        )
        for number, invalid in enumerate(mutations):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.service.import_envelope(
                    replace(
                        message,
                        message_id=f"invalid-{number}",
                        retry_key=f"invalid-retry-{number}",
                    ),
                    invalid,
                )

    def test_import_refuses_self_asserted_review_authority_not_resolved_by_store(self) -> None:
        source = RuntimeAddress("project-one", "replica-two", "runtime-source")
        message = self.message(
            message_id="message-unreviewed",
            retry_key="message-unreviewed-retry",
            source=source,
        )
        exported = {"record": "source fact", "revision": 7}
        route = CrossReplicaEnvelope(
            source=source,
            target=self.child.runtime,
            exported_record_pins=(RecordPin("source-record", 7, _digest(exported)),),
            authority_refs=("owner:runtime-local", "review:missing"),
            digest=_digest(message.as_dict()),
            expiry=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            reviewed_handoff_ref="handoff-unreviewed",
        )
        self._save_reviewed_handoff(route, exported, save_review=False)

        with self.assertRaisesRegex(ValueError, "review authority"):
            self.service.import_envelope(message, route)

    def _save_reviewed_handoff(
        self,
        route: CrossReplicaEnvelope,
        exported: dict[str, object],
        *,
        save_review: bool = True,
    ) -> None:
        review_refs = [ref for ref in route.authority_refs if ref != "owner:runtime-local"]
        if save_review:
            for review_ref in review_refs:
                review_record = {
                    "id": review_ref,
                    "runtime_id": self.project_runtime_id,
                    "expected_revision": 0,
                    "retry_key": f"save-{review_ref}",
                    "scope": "project-common",
                    "semantic_class": "information",
                    "provenance": ["fixture:review"],
                    "applicability": {},
                    "uncertainty": [],
                    "corrections": [],
                    "owner_ref": "owner:runtime-local",
                    "body": {"kind": "review", "verdict": "accepted"},
                }
                with self.store.transaction(write=True) as database:
                    self.store.put_record_in_transaction(database, review_record)
        record = {
            "id": route.reviewed_handoff_ref,
            "runtime_id": self.project_runtime_id,
            "expected_revision": 0,
            "retry_key": f"save-{route.reviewed_handoff_ref}",
            "scope": "project-common",
            "semantic_class": "information",
            "provenance": ["review:accepted"],
            "applicability": {},
            "uncertainty": [],
            "corrections": [],
            "owner_ref": "owner:runtime-local",
            "body": {
                "kind": "reviewed-cross-replica-handoff",
                "verdict": "accepted",
                "source": route.source.as_dict(),
                "target": route.target.as_dict(),
                "message_digest": route.digest,
                "expiry": route.expiry,
                "authority_refs": list(route.authority_refs),
                "exports": [
                    {
                        "pin": route.exported_record_pins[0].as_dict(),
                        "value": exported,
                    }
                ],
            },
        }
        with self.store.transaction(write=True) as database:
            self.store.put_record_in_transaction(database, record)


class ExternalOwner:
    owner_ref = "owner:external"

    def __init__(self) -> None:
        self.entities: dict[str, OwnerRecord] = {}
        self.edit_calls: list[tuple[str, str, dict[str, object], str]] = []

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest:
        return request

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None:
        return self.entities.get(entity_id)

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        record = OwnerRecord(request.entity_id, self.owner_ref, "external-version-1")
        self.entities[request.entity_id] = record
        return record

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: dict[str, object],
        retry_key: str,
    ) -> str:
        self.edit_calls.append((entity_id, expected_version, change, retry_key))
        return "pending"


class AuthorityTests(MessagingFixture):
    def setUp(self) -> None:
        super().setUp()
        self.service = MessageService(
            self.store,
            self.registry,
            lease_seconds=30,
            max_attempts=2,
            owners={self.local_owner.owner_ref: self.local_owner},
        )

    def record(
        self,
        *,
        runtime_id: str | None = None,
        record_id: str = "shared-record",
        expected_revision: int = 0,
        scope: str = "entity-specific",
        owner_ref: str = "owner:runtime-local",
    ) -> dict[str, object]:
        return {
            "id": record_id,
            "runtime_id": runtime_id or self.child.runtime.runtime_id,
            "expected_revision": expected_revision,
            "retry_key": f"effect:{record_id}:{expected_revision}",
            "scope": scope,
            "semantic_class": "information",
            "provenance": ["message:authority-test"],
            "applicability": {},
            "uncertainty": [],
            "corrections": [],
            "owner_ref": owner_ref,
            "agent_id": "agent-one" if scope == "agent-specific" else None,
            "body": {"kind": "note", "value": "applied by target"},
        }

    def command(
        self,
        *,
        message_id: str = "command-one",
        retry_key: str = "command-retry-one",
        source: RuntimeAddress | None = None,
        target: RuntimeAddress | None = None,
        record: dict[str, object] | None = None,
        kind: MessageKind = MessageKind.COMMAND,
        structural_revision: int | None = None,
    ) -> MessageEnvelope:
        return self.message(
            message_id=message_id,
            retry_key=retry_key,
            source=source,
            target=target,
            kind=kind,
            payload={
                "operation": "put-record",
                "basis": "reviewed parent maintenance",
                "expected_structural_revision": (
                    self.registry.structural_revision()
                    if structural_revision is None
                    else structural_revision
                ),
                "record": record
                or self.record(runtime_id=(target or self.child.runtime).runtime_id),
            },
        )

    def raw_head(self, record_id: str) -> dict[str, object] | None:
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT r.body, r.revision, r.runtime_id FROM runtime_heads AS h "
                "JOIN runtime_records AS r ON r.id=h.id AND r.revision=h.revision "
                "WHERE h.id=?",
                (record_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "body": json.loads(row["body"]),
            "revision": row["revision"],
            "runtime_id": row["runtime_id"],
        }

    def enqueue_claim(self, envelope: MessageEnvelope, worker: str = "worker-one") -> None:
        self.service.enqueue(envelope)
        claimed = self.service.claim_next(worker)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed.envelope.message_id, envelope.message_id)

    def test_current_parent_command_applies_only_shared_local_child_record(self) -> None:
        command = self.command()
        self.enqueue_claim(command)

        receipt = self.service.apply_local(command.message_id, "worker-one")

        self.assertEqual(receipt.state, MessageState.RESOLVED)
        self.assertEqual(
            dict(receipt.result or {}),
            {"record_id": "shared-record", "revision": 1, "status": "applied"},
        )
        self.assertEqual(
            self.raw_head("shared-record"),
            {
                "body": {"kind": "note", "value": "applied by target"},
                "revision": 1,
                "runtime_id": self.child.runtime.runtime_id,
            },
        )

    def test_reparented_child_refuses_queued_former_parent_command_as_stale_parent(
        self,
    ) -> None:
        command = self.command()
        self.service.enqueue(command)
        new_parent = self.registry.register_entity(
            entity_id="entity-new-parent",
            parent_runtime_id=self.project_runtime_id,
            owner=self.local_owner,
            retry_key="create-new-parent",
        )
        self.registry.reparent(
            self.child.runtime.runtime_id,
            new_parent.runtime.runtime_id,
            self.registry.structural_revision(),
        )
        self.assertIsNotNone(self.service.claim_next("worker-one"))

        receipt = self.service.apply_local(command.message_id, "worker-one")

        self.assertEqual(receipt.state, MessageState.REFUSED)
        self.assertEqual(receipt.refusal_reason, "stale-parent")
        self.assertIsNone(self.raw_head("shared-record"))

    def test_agent_private_and_provider_owned_state_are_policy_refused(self) -> None:
        private = self.command(record=self.record(scope="agent-specific"))
        self.enqueue_claim(private)
        private_receipt = self.service.apply_local(private.message_id, "worker-one")

        provider_record = self.record(record_id="provider-record", owner_ref="provider:codex")
        provider = self.command(
            message_id="command-provider",
            retry_key="command-provider-retry",
            record=provider_record,
        )
        self.enqueue_claim(provider)
        provider_receipt = self.service.apply_local(provider.message_id, "worker-one")

        self.assertEqual(private_receipt.refusal_reason, "policy-refused")
        self.assertEqual(provider_receipt.refusal_reason, "policy-refused")
        self.assertIsNone(self.raw_head("shared-record"))
        self.assertIsNone(self.raw_head("provider-record"))

    def test_target_owned_edit_request_does_not_mutate_until_target_applies(self) -> None:
        requested_record = self.record(
            runtime_id=self.parent.runtime.runtime_id,
            record_id="parent-record",
        )
        request = self.command(
            message_id="edit-request-one",
            retry_key="edit-request-retry-one",
            source=self.child.runtime,
            target=self.parent.runtime,
            record=requested_record,
            kind=MessageKind.EDIT_REQUEST,
        )

        self.service.enqueue(request)
        self.assertIsNone(self.raw_head("parent-record"))
        self.assertIsNotNone(self.service.claim_next("target-worker"))
        self.assertIsNone(self.raw_head("parent-record"))

        receipt = self.service.apply_local(request.message_id, "target-worker")

        self.assertEqual(receipt.state, MessageState.RESOLVED)
        self.assertEqual(
            self.raw_head("parent-record")["runtime_id"],  # type: ignore[index]
            self.parent.runtime.runtime_id,
        )

    def test_expected_record_revision_conflict_is_terminal_refusal(self) -> None:
        with self.store.transaction(write=True) as database:
            self.store.put_record_in_transaction(database, self.record())
        stale = self.record(expected_revision=0)
        stale["retry_key"] = "stale-effect"
        command = self.command(record=stale)
        self.enqueue_claim(command)

        receipt = self.service.apply_local(command.message_id, "worker-one")

        self.assertEqual(receipt.state, MessageState.REFUSED)
        self.assertEqual(receipt.refusal_reason, "revision-conflict")
        self.assertEqual(self.raw_head("shared-record")["revision"], 1)  # type: ignore[index]

    def test_record_effect_and_terminal_receipt_roll_back_together_on_crash(self) -> None:
        command = self.command()
        self.enqueue_claim(command)

        with (
            patch(
                "astra_session.runtime_messages._effect_checkpoint",
                side_effect=RuntimeError("crash after record"),
            ),
            self.assertRaisesRegex(RuntimeError, "crash after record"),
        ):
            self.service.apply_local(command.message_id, "worker-one")

        self.assertIsNone(self.raw_head("shared-record"))
        self.assertEqual(
            self.service.get(command.message_id).state,
            MessageState.PROCESSING,
        )

    def test_target_becoming_unavailable_after_claim_returns_effect_to_pending(self) -> None:
        command = self.command()
        self.enqueue_claim(command)
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='unavailable' WHERE runtime_id=?",
                (self.child.runtime.runtime_id,),
            )

        pending = self.service.apply_local(command.message_id, "worker-one")

        self.assertEqual(pending.state, MessageState.PENDING)
        self.assertIsNone(pending.lease_owner)
        self.assertIsNone(self.raw_head("shared-record"))

    def test_external_owner_command_never_claims_atomic_parent_fence(self) -> None:
        owner = ExternalOwner()
        external = self.registry.register_entity(
            entity_id="entity-external",
            parent_runtime_id=self.parent.runtime.runtime_id,
            owner=owner,
            retry_key="create-external",
        )
        service = MessageService(
            self.store,
            self.registry,
            owners={owner.owner_ref: owner},
        )
        record = self.record(
            runtime_id=external.runtime.runtime_id,
            owner_ref=owner.owner_ref,
        )
        command = self.command(target=external.runtime, record=record)
        service.enqueue(command)
        self.assertIsNotNone(service.claim_next("worker-one"))

        receipt = service.apply_local(command.message_id, "worker-one")

        self.assertEqual(receipt.state, MessageState.REFUSED)
        self.assertIn(receipt.refusal_reason, {"needs-owner", "unsupported"})
        self.assertNotEqual(receipt.refusal_reason, "stale-parent")
        self.assertEqual(owner.edit_calls, [])
        self.assertIsNone(self.raw_head("shared-record"))

    def test_external_edit_request_remains_pending_until_exact_version_reconciles(self) -> None:
        owner = ExternalOwner()
        external = self.registry.register_entity(
            entity_id="entity-external",
            parent_runtime_id=self.project_runtime_id,
            owner=owner,
            retry_key="create-external",
        )
        service = MessageService(
            self.store,
            self.registry,
            owners={owner.owner_ref: owner},
        )
        record = self.record(
            runtime_id=external.runtime.runtime_id,
            owner_ref=owner.owner_ref,
        )
        request = self.command(
            message_id="external-request",
            retry_key="external-request-retry",
            source=self.child.runtime,
            target=external.runtime,
            record=record,
            kind=MessageKind.EDIT_REQUEST,
        )
        payload = request.as_dict()
        payload["payload"]["expected_owner_version"] = "external-version-1"
        payload["payload"]["resulting_owner_version"] = "external-version-2"
        request = MessageEnvelope.from_dict(payload)
        service.enqueue(request)
        self.assertIsNotNone(service.claim_next("worker-one"))

        pending = service.apply_local(request.message_id, "worker-one")

        self.assertEqual(pending.state, MessageState.PENDING)
        self.assertEqual(len(owner.edit_calls), 1)
        self.assertIsNone(self.raw_head("shared-record"))
        still_pending = service.reconcile_external(request.message_id, owner)
        self.assertEqual(still_pending.state, MessageState.PENDING)
        owner.entities["entity-external"] = OwnerRecord(
            "entity-external", owner.owner_ref, "external-version-2"
        )

        resolved = service.reconcile_external(request.message_id, owner)

        self.assertEqual(resolved.state, MessageState.RESOLVED)
        self.assertEqual(
            dict(resolved.result or {}),
            {"owner_version": "external-version-2", "status": "applied"},
        )
        self.assertIsNone(self.raw_head("shared-record"))


if __name__ == "__main__":
    unittest.main()
