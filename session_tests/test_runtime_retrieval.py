from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from counterfoil_session.projection import ProjectionBuilder
from counterfoil_session.runtime_contracts import RequirementBoundary, RuntimeAddress
from counterfoil_session.runtime_retrieval import RetrievalService, UseGate
from session_tests.test_projection import ProjectionFixture


class RuntimeRetrievalTests(ProjectionFixture):
    def test_non_applicable_named_use_is_receipt_only_not_a_gate(self) -> None:
        record = self.record(
            "other-work-required",
            boundary=RequirementBoundary.USE_REQUIRED,
            use_name="publish-decision",
            value="not for this work",
        )
        record["applicability"]["projection"]["work_refs"] = ["different-work"]
        self.put(record)
        built = ProjectionBuilder().build(self.view, self.request())
        item = next(
            item for item in built.receipt.inputs if item.pin.source_id == "other-work-required"
        )
        self.assertEqual(item.reason_code, "omitted-not-applicable")
        self.assertEqual(
            UseGate(self.view)
            .check("invocation-a", "publish-decision", built.receipt.projection_id)
            .status,
            "allowed",
        )
        with self.assertRaisesRegex(ValueError, "no pending staged requirements"):
            RetrievalService(self.view).complete_staged_read(
                built.receipt.projection_id,
                "publish-decision",
                byte_budget=10_000,
            )

    def test_selected_use_required_pin_becomes_stale_without_supplement(self) -> None:
        self.put(
            self.record(
                "selected-decision-evidence",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=100,
                value="selected before launch",
            )
        )
        built = ProjectionBuilder().build(self.view, self.request())
        gate = UseGate(self.view)
        self.assertEqual(
            gate.check("invocation-a", "publish-decision", built.receipt.projection_id).status,
            "allowed",
        )

        self.put(
            self.record(
                "selected-decision-evidence",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=100,
                value="changed after launch",
                revision=1,
            )
        )

        decision = gate.check("invocation-a", "publish-decision", built.receipt.projection_id)
        self.assertEqual(decision.status, "stale-required")
        self.assertEqual(decision.blockers, ("selected-decision-evidence",))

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
            ).startswith("COUNTERFOIL_CONTEXT_SUPPLEMENT_V1\n")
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

    def test_named_use_gate_rechecks_all_pins_after_supplement_resolution(self) -> None:
        self.put(
            self.record(
                "selected-use-pin",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=100,
                value="selected",
            )
        )
        self.put(
            self.record(
                "omitted-use-pin",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=90,
                value="x" * 8_000,
            )
        )
        built = ProjectionBuilder().build(self.view, self.request(4_000))
        selected = next(
            item for item in built.receipt.inputs if item.pin.source_id == "selected-use-pin"
        )
        omitted = next(
            item for item in built.receipt.inputs if item.pin.source_id == "omitted-use-pin"
        )
        self.assertTrue(selected.selected)
        self.assertEqual(omitted.reason_code, "omitted-use-required-overflow")
        gate = UseGate(self.view)
        before = gate.check("invocation-a", "publish-decision", built.receipt.projection_id)
        self.assertEqual(before.status, "missing-required")
        self.assertEqual(before.blockers, ("omitted-use-pin",))
        RetrievalService(self.view).complete_staged_read(
            built.receipt.projection_id,
            "publish-decision",
            byte_budget=20_000,
        )
        self.assertEqual(
            gate.check("invocation-a", "publish-decision", built.receipt.projection_id).status,
            "allowed",
        )

        resolve = self.view.supplement_for_use

        def change_selected_during_resolution(*args: object) -> object:
            supplement = resolve(*args)
            self.put(
                self.record(
                    "selected-use-pin",
                    boundary=RequirementBoundary.USE_REQUIRED,
                    use_name="publish-decision",
                    relevance=100,
                    value="changed during gate",
                    revision=1,
                )
            )
            return supplement

        with patch.object(
            self.view,
            "supplement_for_use",
            side_effect=change_selected_during_resolution,
        ):
            raced = gate.check("invocation-a", "publish-decision", built.receipt.projection_id)
        self.assertEqual(raced.status, "stale-required")
        self.assertIn("selected-use-pin", raced.blockers)

    def test_named_use_membership_stales_only_the_affected_use(self) -> None:
        self.put(
            self.record(
                "initial-use-pin",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
                relevance=100,
            )
        )
        built = ProjectionBuilder().build(self.view, self.request())
        gate = UseGate(self.view)
        self.put(
            self.record(
                "different-new-use-pin",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="send-message",
            )
        )
        self.assertEqual(
            gate.check("invocation-a", "publish-decision", built.receipt.projection_id).status,
            "allowed",
        )
        self.put(
            self.record(
                "same-new-use-pin",
                boundary=RequirementBoundary.USE_REQUIRED,
                use_name="publish-decision",
            )
        )
        decision = gate.check("invocation-a", "publish-decision", built.receipt.projection_id)
        self.assertEqual(decision.status, "stale-required")
        self.assertEqual(decision.blockers, ("same-new-use-pin",))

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
        search_plans = {
            "record_id": self.view.search_query_plan("record_id", "record-0001"),
            "semantic_class": self.view.search_query_plan("semantic_class", "information"),
            "kind": self.view.search_query_plan("kind", "note"),
        }
        with self.store.transaction() as database:
            plans = {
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
        expected_indexes = {
            "record_id": "sqlite_autoindex_runtime_head_search_1",
            "semantic_class": "runtime_head_search_by_semantic",
            "kind": "runtime_head_search_by_kind",
        }
        for field, plan in search_plans.items():
            detail = " ".join(plan)
            self.assertIn(expected_indexes[field], detail)
            self.assertNotIn("SCAN r", detail)
            self.assertNotIn("SCAN runtime_records", detail)
            self.assertNotIn("TEMP B-TREE", detail)
        self.assertIn("runtime_projections_by_invocation", details["projection"])
        self.assertIn("runtime_projection_inputs_by_use", details["use"])

    def test_projection_schema_backfill_is_marked_once_and_search_never_repeats_it(
        self,
    ) -> None:
        self.put(self.record("backfill-record"))
        with self.store.transaction(write=True) as database:
            original = tuple(
                database.execute(
                    "SELECT * FROM runtime_records WHERE id='backfill-record'"
                ).fetchone()
            )
            for table in (
                "runtime_projection_inputs",
                "runtime_projections",
                "runtime_context_supplements",
                "runtime_read_grants",
                "runtime_head_search",
                "runtime_projection_contract_heads",
                "runtime_projection_contracts",
                "runtime_schema_migrations",
            ):
                database.execute(f"DROP TABLE {table}")
            database.execute("DROP INDEX runtime_records_by_kind")
            database.execute("DROP INDEX runtime_heads_by_semantic")

        installers = tuple(
            type(self.store)(
                self.store.path,
                self.store.project_id,
                self.store.replica_id,
            )
            for _ in range(2)
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(lambda store: store.ensure_projection_schema(), installers))
        with self.store.transaction(write=True) as database:
            markers = database.execute(
                "SELECT name, version FROM runtime_schema_migrations"
            ).fetchall()
            indexed = database.execute(
                "SELECT revision FROM runtime_head_search WHERE record_id='backfill-record'"
            ).fetchone()
            retained = tuple(
                database.execute(
                    "SELECT * FROM runtime_records WHERE id='backfill-record'"
                ).fetchone()
            )
            columns = tuple(
                row["name"]
                for row in database.execute("PRAGMA table_info(runtime_head_search)")
            )
            database.execute(
                "CREATE TRIGGER reject_repeated_projection_backfill "
                "BEFORE INSERT ON runtime_head_search BEGIN "
                "SELECT RAISE(ABORT, 'projection backfill repeated'); END"
            )
        self.assertEqual(
            [tuple(row) for row in markers],
            [("projection-search", "2")],
        )
        self.assertEqual(indexed["revision"], 1)
        self.assertEqual(retained, original)
        self.assertEqual(
            columns,
            (
                "record_id",
                "runtime_id",
                "head_sequence",
                "revision",
                "semantic_class",
                "kind",
            ),
        )

        type(self.store)(
            self.store.path,
            self.store.project_id,
            self.store.replica_id,
        ).ensure_projection_schema()
        page = RetrievalService(self.view).search_page(self.runtime, "kind:note", None, 100)
        self.assertEqual([item["id"] for item in page.items], ["backfill-record"])

        with self.store.transaction(write=True) as database:
            database.execute("DROP TRIGGER reject_repeated_projection_backfill")
        revised = self.record("backfill-record", revision=1)
        revised["body"] = {"kind": "decision", "value": "revised"}
        self.put(revised)
        service = RetrievalService(self.view)
        self.assertEqual(service.search_page(self.runtime, "kind:note", None, 100).items, ())
        self.assertEqual(
            [
                item["revision"]
                for item in service.search_page(self.runtime, "kind:decision", None, 100).items
            ],
            [2],
        )
        rollback = self.record("backfill-record", revision=2)
        rollback["body"] = {"kind": "note", "value": "must roll back"}
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with self.store.transaction(write=True) as database:
                self.store.put_record_in_transaction(database, rollback)
                raise RuntimeError("rollback")
        self.assertEqual(service.search_page(self.runtime, "kind:note", None, 100).items, ())
        self.assertEqual(
            [
                item["revision"]
                for item in service.search_page(self.runtime, "kind:decision", None, 100).items
            ],
            [2],
        )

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
