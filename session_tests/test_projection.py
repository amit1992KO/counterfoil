from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from astra_session.launch import (
    _assert_runtime_projection_fresh,
    _prompt_for_launch,
    prompt_for,
)
from astra_session.projection import ProjectionBlocked, ProjectionBuilder
from astra_session.runtime_contracts import (
    InvocationPrincipal,
    ProjectionRequest,
    ProjectionSourceKind,
    RecordScope,
    RequirementBoundary,
    RuntimeAddress,
    SemanticClass,
)
from astra_session.runtime_registry import RuntimeRegistry
from astra_session.runtime_store import RuntimeStore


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
                "schema": "astra-runtime-v2",
                "record_schema": 2,
                "replica_id": "replica-one",
                "runtime_id": self.runtime.runtime_id,
                "database": ".astra/state/runtime-v2.db",
                "legacy_database": ".astra/state/work.db",
            },
            "runtime_invocation": self.principal.as_dict() | {"input_byte_budget": 100_000},
            "work_ref": "work-one",
            "purpose": "continue work",
        }
        registry = RuntimeRegistry(self.store)
        with patch("astra_session.project.load_runtime_registry", return_value=registry):
            prompt, built = _prompt_for_launch(migrated, "attachment")

        self.assertIsNotNone(built)
        assert built is not None
        self.assertEqual(prompt, built.prompt)
        self.assertEqual(
            self.view.get_projection(built.receipt.projection_id, built.receipt.digest),
            built,
        )
        with patch("astra_session.project.load_runtime_registry", return_value=registry):
            _assert_runtime_projection_fresh(migrated, built)
        self.store.save_projection_contract_source(
            self.runtime,
            ProjectionSourceKind.METHOD,
            "project-method",
            json.dumps({"revision": "changed-after-build"}),
        )
        with (
            patch("astra_session.project.load_runtime_registry", return_value=registry),
            self.assertRaisesRegex(ValueError, "stale"),
        ):
            _assert_runtime_projection_fresh(migrated, built)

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
            json.dumps({"project_id": "project-one", "schema": "astra-project-v1"}),
        )
        built = ProjectionBuilder().build(self.view, self.request())

        selected = {
            (item.pin.source_kind, item.pin.source_id): item
            for item in built.receipt.inputs
            if item.selected
        }
        self.assertIn((ProjectionSourceKind.METHOD, "project-method"), selected)
        self.assertIn((ProjectionSourceKind.MANIFEST, "project-manifest"), selected)
        self.assertIn("<<<ASTRA_PINNED_PROJECT_CONTRACT>>>", built.prompt)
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
                "astra_session.runtime_store._projection_checkpoint",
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
