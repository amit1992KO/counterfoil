import base64
import json
import unittest
from collections import UserDict
from dataclasses import FrozenInstanceError, replace
from types import MappingProxyType

import counterfoil_session
from counterfoil_session.runtime_contracts import (
    AttributedInputPin,
    CrossReplicaEnvelope,
    EntityRegistration,
    InvocationBinding,
    InvocationPrincipal,
    MessageEnvelope,
    MessageKind,
    MessageState,
    ProjectionReceipt,
    ProjectionSourceKind,
    RecordPin,
    RecordReference,
    RecordScope,
    RegistrationState,
    RequirementBoundary,
    RetrievalPage,
    RevisionReference,
    RuntimeAddress,
    SemanticClass,
    UseDecision,
    WorkReference,
    decode_cursor,
    encode_cursor,
    snapshot_json_object,
)


class RuntimeContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = RuntimeAddress("project", "replica-a", "runtime-a")
        self.target = RuntimeAddress("project", "replica-b", "runtime-b")
        self.pin = RecordPin("knowledge-1", 7, "a" * 64)

    def test_message_requires_complete_runtime_addresses(self) -> None:
        value = MessageEnvelope.new(
            message_id="msg-1",
            retry_key="retry-1",
            source=self.source,
            target=self.target,
            kind=MessageKind.EDIT_REQUEST,
            payload={"record_id": "knowledge-1"},
        )

        self.assertEqual(MessageEnvelope.from_dict(value.as_dict()), value)
        self.assertEqual(value.source.replica_id, "replica-a")
        self.assertEqual(value.target.replica_id, "replica-b")
        self.assertEqual(value.state, MessageState.PENDING)

        incomplete = value.as_dict()
        del incomplete["target"]["replica_id"]
        with self.assertRaises(ValueError):
            MessageEnvelope.from_dict(incomplete)

    def test_message_round_trip_keeps_typed_identity_and_revision_references(self) -> None:
        value = MessageEnvelope.new(
            message_id="msg-2",
            retry_key="retry-2",
            source=self.source,
            target=self.target,
            source_entity_id="entity-a",
            target_entity_id="entity-b",
            kind=MessageKind.COMMAND,
            payload={"operation": "revise"},
            related_work_refs=(WorkReference("work-1"),),
            related_record_refs=(RecordReference("record-1"),),
            source_revision=RevisionReference("runtime-a", 4),
            expected_target_revision=RevisionReference("runtime-b", 8),
            response_to_message_id="msg-1",
            resulting_revision=RevisionReference("record-1", 9),
        )

        expected = {
            "message_id": "msg-2",
            "retry_key": "retry-2",
            "source": {
                "project_id": "project",
                "replica_id": "replica-a",
                "runtime_id": "runtime-a",
            },
            "target": {
                "project_id": "project",
                "replica_id": "replica-b",
                "runtime_id": "runtime-b",
            },
            "source_entity_id": "entity-a",
            "target_entity_id": "entity-b",
            "kind": "command",
            "payload": {"operation": "revise"},
            "state": "pending",
            "related_work_refs": [{"work_ref": "work-1"}],
            "related_record_refs": [{"record_ref": "record-1"}],
            "source_revision": {"subject_ref": "runtime-a", "revision": 4},
            "expected_target_revision": {
                "subject_ref": "runtime-b",
                "revision": 8,
            },
            "response_to_message_id": "msg-1",
            "resulting_revision": {"subject_ref": "record-1", "revision": 9},
        }
        self.assertEqual(value.as_dict(), expected)
        self.assertEqual(MessageEnvelope.from_dict(expected), value)
        self.assertNotEqual(value.source_entity_id, value.source.runtime_id)
        self.assertNotEqual(value.related_work_refs, value.related_record_refs)

    def test_message_reference_fields_are_strict_and_optional(self) -> None:
        value = MessageEnvelope.new(
            message_id="msg-1",
            retry_key="retry-1",
            source=self.source,
            target=self.target,
            kind=MessageKind.EVENT,
            payload={},
        )
        self.assertIsNone(value.source_entity_id)
        self.assertIsNone(value.target_entity_id)
        self.assertEqual(value.related_work_refs, ())
        self.assertEqual(value.related_record_refs, ())
        self.assertIsNone(value.source_revision)
        self.assertIsNone(value.expected_target_revision)
        self.assertIsNone(value.response_to_message_id)
        self.assertIsNone(value.resulting_revision)

        with self.assertRaises(ValueError):
            replace(value, source_entity_id="entity id with spaces")
        with self.assertRaises(ValueError):
            replace(
                value,
                related_work_refs=(RecordReference("record-1"),),  # type: ignore[arg-type]
            )
        incomplete = value.as_dict()
        del incomplete["source_entity_id"]
        with self.assertRaises(ValueError):
            MessageEnvelope.from_dict(incomplete)

    def test_message_reference_types_are_exported_and_strict(self) -> None:
        self.assertIs(counterfoil_session.WorkReference, WorkReference)
        self.assertIs(counterfoil_session.RecordReference, RecordReference)
        self.assertIs(counterfoil_session.RevisionReference, RevisionReference)
        self.assertIs(counterfoil_session.snapshot_json_object, snapshot_json_object)
        self.assertEqual(
            WorkReference.from_dict({"work_ref": "file:plan.md#task"}),
            WorkReference("file:plan.md#task"),
        )
        self.assertEqual(
            RecordReference.from_dict({"record_ref": "record-1"}),
            RecordReference("record-1"),
        )
        self.assertEqual(
            RevisionReference.from_dict({"subject_ref": "record-1", "revision": 2}),
            RevisionReference("record-1", 2),
        )
        with self.assertRaises(ValueError):
            RevisionReference.from_dict({"subject_ref": "record-1", "revision": True})

    def test_runtime_address_uses_existing_identifier_policy(self) -> None:
        maximum = "a" + "._:-Z09" * 22 + "x" * 5
        self.assertEqual(len(maximum), 160)
        self.assertEqual(
            RuntimeAddress(maximum, "replica", "runtime").project_id,
            maximum,
        )
        for invalid in ("", "has space", "-starts-with-punctuation", "a" * 161):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                RuntimeAddress(invalid, "replica", "runtime")

    def test_unknown_enum_values_fail(self) -> None:
        enum_types = (
            RecordScope,
            SemanticClass,
            MessageKind,
            MessageState,
            RegistrationState,
            RequirementBoundary,
        )
        for enum_type in enum_types:
            with self.subTest(enum_type=enum_type), self.assertRaises(ValueError):
                enum_type("unknown")

    def test_cursors_are_canonical_padded_urlsafe_base64(self) -> None:
        expected = base64.urlsafe_b64encode(b'{"sequence":1}').decode("ascii")

        self.assertEqual(encode_cursor(1), expected)
        self.assertTrue(expected.endswith("="))
        self.assertEqual(decode_cursor(expected), 1)
        self.assertEqual(decode_cursor(None), 0)

    def test_cursors_reject_bool_negative_and_malformed_values(self) -> None:
        for invalid in (True, -1):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                encode_cursor(invalid)

        invalid_payloads = (
            "not-base64",
            base64.urlsafe_b64encode(b"not-json").decode("ascii"),
            base64.urlsafe_b64encode(b'{"sequence":true}').decode("ascii"),
            base64.urlsafe_b64encode(b'{"sequence":-1}').decode("ascii"),
            base64.urlsafe_b64encode(b'{"sequence":1,"extra":2}').decode("ascii"),
            base64.urlsafe_b64encode(b'{"sequence": 1}').decode("ascii"),
            base64.urlsafe_b64encode(b'{"sequence":1}').decode("ascii").rstrip("="),
        )
        for invalid in invalid_payloads:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_cursor(invalid)

    def test_message_payload_is_canonically_copied_and_immutable(self) -> None:
        payload = {"z": [1, {"enabled": True}], "a": "first"}
        value = MessageEnvelope.new(
            message_id="msg-1",
            retry_key="retry-1",
            source=self.source,
            target=self.target,
            kind=MessageKind.EVENT,
            payload=payload,
        )
        payload["z"][1]["enabled"] = False
        payload["new"] = "late"

        self.assertEqual(
            value.as_dict()["payload"],
            {"a": "first", "z": [1, {"enabled": True}]},
        )
        with self.assertRaises(TypeError):
            value.payload["new"] = "forbidden"  # type: ignore[index]

        exported = value.as_dict()
        exported["payload"]["z"][1]["enabled"] = False
        self.assertTrue(value.as_dict()["payload"]["z"][1]["enabled"])

    def test_message_accepts_mapping_and_replace_preserves_frozen_payload(self) -> None:
        payload = UserDict({"items": [{"record_id": "knowledge-1"}]})
        value = MessageEnvelope.new(
            message_id="msg-1",
            retry_key="retry-1",
            source=self.source,
            target=self.target,
            kind=MessageKind.EVENT,
            payload=payload,
        )
        payload["items"][0]["record_id"] = "changed"

        processing = replace(value, state=MessageState.PROCESSING)

        self.assertEqual(
            processing.as_dict()["payload"],
            {"items": [{"record_id": "knowledge-1"}]},
        )
        self.assertEqual(value.state, MessageState.PENDING)
        self.assertEqual(processing.state, MessageState.PROCESSING)
        with self.assertRaises(TypeError):
            processing.payload["late"] = True  # type: ignore[index]

    def test_external_mapping_proxy_cannot_bypass_json_validation(self) -> None:
        payload = MappingProxyType({"items": ("not", "a", "json", "array")})

        with self.assertRaises(ValueError):
            MessageEnvelope.new(
                message_id="msg-1",
                retry_key="retry-1",
                source=self.source,
                target=self.target,
                kind=MessageKind.EVENT,
                payload=payload,
            )

    def test_shared_acyclic_json_substructures_remain_valid(self) -> None:
        shared = {"record_id": "knowledge-1", "revisions": [1, 2]}
        value = MessageEnvelope.new(
            message_id="msg-1",
            retry_key="retry-1",
            source=self.source,
            target=self.target,
            kind=MessageKind.EVENT,
            payload={"first": shared, "second": shared},
        )
        shared["record_id"] = "changed"

        expected = {
            "first": {"record_id": "knowledge-1", "revisions": [1, 2]},
            "second": {"record_id": "knowledge-1", "revisions": [1, 2]},
        }
        self.assertEqual(value.as_dict()["payload"], expected)
        self.assertEqual(
            replace(value, state=MessageState.PROCESSING).as_dict()["payload"],
            expected,
        )

    def test_message_rejects_cyclic_payloads_as_invalid_json(self) -> None:
        cyclic_dict: dict[str, object] = {}
        cyclic_dict["self"] = cyclic_dict
        cyclic_list: list[object] = []
        cyclic_list.append(cyclic_list)

        for payload in (cyclic_dict, {"items": cyclic_list}):
            with self.subTest(payload_type=type(payload)), self.assertRaises(ValueError):
                MessageEnvelope.new(
                    message_id="msg-1",
                    retry_key="retry-1",
                    source=self.source,
                    target=self.target,
                    kind=MessageKind.EVENT,
                    payload=payload,
                )

    def test_strict_decoders_reject_missing_and_extra_fields(self) -> None:
        address = self.source.as_dict()
        for invalid in (
            {"project_id": "project", "replica_id": "replica-a"},
            {**address, "extra": "field"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                RuntimeAddress.from_dict(invalid)

        message = MessageEnvelope.new(
            message_id="msg-1",
            retry_key="retry-1",
            source=self.source,
            target=self.target,
            kind=MessageKind.QUERY,
            payload={},
        ).as_dict()
        with self.assertRaises(ValueError):
            MessageEnvelope.from_dict({**message, "extra": None})

    def test_entity_registration_round_trip_is_frozen(self) -> None:
        value = EntityRegistration(
            entity_id="entity-1",
            runtime=self.target,
            parent_runtime=self.source,
            owner_ref="owner:entities",
            retry_key="retry-1",
            state=RegistrationState.PREPARED,
        )

        self.assertEqual(EntityRegistration.from_dict(value.as_dict()), value)
        with self.assertRaises(FrozenInstanceError):
            value.state = RegistrationState.OWNER_CONFIRMED  # type: ignore[misc]

    def test_record_pin_round_trip_rejects_bool_revision(self) -> None:
        self.assertEqual(RecordPin.from_dict(self.pin.as_dict()), self.pin)
        with self.assertRaises(ValueError):
            RecordPin.from_dict(
                {"record_id": "knowledge-1", "revision": True, "digest": "a" * 64}
            )

    def test_projection_receipt_round_trip_preserves_exact_pins(self) -> None:
        value = ProjectionReceipt(
            projection_id="projection-1",
            runtime=self.target,
            purpose="launch",
            boundary=RequirementBoundary.LAUNCH_REQUIRED,
            record_pins=(self.pin,),
            byte_count=128,
            digest="b" * 64,
        )

        self.assertEqual(ProjectionReceipt.from_dict(value.as_dict()), value)
        self.assertEqual(value.record_pins, (self.pin,))

    def test_retrieval_page_and_use_decision_round_trip_strictly(self) -> None:
        attributed = AttributedInputPin(
            self.target,
            ProjectionSourceKind.RECORD,
            "knowledge-1",
            7,
            "a" * 64,
        )
        page = RetrievalPage(
            self.source,
            self.target,
            ({"id": "knowledge-1", "revision": 7},),
            "cursor",
            False,
            (attributed,),
            {"page_items": 100, "bounded": True},
        )
        decision = UseDecision(
            "missing-required",
            "invocation-1",
            "projection-1",
            "publish-decision",
            ("knowledge-1",),
            "Complete the staged read.",
        )

        self.assertEqual(RetrievalPage.from_dict(page.as_dict()), page)
        self.assertEqual(UseDecision.from_dict(decision.as_dict()), decision)
        with self.assertRaises(ValueError):
            RetrievalPage.from_dict({**page.as_dict(), "extra": True})

    def test_invocation_contracts_round_trip_without_identity_conflation(self) -> None:
        principal = InvocationPrincipal(
            agent_id="agent-1",
            invocation_id="invocation-1",
            permitted_scopes=frozenset(
                {RecordScope.PROJECT_COMMON, RecordScope.AGENT_SPECIFIC}
            ),
            owner_refs=("owner:project", "owner:agent"),
        )
        binding = InvocationBinding(
            invocation_id="invocation-1",
            runtime=self.target,
            projection_id="projection-1",
            provider="codex",
            provider_session_id="session-1",
        )

        self.assertEqual(InvocationPrincipal.from_dict(principal.as_dict()), principal)
        self.assertEqual(InvocationBinding.from_dict(binding.as_dict()), binding)
        self.assertNotEqual(binding.runtime.runtime_id, binding.invocation_id)
        self.assertNotEqual(binding.provider_session_id, binding.invocation_id)

    def test_cross_replica_envelope_retains_reviewed_authority(self) -> None:
        value = CrossReplicaEnvelope(
            source=self.source,
            target=self.target,
            exported_record_pins=(self.pin,),
            authority_refs=("owner:project", "review:accepted"),
            digest="c" * 64,
            expiry="2026-09-23T00:00:00Z",
            reviewed_handoff_ref="handoff-1",
        )

        self.assertEqual(CrossReplicaEnvelope.from_dict(value.as_dict()), value)
        self.assertNotEqual(value.source.replica_id, value.target.replica_id)

    def test_from_dict_requires_plain_json_objects(self) -> None:
        for invalid in (None, [], "object"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                RuntimeAddress.from_dict(invalid)  # type: ignore[arg-type]

    def test_payload_rejects_non_json_and_non_finite_values(self) -> None:
        invalid_payloads = (
            [],
            {1: "non-string-key"},
            {"items": (1, 2)},
            {"items": {1, 2}},
            {"value": float("nan")},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                MessageEnvelope.new(
                    message_id="msg-1",
                    retry_key="retry-1",
                    source=self.source,
                    target=self.target,
                    kind=MessageKind.EVENT,
                    payload=payload,  # type: ignore[arg-type]
                )

    def test_all_wire_values_are_json_serializable(self) -> None:
        principal = InvocationPrincipal(
            agent_id=None,
            invocation_id="invocation-1",
            permitted_scopes=frozenset({RecordScope.INVOCATION_SPECIFIC}),
            owner_refs=(),
        )
        self.assertEqual(
            json.loads(json.dumps(principal.as_dict(), allow_nan=False)),
            principal.as_dict(),
        )


if __name__ == "__main__":
    unittest.main()
