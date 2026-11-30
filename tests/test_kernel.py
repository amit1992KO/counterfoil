from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from counterfoil_harness.adapters import Proposal, step
from counterfoil_harness.demo import LATER, NOW, body, run_demo, seed
from counterfoil_harness.kernel import (
    Harness,
    Ref,
    Store,
    gate_v2_record,
    migrate_v1_record,
)

CONTEXT = {"use_mode": "qualified_internal_lead"}


class KernelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = Store(":memory:")
        self.records = seed(self.store)
        self.harness = Harness(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def correction(self) -> dict:
        old = self.records["observation"].as_dict()
        old.pop("revision")
        old.pop("recorded_at")
        old["payload"]["value"] = "Corrected source assertion"
        old["payload"]["observed_at"] = LATER
        return old

    def grant(self):
        return self.harness.authorize(
            self.records["action"].ref,
            actor="fixture-operator",
            key="grant",
            expires_at="2026-09-05T12:30:00+00:00",
            now=NOW,
            context=CONTEXT,
        )

    def test_reported_assertion_does_not_become_grounded_world_fact(self) -> None:
        self.assertEqual(self.records["observation"].status, "reported")
        invalid = self.correction()
        invalid["status"] = "grounded"
        with self.assertRaisesRegex(ValueError, "silently become"):
            self.store.commit(invalid, expected=1, key="bad-promotion")
        self.assertFalse(
            self.harness.gate(self.records["observation"].ref, "publish", now=NOW).allowed
        )

    def test_multi_role_artifact_preserves_identity(self) -> None:
        draft = body(
            "governing-brief",
            "artifact",
            roles=("artifact", "persistent_state"),
            text="Fixture brief governs a fixture operation",
        )
        record = self.store.commit(draft, expected=0, key="governing")
        self.assertEqual(record.roles, ("artifact", "persistent_state"))

    def test_observation_world_time_is_explicit_and_separate(self) -> None:
        observation = self.records["observation"]
        self.assertIsNone(observation.payload["world_time"])
        invalid = self.correction()
        del invalid["payload"]["world_time"]
        with self.assertRaisesRegex(ValueError, "world_time"):
            self.store.commit(invalid, expected=1, key="missing-world-time")
        invalid["payload"]["world_time"] = "March 2026"
        with self.assertRaisesRegex(ValueError, "world_time_basis"):
            self.store.commit(invalid, expected=1, key="ungrounded-world-time")

    def test_requires_timezone_and_preserves_mutation_isolation(self) -> None:
        invalid = self.correction()
        invalid["payload"]["observed_at"] = "2026-09-05T12:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            self.store.commit(invalid, expected=1, key="naive")
        detached = self.records["observation"].payload
        detached["value"] = "Cannot mutate historical data"
        self.assertNotEqual(detached["value"], self.store.get("source-claim").payload["value"])

    def test_exact_retry_is_idempotent_and_collision_fails(self) -> None:
        correction = self.correction()
        one = self.store.commit(correction, expected=1, key="same", now=LATER)
        two = self.store.commit(correction, expected=1, key="same", now=NOW)
        self.assertEqual(one, two)
        correction["payload"]["value"] = "Different logical operation"
        with self.assertRaisesRegex(ValueError, "different content"):
            self.store.commit(correction, expected=1, key="same")
        self.assertEqual(self.store.get("source-claim").revision, 2)

    def test_lost_update_and_read_conflicts_leave_no_partial_event(self) -> None:
        self.store.commit(self.correction(), expected=1, key="winner", now=LATER)
        count = len(self.store.history())
        with self.assertRaisesRegex(ValueError, "Revision conflict"):
            self.store.commit(self.correction(), expected=1, key="loser")
        with self.assertRaisesRegex(ValueError, "Read conflict"):
            self.store.commit(
                body("new", "artifact", text="stale reasoning"),
                expected=0,
                key="stale-read",
                read_versions=(Ref("source-claim", 1),),
            )
        self.assertEqual(len(self.store.history()), count)

    def test_dangling_dependency_rejected(self) -> None:
        with self.assertRaises(KeyError):
            self.store.commit(
                body("missing", "artifact", refs=(Ref("absent", 1),)),
                expected=0,
                key="dangling",
            )
        with self.assertRaises(KeyError):
            self.store.get("missing")

    def test_material_dependency_cycle_rejected(self) -> None:
        a = self.store.commit(body("a", "artifact"), expected=0, key="a1")
        b = self.store.commit(body("b", "artifact", refs=(a.ref,)), expected=0, key="b1")
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.store.commit(body("a", "artifact", refs=(b.ref,)), expected=1, key="a2")

    def test_target_gating_does_not_block_unrelated_work(self) -> None:
        brief = self.records["comparison-brief"]
        self.assertTrue(
            self.harness.gate(brief.ref, "report", now=NOW, context=CONTEXT).allowed
        )
        # The qualified internal brief does not depend on the open launch-date question.
        dependent = self.store.commit(
            body(
                "dependent",
                "artifact",
                refs=(self.records["uncertainty"].ref, self.records["warrant"].ref),
            ),
            expected=0,
            key="dependent",
        )
        self.assertFalse(
            self.harness.gate(dependent.ref, "publish", now=NOW, context=CONTEXT).allowed
        )

    def test_conditional_validity_cannot_be_used_unconditionally(self) -> None:
        brief = self.records["comparison-brief"].ref
        self.assertFalse(self.harness.gate(brief, "report", now=NOW).allowed)
        self.assertTrue(self.harness.gate(brief, "report", now=NOW, context=CONTEXT).allowed)
        self.assertFalse(self.harness.gate(brief, "publish", now=NOW, context=CONTEXT).allowed)

    def test_inconclusive_is_valid_for_a_narrow_report(self) -> None:
        evidence = self.records["observation"].ref
        result = self.store.commit(
            body(
                "inconclusive-result",
                "warrant",
                status="inconclusive",
                refs=(evidence,),
                purpose="Report the absence of adequate launch evidence",
                rationale=(
                    "Evidence cannot distinguish launch and announcement; "
                    "report that limitation"
                ),
                permitted_uses=["report"],
                conditions={},
            ),
            expected=0,
            key="inconclusive",
        )
        self.assertTrue(self.harness.gate(result.ref, "report", now=NOW).allowed)
        self.assertFalse(self.harness.gate(result.ref, "execute", now=NOW).allowed)

    def test_causal_claim_requires_a_trace_beyond_evidence_count(self) -> None:
        candidate = body(
            "causal",
            "warrant",
            status="grounded",
            refs=(self.records["observation"].ref,),
            purpose="Attribute a result to an intervention",
            rationale="The result followed the intervention",
            claim_kind="causal",
            permitted_uses=["report"],
            conditions={},
        )
        with self.assertRaisesRegex(ValueError, "Causal use needs"):
            self.store.commit(candidate, expected=0, key="causal")

    def test_freshness_expiry_blocks_use_but_does_not_delete_history(self) -> None:
        result = self.harness.gate(
            self.records["comparison-brief"].ref,
            "report",
            now="2026-09-05T14:00:00+00:00",
            context=CONTEXT,
        )
        self.assertFalse(result.allowed)
        self.assertTrue(any("re-observation" in reason for reason in result.reasons))
        self.assertEqual(self.store.get("source-claim", 1).revision, 1)

    def test_no_observation_does_not_establish_stability(self) -> None:
        ref = self.records["observation"].ref
        self.assertEqual(self.harness.stability(ref, ref), "not_reobserved")
        observed = self.correction()
        observed["id"] = "source-reobserved"
        observed["payload"]["value"] = self.records["observation"].payload["value"]
        same = self.store.commit(observed, expected=0, key="reobserve", now=LATER)
        self.assertEqual(self.harness.stability(ref, same.ref), "observed_no_change")
        observed["id"] = "source-other-method"
        observed["payload"]["comparability_key"] = "different"
        different = self.store.commit(observed, expected=0, key="not-comparable", now=LATER)
        self.assertEqual(self.harness.stability(ref, different.ref), "not_comparable")

    def test_selective_recovery_preserves_historical_completion(self) -> None:
        before = self.records["comparison-brief"].payload["historical_completion"]
        self.store.commit(self.correction(), expected=1, key="correction", now=LATER)
        impact = self.store.impact("source-claim")
        self.assertIn("comparison-brief", impact)
        self.assertIn("save-brief", impact)
        self.assertNotIn("research-format", impact)
        self.assertEqual(
            self.store.get("comparison-brief").payload["historical_completion"], before
        )
        self.assertFalse(
            self.harness.gate(
                self.records["comparison-brief"].ref, "report", now=LATER, context=CONTEXT
            ).allowed
        )

    def test_new_observability_does_not_automatically_create_a_fact(self) -> None:
        capsule = self.harness.capsule("research-001", now=NOW)
        entry = next(a for a in capsule["agenda"] if a["target"] == "adjacent-product")
        self.assertEqual(entry["operation"], "assess_plausible_relevance")
        self.assertEqual(self.store.get("adjacent-product").status, "candidate")
        self.assertGreater(len(capsule["concerns"]["source-claim"]), 1)

    def test_candidate_not_reusable_and_role_cannot_bypass_promotion(self) -> None:
        candidate = self.records["learning"]
        self.assertFalse(self.harness.gate(candidate.ref, "reuse", now=NOW).allowed)
        invalid = body("fake-knowledge", "artifact", roles=("knowledge",))
        with self.assertRaisesRegex(ValueError, "validated learning"):
            self.store.commit(invalid, expected=0, key="fake-knowledge")

    def test_v2_knowledge_classification_does_not_grant_reuse_authority(self) -> None:
        record = {
            "id": "lesson-1",
            "runtime_id": "entity-1",
            "scope": "entity-specific",
            "semantic_class": "knowledge",
            "provenance": ["incident-1@1"],
            "applicability": {"entity_type": "campaign"},
            "uncertainty": ["Only observed once"],
            "corrections": [],
            "body": {
                "statement": "Check attribution lag before pausing",
                "permitted_uses": ["reuse"],
            },
        }

        missing_evidence = gate_v2_record(
            record,
            "reuse",
            current_evidence=False,
            context={"entity_type": "campaign"},
        )
        wrong_use = gate_v2_record(
            record,
            "publish",
            current_evidence=True,
            context={"entity_type": "campaign"},
        )
        wrong_context = gate_v2_record(
            record,
            "reuse",
            current_evidence=True,
            context={"entity_type": "product"},
        )
        allowed = gate_v2_record(
            record,
            "reuse",
            current_evidence=True,
            context={"entity_type": "campaign"},
        )

        self.assertFalse(missing_evidence.allowed)
        self.assertFalse(wrong_use.allowed)
        self.assertFalse(wrong_context.allowed)
        self.assertTrue(allowed.allowed)

    def test_v1_kernel_record_maps_without_semantic_laundering(self) -> None:
        legacy = self.records["learning"]

        migrated = migrate_v1_record(legacy, runtime_id="runtime-1")

        self.assertEqual(migrated["id"], legacy.id)
        self.assertEqual(migrated["semantic_class"], "knowledge")
        self.assertEqual(migrated["legacy"]["schema"], "counterfoil-kernel-record-v1")
        self.assertEqual(migrated["legacy"]["status"], legacy.status)
        self.assertEqual(migrated["legacy"]["body"], legacy.as_dict())
        self.assertNotIn("status", migrated)
        self.assertNotIn("promoted", migrated["body"])
        self.assertEqual(migrated["applicability"], {})
        self.assertEqual(migrated["corrections"], [])

    def test_learning_promotion_requires_fit_and_reopens_on_drift(self) -> None:
        promoted = body(
            "validated-learning",
            "learning",
            roles=("knowledge",),
            status="grounded",
            refs=(self.records["warrant"].ref,),
            promoted=True,
            permitted_uses=["reuse"],
            conditions={"category": "ingredient-defined"},
            validation_basis="Fictional reviewed cases including negative cases",
            authority="Question-generation hint only",
            defeaters=["Unrelated customer need"],
        )
        record = self.store.commit(promoted, expected=0, key="promote")
        good = {**CONTEXT, "category": "ingredient-defined"}
        bad = {**CONTEXT, "category": "software"}
        self.assertTrue(self.harness.gate(record.ref, "reuse", now=NOW, context=good).allowed)
        self.assertFalse(self.harness.gate(record.ref, "reuse", now=NOW, context=bad).allowed)
        self.store.commit(self.correction(), expected=1, key="drift", now=LATER)
        self.assertFalse(
            self.harness.gate(record.ref, "reuse", now=LATER, context=good).allowed
        )

    def test_model_cannot_supply_authorization_record(self) -> None:
        forged = body("forged", "authorization", status="authorized")
        with self.assertRaisesRegex(ValueError, "cannot mint"):
            self.store.commit(forged, expected=0, key="forged")

    def test_ungrounded_learning_cannot_be_promoted_by_flag_alone(self) -> None:
        invalid = body(
            "weak-learning",
            "learning",
            roles=("knowledge",),
            status="ungrounded",
            refs=(self.records["warrant"].ref,),
            promoted=True,
            permitted_uses=["reuse"],
            conditions=CONTEXT,
            validation_basis="Unjustified fixture basis",
            authority="Question hint",
            defeaters=["Different context"],
        )
        with self.assertRaisesRegex(ValueError, "Promoted learning needs"):
            self.store.commit(invalid, expected=0, key="weak-learning")

    def test_prior_receipt_survives_expiry_and_context_reconstruction(self) -> None:
        grant = self.grant()
        action = self.records["action"].ref
        receipt = self.harness.simulate(action, grant.ref, now=NOW, context=CONTEXT)
        after_expiry = self.harness.capsule("research-001", now="2026-09-05T14:00:00+00:00")
        self.assertIn(receipt, after_expiry["simulation_receipts"])
        self.assertEqual(self.store.receipts("research-001"), (receipt,))

    def test_cross_work_capsule_includes_current_corrections_and_historical_evidence(
        self,
    ) -> None:
        self.store.commit(
            body(
                "other",
                "work",
                work="other",
                title="Other work",
                outcome="Use shared evidence",
                operative_interpretation="Compare",
            ),
            expected=0,
            key="other",
        )
        self.store.commit(
            body(
                "other-artifact",
                "artifact",
                work="other",
                refs=(self.records["observation"].ref,),
            ),
            expected=0,
            key="other-artifact",
        )
        self.store.commit(self.correction(), expected=1, key="correction", now=LATER)
        capsule = self.harness.capsule("other", now=LATER)
        references = {(r["id"], r["revision"]) for r in capsule["records"]}
        self.assertIn(("source-claim", 1), references)
        self.assertIn(("source-claim", 2), references)

    def test_authorization_does_not_remove_an_epistemic_gate(self) -> None:
        self.store.commit(self.correction(), expected=1, key="change", now=LATER)
        with self.assertRaisesRegex(ValueError, "not execution-ready"):
            self.grant()

    def test_simulation_retry_has_one_receipt_and_no_external_effect(self) -> None:
        grant = self.grant()
        action = self.records["action"].ref
        one = self.harness.simulate(action, grant.ref, now=NOW, context=CONTEXT)
        two = self.harness.simulate(action, grant.ref, now=LATER, context=CONTEXT)
        self.assertEqual(one, two)
        self.assertFalse(one["external_effect"])
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM simulations").fetchone()[0], 1
        )

    def test_authorized_action_is_rechecked_after_underlying_change(self) -> None:
        grant = self.grant()
        self.store.commit(self.correction(), expected=1, key="changed", now=LATER)
        with self.assertRaisesRegex(ValueError, "readiness revoked"):
            self.harness.simulate(
                self.records["action"].ref, grant.ref, now=LATER, context=CONTEXT
            )
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM simulations").fetchone()[0], 0
        )

    def test_changed_material_shape_invalidates_prior_authorization(self) -> None:
        grant = self.grant()
        action = self.records["action"].as_dict()
        action.pop("revision")
        action.pop("recorded_at")
        action["payload"]["shape"]["target"] = "different-destination"
        revised = self.store.commit(action, expected=1, key="new-shape", now=LATER)
        with self.assertRaisesRegex(ValueError, "material action shape"):
            self.harness.simulate(revised.ref, grant.ref, now=LATER, context=CONTEXT)

    def test_expired_and_changed_context_authorization_cannot_simulate(self) -> None:
        grant = self.grant()
        action = self.records["action"].ref
        with self.assertRaisesRegex(ValueError, "expired"):
            self.harness.simulate(
                action, grant.ref, now="2026-09-05T12:30:00+00:00", context=CONTEXT
            )
        with self.assertRaisesRegex(ValueError, "context changed"):
            self.harness.simulate(action, grant.ref, now=NOW, context={})

    def test_two_store_connections_reject_stale_writer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "work.db"
            first, second = Store(path), Store(path)
            try:
                seed(first)
                read = second.get("source-claim")
                first.commit(self.correction(), expected=1, key="first", now=LATER)
                with self.assertRaisesRegex(ValueError, "Revision conflict"):
                    second.commit(self.correction(), expected=read.revision, key="second")
                self.assertEqual(second.get("source-claim").revision, 2)
            finally:
                first.close()
                second.close()

    def test_model_adapter_consumes_capsule_and_commits_bounded_proposal(self) -> None:
        parent = self

        class FixtureReasoner:
            def propose(self, capsule: dict) -> tuple[Proposal, ...]:
                parent.assertEqual(capsule["work"]["id"], "research-001")
                value = body(
                    "next-inquiry",
                    "frontier",
                    status="candidate",
                    cue="Existing ingredient lead",
                    next_inquiry="Compare user needs",
                )
                return (
                    Proposal.create(
                        value, expected=0, key="model-turn-1", reads=(Ref("research-001", 1),)
                    ),
                )

        accepted = step(self.store, "research-001", FixtureReasoner())
        self.assertEqual(accepted[0].id, "next-inquiry")
        self.assertEqual(step(self.store, "research-001", FixtureReasoner()), accepted)

    def test_adapter_rejects_cross_work_proposals_before_any_write(self) -> None:
        class WrongWorkReasoner:
            def propose(self, capsule: dict) -> tuple[Proposal, ...]:
                valid = body("would-write", "artifact")
                invalid = body("wrong", "artifact", work="different-work")
                return tuple(
                    Proposal.create(b, expected=0, key=b["id"], reads=())
                    for b in (valid, invalid)
                )

        count = len(self.store.history())
        with self.assertRaisesRegex(ValueError, "different work"):
            step(self.store, "research-001", WrongWorkReasoner())
        self.assertEqual(len(self.store.history()), count)

    def test_capsule_contains_referenced_versions_and_explicit_coverage(self) -> None:
        self.store.commit(self.correction(), expected=1, key="refresh", now=LATER)
        capsule = self.harness.capsule("research-001", now=LATER)
        refs = {(r["id"], r["revision"]) for r in capsule["records"]}
        self.assertIn(("source-claim", 1), refs)
        self.assertIn(("source-claim", 2), refs)
        self.assertIn("external changes unobserved", capsule["coverage"])


class DemoTests(unittest.TestCase):
    def test_new_database_can_use_a_new_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "new-directory" / "work.db"
            store = Store(path)
            try:
                self.assertTrue(path.is_file())
            finally:
                store.close()

    def test_end_to_end_restart_and_two_domains(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report = run_demo(str(Path(temp) / "demo.db"), str(Path(temp) / "output"))
            self.assertTrue(report["qualified_report_before_change"]["allowed"])
            self.assertFalse(report["unjustified_publication"]["allowed"])
            self.assertFalse(report["qualified_report_after_change"]["allowed"])
            self.assertTrue(report["stale_authorized_action_blocked"])
            self.assertTrue(report["restart_preserves_work_identity"])
            self.assertTrue(report["restart_preserves_recovery_agenda"])
            self.assertTrue(report["software_local_report"]["allowed"])
            self.assertFalse(report["software_unjustified_deployment"]["allowed"])
            saved = json.loads((Path(temp) / "output/report.json").read_text())
            self.assertEqual(saved, report)

    def test_source_documents_match_original_manifest(self) -> None:
        import hashlib

        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "sources/manifest.json").read_text())
        for name, digest in manifest["files"].items():
            self.assertEqual(
                hashlib.sha256((root / "sources" / name).read_bytes()).hexdigest(), digest
            )


if __name__ == "__main__":
    unittest.main()
