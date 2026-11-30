from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import projection as projection_module
from counterfoil_session import runtime_store as runtime_store_module
from counterfoil_session.launch import (
    _assert_runtime_projection_fresh,
    _prompt_for_launch,
    prompt_for,
)
from counterfoil_session.projection import ProjectionBlocked, ProjectionBuilder
from counterfoil_session.runtime_contracts import (
    InvocationPrincipal,
    MessageEnvelope,
    MessageKind,
    ProjectionRequest,
    ProjectionSourceKind,
    RecordScope,
    RegistrationState,
    RequirementBoundary,
    RuntimeAddress,
    SemanticClass,
)
from counterfoil_session.runtime_registry import RuntimeRegistry
from counterfoil_session.runtime_store import RuntimeReadView, RuntimeStore


class ProjectionFixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = RuntimeStore(self.root / "runtime-v2.db", "project-one", "replica-one")
        self.store.initialize_empty_for_migration()
        self.project = RuntimeAddress("project-one", "replica-one", "runtime:replica-one")
        self.runtime = RuntimeAddress("project-one", "replica-one", "runtime-child")
        self.sibling = RuntimeAddress("project-one", "replica-one", "runtime-sibling")
        with self.store.transaction(write=True) as database:
            database.executemany(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        self.project.runtime_id,
                        "project-one",
                        "project",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-21T00:00:00+00:00",
                    ),
                    (
                        self.runtime.runtime_id,
                        "entity-child",
                        "entity",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-21T00:00:00+00:00",
                    ),
                    (
                        self.sibling.runtime_id,
                        "entity-sibling",
                        "entity",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-21T00:00:00+00:00",
                    ),
                ),
            )
            database.executemany(
                "INSERT INTO runtime_structure VALUES (?, ?, ?, 0)",
                (
                    (self.runtime.runtime_id, self.project.runtime_id, 1),
                    (self.sibling.runtime_id, self.project.runtime_id, 2),
                ),
            )
        RuntimeRegistry(self.store)
        self.principal = InvocationPrincipal(
            agent_id="agent-a",
            invocation_id="invocation-a",
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one",),
        )
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(database, self.runtime, self.principal)
        self.view = self.store.for_invocation(self.runtime, self.principal)

    def record(
        self,
        record_id: str,
        *,
        runtime: RuntimeAddress | None = None,
        scope: RecordScope = RecordScope.ENTITY_SPECIFIC,
        agent_id: str | None = None,
        invocation_id: str | None = None,
        category: str = "evidence",
        boundary: RequirementBoundary = RequirementBoundary.OPTIONAL,
        use_name: str | None = None,
        relevance: int = 0,
        value: object = "value",
        revision: int = 0,
    ) -> dict[str, object]:
        address = runtime or self.runtime
        return {
            "id": record_id,
            "runtime_id": address.runtime_id,
            "expected_revision": revision,
            "retry_key": f"put:{record_id}:{revision}",
            "scope": scope.value,
            "semantic_class": SemanticClass.INFORMATION.value,
            "provenance": ["fixture@1"],
            "applicability": {
                "projection": {
                    "category": category,
                    "boundary": boundary.value,
                    "use_name": use_name,
                    "relevance": relevance,
                    "work_refs": [],
                }
            },
            "uncertainty": [],
            "corrections": [],
            "agent_id": agent_id,
            "invocation_id": invocation_id,
            "owner_ref": "owner:one",
            "body": {"kind": "note", "value": value},
        }

    def put(self, value: dict[str, object]) -> dict[str, object]:
        with self.store.transaction(write=True) as database:
            return self.store.put_record_in_transaction(database, value)

    def request(self, budget: int = 100_000) -> ProjectionRequest:
        return ProjectionRequest(
            runtime=self.runtime,
            agent_id="agent-a",
            work_ref="work-one",
            purpose="continue work",
            input_byte_budget=budget,
        )


class ProjectionTests(ProjectionFixture):
    def test_launch_required_selection_precedes_optional_identity_contracts(self) -> None:
        self.put(
            self.record(
                "optional-identity",
                category="identity-contract",
                boundary=RequirementBoundary.OPTIONAL,
                relevance=1_000_000,
                value="optional-first-would-crowd" + ("o" * 200),
            )
        )
        self.put(
            self.record(
                "required-work",
                category="work",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
                relevance=0,
                value="required-must-fit" + ("r" * 300),
            )
        )

        built = ProjectionBuilder().build(self.view, self.request(2_900))

        self.assertEqual(built.receipt.status, "ready")
        self.assertIn("required-must-fit", built.prompt)
        self.assertNotIn("optional-first-would-crowd", built.prompt)
        selected = {item.pin.source_id: item.selected for item in built.receipt.inputs}
        self.assertTrue(selected["required-work"])
        self.assertFalse(selected["optional-identity"])

    def test_launch_required_exact_fit_succeeds_and_one_byte_below_blocks(self) -> None:
        self.put(
            self.record(
                "required-work",
                category="work",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
                value="required-must-fit" + ("r" * 300),
            )
        )

        with self.assertRaises(ProjectionBlocked) as below:
            ProjectionBuilder().build(self.view, self.request(2_837))
        exact = ProjectionBuilder().build(self.view, self.request(2_838))

        self.assertEqual(below.exception.receipt.status, "blocked")
        self.assertEqual(exact.receipt.status, "ready")
        self.assertEqual(exact.receipt.byte_count, 2_838)
        self.assertIn("required-must-fit", exact.prompt)

    def test_selection_renders_once_after_linear_candidate_fit_accounting(self) -> None:
        with self.store.transaction(write=True) as database:
            for number in range(200):
                self.store.put_record_in_transaction(
                    database,
                    self.record(
                        f"linear-{number:03d}",
                        value="v" * 200,
                        relevance=number,
                    ),
                )
        with (
            patch(
                "counterfoil_session.projection._render",
                wraps=projection_module._render,
            ) as render,
            patch(
                "counterfoil_session.projection._encode_selected_block",
                wraps=projection_module._encode_selected_block,
            ) as encode,
        ):
            built = ProjectionBuilder().build(self.view, self.request(12_000))

        self.assertEqual(render.call_count, 1)
        self.assertEqual(encode.call_count, len(built.receipt.inputs))
        self.assertLessEqual(built.receipt.byte_count, 12_000)

    def test_exact_ten_thousand_record_candidates_persist_compact_exact_receipt(
        self,
    ) -> None:
        with self.store.transaction(write=True) as database:
            for number in range(10_000):
                self.store.put_record_in_transaction(
                    database,
                    self.record(f"scale-{number:05d}", value=number),
                )

        built = ProjectionBuilder().build(self.view, self.request(4_000))
        loaded = self.view.get_projection(
            built.receipt.projection_id,
            built.receipt.digest,
        )

        self.assertEqual(len(built.receipt.inputs), 10_001)
        self.assertEqual(loaded, built)
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT length(CAST(receipt_json AS BLOB)) AS receipt_bytes "
                "FROM runtime_projections WHERE projection_id=?",
                (built.receipt.projection_id,),
            ).fetchone()
            input_count = database.execute(
                "SELECT count(*) FROM runtime_projection_inputs WHERE projection_id=?",
                (built.receipt.projection_id,),
            ).fetchone()[0]
        self.assertLessEqual(row["receipt_bytes"], 256_000)
        self.assertEqual(input_count, 10_001)
        cursor = None
        paged: list[dict[str, object]] = []
        while True:
            page = self.view.projection_inputs(
                built.receipt.projection_id,
                cursor,
                777,
                omitted_only=True,
            )
            paged.extend(page.items)
            if page.complete:
                break
            cursor = page.next_cursor
        expected = [item.as_dict() for item in built.receipt.inputs if not item.selected]
        self.assertEqual(paged, expected)

    def test_projection_source_bytes_enforce_exact_per_operation_boundary(self) -> None:
        self.put(self.record("bounded-source", value="source" * 100))
        snapshot = self.view.capture_projection_snapshot()
        exact = snapshot["source_byte_count"]

        with patch.object(runtime_store_module, "_MAX_PROJECTION_SOURCE_BYTES", exact):
            built = ProjectionBuilder().build(self.view, self.request())
        with (
            patch.object(
                runtime_store_module,
                "_MAX_PROJECTION_SOURCE_BYTES",
                exact - 1,
            ),
            self.assertRaisesRegex(
                ValueError,
                "projection operation source-byte limit.*project capacity",
            ),
        ):
            ProjectionBuilder().build(self.view, self.request())

        self.assertEqual(self.view.get_projection(built.receipt.projection_id), built)
        with self.store.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projections").fetchone()[0],
                1,
            )

    def test_mixed_candidates_refuse_before_retaining_limit_plus_one(self) -> None:
        self.put(self.record("local-candidate"))
        self.put(
            self.record(
                "parent-candidate",
                runtime=self.project,
                scope=RecordScope.PROJECT_COMMON,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )
        envelope = MessageEnvelope.new(
            message_id="candidate-message",
            retry_key="candidate-message-retry",
            source=self.sibling,
            target=self.runtime,
            source_entity_id="entity-sibling",
            target_entity_id="entity-child",
            kind=MessageKind.QUERY,
            payload={"question": "candidate"},
        )
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_mailbox("
                "message_id, retry_key, target_runtime_id, envelope_json, digest, state, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    envelope.message_id,
                    envelope.retry_key,
                    self.runtime.runtime_id,
                    json.dumps(envelope.as_dict(), sort_keys=True),
                    "0" * 64,
                    "2026-09-22T00:00:00+00:00",
                    "2026-09-22T00:00:00+00:00",
                ),
            )
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.METHOD,
            "a-contract",
            "exact-limit-contract",
        )

        with patch.object(runtime_store_module, "_MAX_PROJECTION_CANDIDATES", 4):
            exact = self.view.capture_projection_snapshot()
        self.assertEqual(
            len(exact["records"])
            + len(exact["parent_records"])
            + len(exact["messages"])
            + len(exact["contracts"]),
            4,
        )

        over_limit_content = "must-not-be-retained"
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.METHOD,
            "z-contract",
            over_limit_content,
        )
        original = runtime_store_module._unbounded_canonical_bytes
        accounted: list[object] = []

        def observe(value: object, label: str) -> bytes:
            if label == "projection candidate source":
                accounted.append(value)
            return original(value, label)

        with (
            patch.object(runtime_store_module, "_MAX_PROJECTION_CANDIDATES", 4),
            patch.object(
                runtime_store_module,
                "_unbounded_canonical_bytes",
                side_effect=observe,
            ),
            self.assertRaisesRegex(ValueError, "candidate.*limit"),
        ):
            self.view.capture_projection_snapshot()

        self.assertNotIn(over_limit_content, accounted)

    def test_parent_candidate_is_reserved_before_decode_at_limit_plus_one(self) -> None:
        self.put(self.record("local-at-limit"))
        self.put(
            self.record(
                "parent-over-limit",
                runtime=self.project,
                scope=RecordScope.PROJECT_COMMON,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )

        with patch.object(runtime_store_module, "_MAX_PROJECTION_CANDIDATES", 2):
            exact = self.view.capture_projection_snapshot()
        self.assertEqual(len(exact["records"]), 1)
        self.assertEqual(len(exact["parent_records"]), 1)

        original = RuntimeReadView._record
        decoded_runtimes: list[str] = []

        def decode(row: object) -> dict[str, object]:
            decoded_runtimes.append(row["runtime_id"])  # type: ignore[index]
            return original(row)  # type: ignore[arg-type]

        with (
            patch.object(runtime_store_module, "_MAX_PROJECTION_CANDIDATES", 1),
            patch.object(RuntimeReadView, "_record", side_effect=decode),
            self.assertRaisesRegex(ValueError, "candidate.*limit"),
        ):
            self.view.capture_projection_snapshot()

        self.assertEqual(decoded_runtimes, [self.runtime.runtime_id])

    def test_projection_skills_enforce_exact_count_and_byte_boundaries(self) -> None:
        record = self.record("bounded-skills")
        record["applicability"]["declared_skills"] = [  # type: ignore[index]
            "skill-one",
            "skill-two",
            "skill-three",
        ]
        self.put(record)
        baseline = ProjectionBuilder().build(self.view, self.request())
        exact_bytes = len(
            json.dumps(
                [item.as_dict() for item in baseline.receipt.skill_evidence],
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )

        with (
            patch.object(projection_module, "_MAX_PROJECTION_SKILLS", 3),
            patch.object(
                projection_module,
                "_MAX_PROJECTION_SKILL_BYTES",
                exact_bytes,
            ),
        ):
            self.assertEqual(ProjectionBuilder().build(self.view, self.request()), baseline)
        with (
            patch.object(projection_module, "_MAX_PROJECTION_SKILLS", 2),
            self.assertRaisesRegex(
                ValueError,
                "projection operation skill-count limit.*project capacity",
            ),
        ):
            ProjectionBuilder().build(self.view, self.request())
        with (
            patch.object(
                projection_module,
                "_MAX_PROJECTION_SKILL_BYTES",
                exact_bytes - 1,
            ),
            self.assertRaisesRegex(
                ValueError,
                "projection operation skill-byte limit.*project capacity",
            ),
        ):
            ProjectionBuilder().build(self.view, self.request())

    def test_compact_receipt_rejects_missing_normalized_input_row(self) -> None:
        self.put(self.record("first"))
        self.put(self.record("second"))
        built = ProjectionBuilder().build(self.view, self.request())
        with self.store.transaction(write=True) as database:
            database.execute(
                "DELETE FROM runtime_projection_inputs WHERE projection_id=? "
                "AND ordinal=(SELECT max(ordinal) FROM runtime_projection_inputs "
                "WHERE projection_id=?)",
                (built.receipt.projection_id, built.receipt.projection_id),
            )

        with self.assertRaisesRegex(ValueError, "input rows|identity"):
            self.view.get_projection(built.receipt.projection_id)

    def test_compact_receipt_and_schema_marker_are_explicitly_versioned(self) -> None:
        built = ProjectionBuilder().build(self.view, self.request())
        with self.store.transaction() as database:
            marker = database.execute(
                "SELECT version FROM runtime_schema_migrations WHERE name='projection-search'"
            ).fetchone()[0]
            header = json.loads(
                database.execute(
                    "SELECT receipt_json FROM runtime_projections WHERE projection_id=?",
                    (built.receipt.projection_id,),
                ).fetchone()[0]
            )

        self.assertEqual(marker, "2")
        self.assertEqual(header["storage_schema"], "normalized-receipt-v2")
        self.assertEqual(header["input_count"], len(built.receipt.inputs))
        self.assertRegex(header["inputs_digest"], r"^[a-f0-9]{64}$")

    def test_skill_evidence_is_normalized_beyond_single_json_body_limit(self) -> None:
        record = self.record("many-skills")
        record["applicability"]["declared_skills"] = [  # type: ignore[index]
            f"skill-{number:04d}" for number in range(2_000)
        ]
        self.put(record)

        built = ProjectionBuilder().build(self.view, self.request())
        loaded = self.view.get_projection(built.receipt.projection_id)

        self.assertEqual(loaded, built)
        self.assertEqual(len(loaded.receipt.skill_evidence), 2_000)
        with self.store.transaction() as database:
            rows = database.execute(
                "SELECT count(*) FROM runtime_projection_skills WHERE projection_id=?",
                (built.receipt.projection_id,),
            ).fetchone()[0]
        self.assertEqual(rows, 2_000)

    def test_v1_full_receipt_upgrades_transactionally_and_retries_without_alias(
        self,
    ) -> None:
        self.put(self.record("legacy-evidence"))
        built = ProjectionBuilder().build(self.view, self.request())
        legacy_id = "projection:" + runtime_store_module._legacy_projection_identity_digest(
            built.receipt.request,
            self.principal,
            built.receipt.status,
            built.receipt.digest,
            built.receipt.inputs,
            built.receipt.snapshot_fences,
        )
        legacy_receipt = built.receipt.as_dict()
        legacy_receipt["projection_id"] = legacy_id
        legacy_bytes = json.dumps(
            legacy_receipt,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_projection_inputs SET projection_id=? WHERE projection_id=?",
                (legacy_id, built.receipt.projection_id),
            )
            database.execute(
                "DELETE FROM runtime_projection_skills WHERE projection_id=?",
                (built.receipt.projection_id,),
            )
            database.execute(
                "UPDATE runtime_projections SET projection_id=?, receipt_json=?, "
                "skill_evidence_json='[]' WHERE projection_id=?",
                (legacy_id, legacy_bytes, built.receipt.projection_id),
            )
            database.execute(
                "UPDATE runtime_schema_migrations SET version='1' "
                "WHERE name='projection-search'"
            )

        reopened = RuntimeStore(self.root / "runtime-v2.db", "project-one", "replica-one")
        reopened_view = reopened.for_invocation(self.runtime, self.principal)
        retried = ProjectionBuilder().build(reopened_view, self.request())

        self.assertEqual(retried.receipt.projection_id, legacy_id)
        with reopened.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projections").fetchone()[0],
                1,
            )
            self.assertEqual(
                database.execute(
                    "SELECT receipt_json FROM runtime_projections WHERE projection_id=?",
                    (legacy_id,),
                ).fetchone()[0],
                legacy_bytes,
            )
            self.assertEqual(
                database.execute(
                    "SELECT version FROM runtime_schema_migrations "
                    "WHERE name='projection-search'"
                ).fetchone()[0],
                "2",
            )

    def test_v1_skill_backfill_and_marker_roll_back_together(self) -> None:
        record = self.record("legacy-skill")
        record["applicability"]["declared_skills"] = ["skill-one"]  # type: ignore[index]
        self.put(record)
        built = ProjectionBuilder().build(self.view, self.request())
        legacy_receipt = json.dumps(
            built.receipt.as_dict(),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        legacy_skills = json.dumps(
            [item.as_dict() for item in built.receipt.skill_evidence],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        with self.store.transaction(write=True) as database:
            database.execute("DELETE FROM runtime_projection_skills")
            database.execute(
                "UPDATE runtime_projections SET receipt_json=?, skill_evidence_json=?",
                (legacy_receipt, legacy_skills),
            )
            database.execute(
                "UPDATE runtime_schema_migrations SET version='1' "
                "WHERE name='projection-search'"
            )
        reopened = RuntimeStore(self.root / "runtime-v2.db", "project-one", "replica-one")

        def fail(boundary: str) -> None:
            if boundary == "before-projection-schema-v2-marker":
                raise RuntimeError("injected v2 marker failure")

        with (
            patch("counterfoil_session.runtime_store._projection_checkpoint", side_effect=fail),
            self.assertRaisesRegex(RuntimeError, "marker failure"),
        ):
            reopened.ensure_projection_schema()
        with reopened.transaction() as database:
            self.assertEqual(
                database.execute(
                    "SELECT version FROM runtime_schema_migrations "
                    "WHERE name='projection-search'"
                ).fetchone()[0],
                "1",
            )
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projection_skills").fetchone()[
                    0
                ],
                0,
            )

        reopened.ensure_projection_schema()
        with reopened.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projection_skills").fetchone()[
                    0
                ],
                1,
            )
            self.assertEqual(
                database.execute(
                    "SELECT version FROM runtime_schema_migrations "
                    "WHERE name='projection-search'"
                ).fetchone()[0],
                "2",
            )

    def test_snapshot_fences_stale_new_scoped_candidates_but_not_siblings(self) -> None:
        initial = ProjectionBuilder().build(self.view, self.request())
        self.assertEqual(
            {fence.kind for fence in initial.receipt.snapshot_fences},
            {"contracts", "messages", "parent-contracts", "records", "structure"},
        )

        self.put(
            self.record(
                "sibling-new-required",
                runtime=self.sibling,
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )
        self.assertTrue(self.view.projection_is_fresh(initial.receipt.projection_id))

        self.put(
            self.record(
                "new-required",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )
        self.assertFalse(self.view.projection_is_fresh(initial.receipt.projection_id))

    def test_snapshot_fences_stale_new_messages_contracts_and_parent_contracts(self) -> None:
        built = ProjectionBuilder().build(self.view, self.request())
        envelope = MessageEnvelope.new(
            message_id="projection-message",
            retry_key="projection-message-retry",
            source=self.sibling,
            target=self.runtime,
            source_entity_id="entity-sibling",
            target_entity_id="entity-child",
            kind=MessageKind.QUERY,
            payload={"question": "new unresolved request"},
        )
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_mailbox("
                "message_id, retry_key, target_runtime_id, envelope_json, digest, state, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    envelope.message_id,
                    envelope.retry_key,
                    self.runtime.runtime_id,
                    json.dumps(envelope.as_dict(), sort_keys=True),
                    "0" * 64,
                    "2026-09-22T00:00:00+00:00",
                    "2026-09-22T00:00:00+00:00",
                ),
            )
        self.assertFalse(self.view.projection_is_fresh(built.receipt.projection_id))

        built = ProjectionBuilder().build(self.view, self.request())
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.MANIFEST,
            "new-contract-source",
            "new exact contract bytes",
        )
        self.assertFalse(self.view.projection_is_fresh(built.receipt.projection_id))

        built = ProjectionBuilder().build(self.view, self.request())
        self.put(
            self.record(
                "new-parent-contract",
                runtime=self.project,
                scope=RecordScope.PROJECT_COMMON,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )
        self.assertFalse(self.view.projection_is_fresh(built.receipt.projection_id))

    def test_parent_applicability_is_fenced_and_publication_race_rolls_back(self) -> None:
        registry = RuntimeRegistry(self.store)
        with self.store.transaction(write=True) as database:
            database.executemany(
                "INSERT INTO runtime_registrations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        "registered-child",
                        "entity-child",
                        self.runtime.runtime_id,
                        self.project.runtime_id,
                        "owner:one",
                        "entity-child",
                        "version:1",
                        RegistrationState.RUNTIME_REGISTERED.value,
                        "2026-09-21T00:00:00+00:00",
                        "2026-09-21T00:00:00+00:00",
                    ),
                    (
                        "registered-sibling",
                        "entity-sibling",
                        self.sibling.runtime_id,
                        self.project.runtime_id,
                        "owner:one",
                        "entity-sibling",
                        "version:1",
                        RegistrationState.RUNTIME_REGISTERED.value,
                        "2026-09-21T00:00:00+00:00",
                        "2026-09-21T00:00:00+00:00",
                    ),
                ),
            )
        revision = registry.reparent(
            self.runtime.runtime_id,
            self.sibling.runtime_id,
            registry.structural_revision(),
        )
        self.put(
            self.record(
                "parent-applicable-contract",
                runtime=self.sibling,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )
        built = ProjectionBuilder().build(self.view, self.request())
        self.assertIn("parent-applicable-contract", built.prompt)

        registry.tombstone(
            self.sibling.runtime_id,
            expected_structural_revision=revision,
        )
        self.assertFalse(self.view.projection_is_fresh(built.receipt.projection_id))
        rebuilt = ProjectionBuilder().build(self.view, self.request())
        self.assertNotIn("parent-applicable-contract", rebuilt.prompt)

        registry.restore(
            self.sibling.runtime_id,
            expected_structural_revision=registry.structural_revision(),
        )
        original = self.view.persist_projection

        def tombstone_before_publication(*args: object, **kwargs: object) -> object:
            registry.tombstone(
                self.sibling.runtime_id,
                expected_structural_revision=registry.structural_revision(),
            )
            return original(*args, **kwargs)

        with (
            patch.object(
                self.view,
                "persist_projection",
                side_effect=tombstone_before_publication,
            ),
            self.assertRaisesRegex(ValueError, "changed before publication"),
        ):
            ProjectionBuilder().build(self.view, self.request())
        with self.store.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projections").fetchone()[0],
                2,
            )

    def test_bounded_omission_summary_cannot_crowd_out_launch_required_content(self) -> None:
        self.put(
            self.record(
                "required-contract",
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
                value="required sentinel",
            )
        )
        for number in range(40):
            self.put(
                self.record(
                    f"optional-{number:02d}",
                    value="optional payload " + ("x" * 4_000),
                )
            )

        built = ProjectionBuilder().build(self.view, self.request(4_000))
        omitted = [item for item in built.receipt.inputs if not item.selected]

        self.assertIn("required sentinel", built.prompt)
        self.assertEqual(len(omitted), 40)
        self.assertNotIn("optional-00", built.prompt)
        self.assertIn('"omission_count":40', built.prompt)
        self.assertIn('"omission_digest":', built.prompt)
        self.assertLessEqual(built.receipt.byte_count, 4_000)

    def test_pending_use_summary_size_is_independent_of_distinct_use_names(self) -> None:
        with self.store.transaction(write=True) as database:
            for number in range(300):
                self.store.put_record_in_transaction(
                    database,
                    self.record(
                        f"named-use-{number:03d}",
                        boundary=RequirementBoundary.USE_REQUIRED,
                        use_name=f"use-{number:03d}-" + ("u" * 145),
                        value="v" * 20_000,
                    ),
                )

        with patch(
            "counterfoil_session.projection._exact_omission_summary",
            wraps=projection_module._exact_omission_summary,
        ) as summarize:
            built = ProjectionBuilder().build(self.view, self.request(12_000))

        self.assertEqual(
            sum(not item.selected for item in built.receipt.inputs),
            300,
        )
        self.assertIn('"pending_use_count":300', built.prompt)
        self.assertIn('"pending_use_digest":', built.prompt)
        self.assertNotIn("use-000-", built.prompt)
        self.assertLessEqual(built.receipt.byte_count, 12_000)
        self.assertEqual(summarize.call_count, 1)
        summary = json.loads(
            next(
                line.removeprefix("omissions=")
                for line in built.prompt.splitlines()
                if line.startswith("omissions=")
            )
        )
        omitted = [item for item in built.receipt.inputs if not item.selected]
        expected_rows = json.dumps(
            [item.as_dict() for item in omitted],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        pending_uses = sorted(
            {
                item.use_name
                for item in omitted
                if item.boundary is RequirementBoundary.USE_REQUIRED
                and item.reason_code == "omitted-use-required-overflow"
                and item.use_name is not None
            }
        )
        expected_uses = json.dumps(
            pending_uses,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        self.assertEqual(summary["omission_digest"], hashlib.sha256(expected_rows).hexdigest())
        self.assertEqual(
            summary["pending_use_digest"], hashlib.sha256(expected_uses).hexdigest()
        )

    def test_pending_use_summary_includes_only_applicable_overflow(self) -> None:
        selected = self.record(
            "selected-use",
            boundary=RequirementBoundary.USE_REQUIRED,
            use_name="selected-use",
            relevance=100,
            value="small",
        )
        overflow = self.record(
            "overflow-use",
            boundary=RequirementBoundary.USE_REQUIRED,
            use_name="overflow-use",
            relevance=10,
            value="x" * 20_000,
        )
        not_applicable = self.record(
            "other-work-use",
            boundary=RequirementBoundary.USE_REQUIRED,
            use_name="other-work-use",
            relevance=1,
            value="x" * 20_000,
        )
        not_applicable["applicability"]["projection"]["work_refs"] = [  # type: ignore[index]
            "work-two"
        ]
        self.put(selected)
        self.put(overflow)
        self.put(not_applicable)

        built = ProjectionBuilder().build(self.view, self.request(5_000))
        summary = json.loads(
            next(
                line.removeprefix("omissions=")
                for line in built.prompt.splitlines()
                if line.startswith("omissions=")
            )
        )
        reasons = {item.pin.source_id: item.reason_code for item in built.receipt.inputs}

        self.assertEqual(reasons["selected-use"], "selected-priority")
        self.assertEqual(reasons["overflow-use"], "omitted-use-required-overflow")
        self.assertEqual(reasons["other-work-use"], "omitted-not-applicable")
        self.assertEqual(summary["pending_use_count"], 1)
        expected = json.dumps(["overflow-use"], separators=(",", ":"), sort_keys=True).encode()
        self.assertEqual(summary["pending_use_digest"], hashlib.sha256(expected).hexdigest())

    def test_migrated_launch_uses_persisted_projection_and_legacy_prompt_is_unchanged(
        self,
    ) -> None:
        legacy = {
            "id": "session-one",
            "project": str(self.root),
            "project_id": "project-one",
            "method_revision": 1,
            "method_digest": "a" * 64,
            "method": {f"WS{number:02d}": "method" for number in range(6)},
            "work_ref": None,
            "lane_ref": None,
            "worker_ref": None,
            "purpose": "legacy",
        }
        legacy_prompt, legacy_projection = _prompt_for_launch(legacy, "attachment")
        self.assertEqual(legacy_prompt, prompt_for(legacy, "attachment"))
        self.assertIsNone(legacy_projection)

        migrated = {
            **legacy,
            "runtime_contract": {
                "schema": "counterfoil-runtime-v2",
                "record_schema": 2,
                "replica_id": "replica-one",
                "runtime_id": self.runtime.runtime_id,
                "database": ".counterfoil/state/runtime-v2.db",
                "legacy_database": ".counterfoil/state/work.db",
            },
            "runtime_invocation": self.principal.as_dict() | {"input_byte_budget": 100_000},
            "work_ref": "work-one",
            "purpose": "continue work",
        }
        registry = RuntimeRegistry(self.store)
        with patch("counterfoil_session.project.load_runtime_registry", return_value=registry):
            prompt, built = _prompt_for_launch(migrated, "attachment")

        self.assertIsNotNone(built)
        assert built is not None
        self.assertEqual(prompt, built.prompt)
        self.assertEqual(
            self.view.get_projection(built.receipt.projection_id, built.receipt.digest),
            built,
        )
        (self.root / ".counterfoil").mkdir()
        with patch("counterfoil_session.project.load_runtime_registry", return_value=registry):
            _assert_runtime_projection_fresh(migrated, built)
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.METHOD,
            "project-method",
            json.dumps({"revision": "changed-after-build"}),
        )
        with (
            patch("counterfoil_session.project.load_runtime_registry", return_value=registry),
            self.assertRaisesRegex(ValueError, "stale"),
        ):
            _assert_runtime_projection_fresh(migrated, built)

    def test_migrated_launch_refuses_unsaved_or_broadened_caller_authority(self) -> None:
        base = {
            "id": "session-one",
            "project": str(self.root),
            "project_id": "project-one",
            "method_revision": 1,
            "method_digest": "a" * 64,
            "method": {f"WS{number:02d}": "method" for number in range(6)},
            "work_ref": "work-one",
            "purpose": "continue work",
            "runtime_contract": {
                "schema": "counterfoil-runtime-v2",
                "record_schema": 2,
                "replica_id": "replica-one",
                "runtime_id": self.runtime.runtime_id,
                "database": ".counterfoil/state/runtime-v2.db",
                "legacy_database": ".counterfoil/state/work.db",
            },
        }
        registry = RuntimeRegistry(self.store)
        unsaved = InvocationPrincipal(
            agent_id=None,
            invocation_id="caller-chosen",
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:attacker",),
        )
        with (
            patch("counterfoil_session.project.load_runtime_registry", return_value=registry),
            self.assertRaisesRegex(ValueError, "not saved"),
        ):
            _prompt_for_launch(
                base
                | {"runtime_invocation": unsaved.as_dict() | {"input_byte_budget": 100_000}},
                "attachment",
            )
        with self.store.transaction() as database:
            self.assertIsNone(
                database.execute(
                    "SELECT 1 FROM runtime_invocations WHERE invocation_id='caller-chosen'"
                ).fetchone()
            )
            self.assertEqual(
                database.execute(
                    "SELECT count(*) FROM runtime_projection_contracts"
                ).fetchone()[0],
                0,
            )

        broadened = InvocationPrincipal(
            agent_id="agent-b",
            invocation_id=self.principal.invocation_id,
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one", "owner:attacker"),
        )
        with (
            patch("counterfoil_session.project.load_runtime_registry", return_value=registry),
            self.assertRaisesRegex(ValueError, "saved authority"),
        ):
            _prompt_for_launch(
                base
                | {"runtime_invocation": broadened.as_dict() | {"input_byte_budget": 100_000}},
                "attachment",
            )

    def test_projection_publication_requires_exact_saved_principal(self) -> None:
        broadened = InvocationPrincipal(
            agent_id="agent-a",
            invocation_id=self.principal.invocation_id,
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one", "owner:attacker"),
        )
        direct = RuntimeReadView(self.store, self.runtime, broadened)
        with self.assertRaisesRegex(ValueError, "no longer bound"):
            ProjectionBuilder().build(direct, self.request())

    def test_scope_selection_parent_contract_and_exact_omission_receipts(self) -> None:
        self.put(self.record("project-common", scope=RecordScope.PROJECT_COMMON, relevance=5))
        self.put(self.record("entity", relevance=4))
        self.put(
            self.record(
                "agent-a-state",
                scope=RecordScope.AGENT_SPECIFIC,
                agent_id="agent-a",
                category="agent-state",
            )
        )
        self.put(
            self.record(
                "agent-b-secret",
                scope=RecordScope.AGENT_SPECIFIC,
                agent_id="agent-b",
                value="must never leak",
            )
        )
        self.put(
            self.record(
                "invocation-a-state",
                scope=RecordScope.INVOCATION_SPECIFIC,
                invocation_id="invocation-a",
                category="agent-state",
            )
        )
        self.put(
            self.record(
                "invocation-b-secret",
                scope=RecordScope.INVOCATION_SPECIFIC,
                invocation_id="invocation-b",
                value="must never leak either",
            )
        )
        self.put(
            self.record(
                "parent-contract",
                runtime=self.project,
                scope=RecordScope.PROJECT_COMMON,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
                relevance=100,
            )
        )
        self.put(self.record("parent-unrelated", runtime=self.project, value="not inherited"))
        self.put(self.record("sibling-secret", runtime=self.sibling, value="sibling bytes"))

        built = ProjectionBuilder().build(self.view, self.request())

        input_ids = [item.pin.source_id for item in built.receipt.inputs]
        self.assertEqual(
            input_ids,
            [
                self.runtime.runtime_id,
                "parent-contract",
                "agent-a-state",
                "invocation-a-state",
                "project-common",
                "entity",
            ],
        )
        self.assertNotIn("agent-b-secret", built.prompt)
        self.assertNotIn("invocation-b-secret", built.prompt)
        self.assertNotIn("parent-unrelated", built.prompt)
        self.assertNotIn("sibling-secret", built.prompt)
        self.assertTrue(
            all(item.reason_code and item.pin.revision for item in built.receipt.inputs)
        )
        self.assertEqual(built.receipt.byte_count, len(built.prompt.encode("utf-8")))
        self.assertEqual(self.view.get_projection(built.receipt.projection_id), built)

    def test_projection_bytes_are_immutable_detached_and_unrelated_sibling_change_is_fresh(
        self,
    ) -> None:
        body = {"nested": ["first"]}
        self.put(self.record("evidence", value=body, relevance=7))
        built = ProjectionBuilder().build(self.view, self.request())
        body["nested"].append("late mutation")
        self.put(self.record("sibling", runtime=self.sibling, value="first"))
        sibling_revision = self.record(
            "sibling", runtime=self.sibling, value="changed", revision=1
        )
        self.put(sibling_revision)

        loaded = self.view.get_projection(built.receipt.projection_id, built.receipt.digest)

        self.assertEqual(loaded, built)
        self.assertNotIn("late mutation", loaded.prompt)
        self.assertTrue(self.view.projection_is_fresh(built.receipt.projection_id))

    def test_identical_projection_retry_returns_original_immutable_receipt(self) -> None:
        self.put(self.record("evidence"))
        first = ProjectionBuilder().build(self.view, self.request())
        second = ProjectionBuilder().build(self.view, self.request())

        self.assertEqual(second, first)
        with self.store.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projections").fetchone()[0], 1
            )

    def test_projection_identity_is_bound_to_the_exact_saved_invocation(self) -> None:
        self.put(self.record("shared-evidence"))
        first = ProjectionBuilder().build(self.view, self.request())
        second_principal = InvocationPrincipal(
            agent_id="agent-a",
            invocation_id="invocation-b",
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one",),
        )
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(
                database,
                self.runtime,
                second_principal,
            )
        second_view = self.store.for_invocation(self.runtime, second_principal)
        second = ProjectionBuilder().build(second_view, self.request())

        self.assertNotEqual(first.receipt.projection_id, second.receipt.projection_id)
        self.assertEqual(second.receipt.invocation_id, "invocation-b")
        with self.assertRaisesRegex(ValueError, "Unknown projection"):
            second_view.get_projection(first.receipt.projection_id)

    def test_parent_contract_change_stales_only_projection_that_pinned_it(self) -> None:
        self.put(
            self.record(
                "parent-contract",
                runtime=self.project,
                scope=RecordScope.PROJECT_COMMON,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
            )
        )
        built = ProjectionBuilder().build(self.view, self.request())
        self.put(
            self.record(
                "parent-contract",
                runtime=self.project,
                scope=RecordScope.PROJECT_COMMON,
                category="identity-contract",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
                value="revised",
                revision=1,
            )
        )

        self.assertFalse(self.view.projection_is_fresh(built.receipt.projection_id))

    def test_explicit_method_and_manifest_contracts_are_pinned_and_stale_on_revision(
        self,
    ) -> None:
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.METHOD,
            "project-method",
            json.dumps({"revision": 7, "method": {"WS00": "preserve"}}),
        )
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.MANIFEST,
            "project-manifest",
            json.dumps({"project_id": "project-one", "schema": "counterfoil-project-v1"}),
        )
        built = ProjectionBuilder().build(self.view, self.request())

        selected = {
            (item.pin.source_kind, item.pin.source_id): item
            for item in built.receipt.inputs
            if item.selected
        }
        self.assertIn((ProjectionSourceKind.METHOD, "project-method"), selected)
        self.assertIn((ProjectionSourceKind.MANIFEST, "project-manifest"), selected)
        self.assertIn("<<<COUNTERFOIL_PINNED_PROJECT_CONTRACT>>>", built.prompt)
        self.assertTrue(self.view.projection_is_fresh(built.receipt.projection_id))

        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.METHOD,
            "project-method",
            json.dumps({"revision": 8, "method": {"WS00": "preserve exactly"}}),
        )
        self.assertFalse(self.view.projection_is_fresh(built.receipt.projection_id))

    def test_launch_required_overflow_persists_blocked_receipt_atomically(self) -> None:
        self.put(
            self.record(
                "required-large",
                boundary=RequirementBoundary.LAUNCH_REQUIRED,
                relevance=100,
                value="x" * 8_000,
            )
        )
        with self.assertRaises(ProjectionBlocked) as captured:
            ProjectionBuilder().build(self.view, self.request(2_000))
        receipt = captured.exception.receipt
        self.assertEqual(receipt.status, "blocked")
        self.assertEqual(
            next(
                item.reason_code
                for item in receipt.inputs
                if item.pin.source_id == "required-large"
            ),
            "omitted-launch-required-overflow",
        )
        self.assertEqual(self.view.get_projection(receipt.projection_id).receipt, receipt)

    def test_projection_publication_rolls_back_prompt_and_inputs_together(self) -> None:
        self.put(self.record("evidence"))
        with (
            patch(
                "counterfoil_session.runtime_store._projection_checkpoint",
                side_effect=RuntimeError("crash"),
            ),
            self.assertRaisesRegex(RuntimeError, "crash"),
        ):
            ProjectionBuilder().build(self.view, self.request())
        with self.store.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projections").fetchone()[0], 0
            )
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_projection_inputs").fetchone()[
                    0
                ],
                0,
            )

    def test_requirement_policy_is_strict_owner_governed_data_not_body_prose(self) -> None:
        malicious = self.record(
            "malicious", value={"boundary": "launch-required", "budget": 9_999_999}
        )
        malicious["applicability"] = {}
        self.put(malicious)
        built = ProjectionBuilder().build(self.view, self.request(10_000))
        item = next(item for item in built.receipt.inputs if item.pin.source_id == "malicious")
        self.assertEqual(item.boundary, RequirementBoundary.OPTIONAL)
        self.assertEqual(built.receipt.request.input_byte_budget, 10_000)

        invalid = self.record("invalid-policy")
        invalid["owner_ref"] = None
        with self.assertRaisesRegex(ValueError, "projection policy.*owner"):
            self.put(invalid)


if __name__ == "__main__":
    unittest.main()
