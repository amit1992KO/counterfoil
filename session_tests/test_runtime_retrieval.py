from __future__ import annotations

import unittest

from astra_session.projection import ProjectionBuilder
from astra_session.runtime_contracts import RequirementBoundary, RuntimeAddress
from astra_session.runtime_retrieval import RetrievalService, UseGate
from session_tests.test_projection import ProjectionFixture


class RuntimeRetrievalTests(ProjectionFixture):
    def test_exact_indexed_search_pages_beyond_legacy_caps_and_bound_cursor_context(
        self,
    ) -> None:
        with self.store.transaction(write=True) as database:
            for number in range(550):
                self.store.put_record_in_transaction(
                    database,
                    self.record(f"record-{number:04d}", value=number),
                )
        service = RetrievalService(self.view)

        first = service.search_page(self.runtime, "kind:note", cursor=None, limit=100)
        seen = list(first.items)
        page = first
        while page.next_cursor is not None:
            page = service.search_page(
                self.runtime,
                "kind:note",
                cursor=page.next_cursor,
                limit=100,
            )
            seen.extend(page.items)

        self.assertEqual(len(seen), 550)
        self.assertFalse(first.complete)
        self.assertTrue(page.complete)
        self.assertEqual(first.target_runtime, self.runtime)
        self.assertEqual(first.governing_runtime, self.runtime)
        self.assertTrue(first.source_revisions)
        self.assertEqual(first.limits["page_items"], 100)
        with self.assertRaisesRegex(ValueError, "cursor"):
            service.search_page(
                self.runtime, "semantic_class:information", first.next_cursor, 100
            )
        with self.assertRaisesRegex(ValueError, "unsupported"):
            service.search_page(self.runtime, "text:any words", None, 100)

    def test_history_and_relationship_pages_bind_operation_record_query_and_limit(self) -> None:
        self.put(self.record("history"))
        for revision in range(1, 121):
            self.put(self.record("history", revision=revision, value=revision))
        with self.store.transaction(write=True) as database:
            for number in range(205):
                self.store.append_edge_in_transaction(
                    database,
                    runtime_id=self.runtime.runtime_id,
                    source_ref="history",
                    target_ref=f"target-{number}",
                    kind="related",
                    body={"number": number},
                )
        service = RetrievalService(self.view)
        history = service.page_history(self.runtime, "history", None, 100)
        relationships = service.page_relationships(self.runtime, None, 100, kind="related")

        self.assertEqual(len(history.items), 100)
        self.assertFalse(history.complete)
        self.assertEqual(len(relationships.items), 100)
        self.assertFalse(relationships.complete)
        with self.assertRaisesRegex(ValueError, "cursor"):
            service.page_relationships(self.runtime, history.next_cursor, 100, kind="related")
        with self.assertRaisesRegex(ValueError, "cursor"):
            service.page_history(self.runtime, "history", history.next_cursor, 50)

    def test_cross_runtime_read_requires_persisted_grant_and_never_rebinds_governing_view(
        self,
    ) -> None:
        self.put(self.record("sibling-record", runtime=self.sibling, value="shared"))
        service = RetrievalService(self.view)
        with self.assertRaisesRegex(ValueError, "grant"):
            service.get_record(self.sibling, "sibling-record")

        self.store.save_runtime_read_grant(
            self.runtime,
            self.sibling,
            grant_id="grant-child-sibling",
            owner_ref="owner:one",
            operations=("get", "history", "relationships", "search", "supplement"),
        )
        result = service.get_record(self.sibling, "sibling-record")

        self.assertEqual(result.items[0]["id"], "sibling-record")
        self.assertEqual(result.governing_runtime, self.runtime)
        self.assertEqual(result.target_runtime, self.sibling)
        self.assertEqual(self.view.address, self.runtime)

    def test_use_required_overflow_blocks_only_named_use_then_fresh_supplement_clears_it(
        self,
    ) -> None:
        self.put(
            self.record(
                "large-decision-evidence",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=100,
                value="e" * 8_000,
            )
        )
        self.put(
            self.record(
                "large-other-evidence",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="send-message",
                relevance=90,
                value="m" * 8_000,
            )
        )
        built = ProjectionBuilder().build(self.view, self.request(4_000))
        gate = UseGate(self.view)
        service = RetrievalService(self.view)

        self.assertEqual(
            gate.check("invocation-a", "publish-decision", built.receipt.projection_id).status,
            "missing-required",
        )
        self.assertEqual(
            gate.check("invocation-a", "unaffected-work", built.receipt.projection_id).status,
            "allowed",
        )
        supplement = service.complete_staged_read(
            built.receipt.projection_id,
            "publish-decision",
            byte_budget=20_000,
        )
        self.assertEqual(
            gate.check("invocation-a", "publish-decision", built.receipt.projection_id).status,
            "allowed",
        )
        self.assertEqual(
            gate.check("invocation-a", "send-message", built.receipt.projection_id).status,
            "missing-required",
        )
        self.assertEqual(
            self.view.get_supplement(supplement.supplement_id, supplement.digest),
            supplement,
        )
        self.assertTrue(
            self.view.get_supplement_content(
                supplement.supplement_id, supplement.digest
            ).startswith("ASTRA_CONTEXT_SUPPLEMENT_V1\n")
        )

        self.put(
            self.record(
                "large-decision-evidence",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=100,
                value="changed",
                revision=1,
            )
        )
        self.assertEqual(
            gate.check("invocation-a", "publish-decision", built.receipt.projection_id).status,
            "stale-required",
        )

    def test_skill_evidence_states_remain_independent_and_retrieved_text_grants_nothing(
        self,
    ) -> None:
        malicious = self.record(
            "malicious",
            value={
                "parent_runtime": self.sibling.runtime_id,
                "owner_ref": "owner:attacker",
                "permission": "all",
                "credential": "secret",
                "skill": {"loaded": True, "called": True},
            },
        )
        malicious["applicability"] = {
            "projection": {
                "category": "evidence",
                "boundary": "optional",
                "use_name": None,
                "relevance": 1,
                "work_refs": [],
            },
            "declared_skills": ["untrusted-skill"],
        }
        self.put(malicious)
        built = ProjectionBuilder().build(self.view, self.request())
        skill = built.receipt.skill_evidence[0]

        self.assertNotEqual(skill.declared, "not-observed")
        self.assertEqual(skill.available, "unknown")
        self.assertEqual(skill.loaded, "not-observed")
        self.assertEqual(skill.called, "not-observed")
        self.assertEqual(skill.applied, "not-observed")
        self.assertEqual(skill.outcome_observed, "not-observed")
        with self.assertRaisesRegex(ValueError, "grant"):
            RetrievalService(self.view).get_record(self.sibling, "missing")

    def test_query_plans_use_named_search_and_receipt_indexes(self) -> None:
        self.store.ensure_projection_schema()
        with self.store.transaction() as database:
            plans = {
                "kind": database.execute(
                    "EXPLAIN QUERY PLAN SELECT sequence, id, revision FROM runtime_records "
                    "INDEXED BY runtime_records_by_kind "
                    "WHERE runtime_id=? AND json_extract(body, '$.kind')=? AND sequence>? "
                    "ORDER BY sequence LIMIT ?",
                    (self.runtime.runtime_id, "note", 0, 100),
                ).fetchall(),
                "projection": database.execute(
                    "EXPLAIN QUERY PLAN SELECT projection_id FROM runtime_projections "
                    "WHERE invocation_id=? "
                    "ORDER BY created_at DESC, projection_id DESC LIMIT 1",
                    ("invocation-a",),
                ).fetchall(),
                "use": database.execute(
                    "EXPLAIN QUERY PLAN SELECT ordinal FROM runtime_projection_inputs "
                    "WHERE projection_id=? AND boundary=? AND use_name=? AND selected=0 "
                    "ORDER BY ordinal",
                    (
                        "projection",
                        "use-required",
                        "publish",
                    ),
                ).fetchall(),
            }
        details = {name: " ".join(str(row[3]) for row in rows) for name, rows in plans.items()}
        self.assertIn("runtime_records_by_kind", details["kind"])
        self.assertIn("runtime_projections_by_invocation", details["projection"])
        self.assertIn("runtime_projection_inputs_by_use", details["use"])

    def test_strict_budget_target_and_body_validation(self) -> None:
        with self.assertRaisesRegex(ValueError, "budget"):
            self.request(True)  # type: ignore[arg-type]
        service = RetrievalService(self.view)
        for limit in (True, 0, 1_001):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "limit"):
                service.search_page(self.runtime, "kind:note", None, limit)  # type: ignore[arg-type]
        foreign = RuntimeAddress("project-two", "replica-one", "runtime-child")
        with self.assertRaisesRegex(ValueError, "target"):
            service.get_record(foreign, "record")


if __name__ == "__main__":
    unittest.main()
