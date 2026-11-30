from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from counterfoil_session.assessment import (
    assert_fresh,
    assess,
    assessment_history,
    assessment_input_template,
    inspect_work,
    list_assessment_inputs,
    list_work,
    read_assessment,
    review_assessment,
)
from counterfoil_session.project import (
    initialize,
    primitive_store,
    project_context,
    revise_method,
)
from counterfoil_session.project_creation import (
    InternalProjectRequest,
    apply_internal_project,
    preview_internal_project,
)
from counterfoil_session.project_scope import resolve_project

FIXTURE = Path(__file__).parent / "fixtures/assessment/structural.json"


class AssessmentTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        initialize(self.project)
        self.owner = self.project / "lanes/alpha/case.counterfoil.json"
        self.owner.parent.mkdir(parents=True)
        self.body = json.loads(FIXTURE.read_text())
        self.save()
        self.ref = "file:lanes/alpha/case.counterfoil.json"

    def save(self) -> None:
        self.owner.write_text(json.dumps(self.body))

    def check(self, persist: bool = False) -> dict:
        return assess(self.project, self.ref, sources=[], persist=persist)

    def review(
        self, receipt: dict, verdict: str = "accepted-with-gaps", **kwargs: object
    ) -> dict:
        fields = {
            "reviewer": "Reviewer",
            "rationale": "Proceed only with named coverage and comparison limitations",
            "expected_digest": receipt["digest"],
        }
        fields.update(kwargs)
        return review_assessment(self.project, receipt["id"], verdict, **fields)

    def test_declared_observed_and_contradictions(self) -> None:
        result = self.check()
        capabilities = [
            f for f in result["findings"] if f["rule"] == "capabilities.missing-load"
        ]
        self.assertEqual(len(capabilities), 2)
        self.assertTrue(all(f["severity"] == "question" for f in capabilities))
        errors = {f["rule"] for f in result["findings"] if f["severity"] == "error"}
        self.assertEqual(
            errors, {"comparison.identical-inputs", "comparison.baseline-not-before"}
        )
        self.assertEqual(len(result["workstreams"]), 6)
        self.body["checks"]["capabilities"]["capture"] = "complete"
        self.save()
        self.assertEqual(
            sum(
                f["rule"] == "capabilities.missing-load" and f["severity"] == "error"
                for f in self.check()["findings"]
            ),
            2,
        )

    def test_account_partitions_and_corrected_learning(self) -> None:
        result = self.check()
        august, september = result["accounting_partitions"]
        self.assertEqual(august["billed_units"], 2)
        self.assertEqual(august["free_units"], 3)
        self.assertEqual(august["lanes"], {"alpha": 1, "beta": 1})
        self.assertEqual(september["period"], "2026-09")
        lineage = result["learning_lineage"]
        self.assertEqual(lineage["lessons"][0]["effective_status"], "superseded")
        self.assertFalse(lineage["reuse"][0]["application_evidenced"])
        self.assertNotIn(
            "learning.promotion-review-gap", [f["rule"] for f in result["findings"]]
        )

    def test_missing_checks_and_prose_stay_questions(self) -> None:
        self.body["checks"] = {
            "applicable": ["capabilities", "comparisons", "accounting", "learning"]
        }
        self.body["notes"] = "All capabilities loaded. Control was useful. Everything accepted."
        self.save()
        result = self.check()
        self.assertEqual(sum(f["rule"].endswith(".missing") for f in result["findings"]), 4)
        self.assertEqual(result["distinctions"]["observed"], {})

    def test_chronology_timezone_unknown(self) -> None:
        self.body["checks"]["comparisons"][0]["baseline_at"] = "2026-08-01"
        self.save()
        result = self.check()
        self.assertIn("comparison.chronology-unknown", [f["rule"] for f in result["findings"]])
        self.assertNotIn(
            "comparison.baseline-not-before", [f["rule"] for f in result["findings"]]
        )

    def test_persistence_review_append_only_and_schema_preserved(self) -> None:
        store = primitive_store(self.project)
        before = store.list_records()
        receipt = self.check(True)
        with self.assertRaisesRegex(ValueError, "Unqualified"):
            self.review(receipt, "accepted")
        review = self.review(receipt)
        self.assertTrue(review["unresolved_findings"])
        self.assertIn("coverage", review["limits"][0])
        read = read_assessment(self.project, receipt["id"])
        self.assertEqual(read["review"], review)
        self.assertFalse(read["stale"])
        self.assertEqual(assessment_history(self.project, self.ref)[0]["id"], receipt["id"])
        self.assertEqual(store.list_records(), before)
        with closing(sqlite3.connect(store.path)) as db:
            self.assertEqual(
                db.execute("SELECT value FROM counterfoil_meta WHERE key='schema'").fetchone()[
                    0
                ],
                "1",
            )
        with self.assertRaisesRegex(ValueError, "already reviewed"):
            self.review(receipt, "rejected")

    def test_stale_source_method_and_old_digest(self) -> None:
        receipt = self.check(True)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.review(receipt, expected_digest="0" * 64)
        self.body["outcome"] = "changed"
        self.save()
        self.assertTrue(read_assessment(self.project, receipt["id"])["stale"])
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.review(receipt)
        receipt = self.check(True)
        context = project_context(self.project)
        method = dict(context["method"])
        method["WS00"] += " New current rule."
        revise_method(self.project, context["method_revision"], method, "Test stale method")
        with self.assertRaisesRegex(ValueError, "method"):
            assert_fresh(self.project, receipt)

    def test_concurrent_review_first_explicit_decision_wins(self) -> None:
        receipt = self.check(True)

        def operation(verdict: str) -> str:
            try:
                return self.review(receipt, verdict)["verdict"]
            except ValueError:
                return "refused"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(operation, ["returned", "rejected"]))
        self.assertEqual(outcomes.count("refused"), 1)

    def test_cross_project_and_blank_review_refused(self) -> None:
        receipt = self.check(True)
        for fields in ({"reviewer": " "}, {"rationale": ""}):
            with self.assertRaises(ValueError):
                self.review(receipt, **fields)
        other = self.root / "other"
        other.mkdir()
        initialize(other)
        with self.assertRaises(ValueError):
            read_assessment(other, receipt["id"])
        with self.assertRaises(ValueError):
            assert_fresh(other, receipt)

    def test_read_only_unadopted_does_not_create_paths(self) -> None:
        project = self.root / "readonly"
        project.mkdir()
        (project / "work").mkdir()
        (project / "work/case.counterfoil.json").write_text(json.dumps(self.body))
        before = sorted(str(p.relative_to(project)) for p in project.rglob("*"))
        receipt = assess(project, "file:work/case.counterfoil.json", sources=[], persist=False)
        self.assertTrue(receipt["project_id"].startswith("readonly:"))
        self.assertEqual(assessment_history(project, "file:work/case.counterfoil.json"), [])
        self.assertEqual(list_work(project), [])
        with self.assertRaisesRegex(ValueError, "adoption"):
            assess(project, "file:work/case.counterfoil.json", sources=[])
        self.assertEqual(
            sorted(str(p.relative_to(project)) for p in project.rglob("*")), before
        )

    def test_native_call_ids_scoped_by_source_and_run(self) -> None:
        one, two = self.root / "one.jsonl", self.root / "two.jsonl"
        one.write_text(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "same",
                        "name": "Skill",
                        "arguments": '{"skill":"one"}',
                    },
                }
            )
            + "\n"
        )
        two.write_text(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "same",
                        "output": "done",
                    },
                }
            )
            + "\n{"
        )
        snapshot = inspect_work(
            self.project,
            self.ref,
            sources=[
                {"provider": "codex", "path": str(one)},
                {"provider": "codex", "path": str(two), "coverage": "complete"},
            ],
        )
        self.assertIsNone(snapshot["events"][1]["correlated_call"])
        self.assertEqual(snapshot["coverage"]["native_sources"][1]["status"], "partial")
        self.assertEqual(snapshot["coverage"]["native_sources"][1]["malformed_lines"], 1)
        result = assess(
            self.project,
            self.ref,
            sources=[{"provider": "codex", "path": str(one)}],
            persist=False,
        )
        self.assertEqual(
            result["distinctions"]["observed"]["capabilities"]["loaded"], ["one", "two"]
        )
        self.assertEqual(len(result["source_versions"]), 2)

    def test_paths_secrets_limits_and_source_hash_mismatch(self) -> None:
        for ref in (
            "file:../case.counterfoil.json",
            "file:/tmp/case.counterfoil.json",
            "file:work/secrets.counterfoil.json",
            "file:.env.counterfoil.json",
        ):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                inspect_work(self.project, ref, sources=[])
        link = self.owner.parent / "link.counterfoil.json"
        link.symlink_to(self.owner)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            inspect_work(self.project, "file:lanes/alpha/link.counterfoil.json", sources=[])
        evidence = self.owner.parent / "evidence.md"
        evidence.write_text("public fact\napi_key=never-expose-secret\n")
        self.body["evidence"] = [{"path": "lanes/alpha/evidence.md", "sha256": "0" * 64}]
        self.save()
        result = self.check()
        self.assertIn("evidence.hash-mismatch", [f["rule"] for f in result["findings"]])
        self.assertNotIn("never-expose-secret", json.dumps(result))
        evidence.write_bytes(b"x" * 1_000_001)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.check()

    def test_record_pins_related_membership_and_registry_steps(self) -> None:
        store = primitive_store(self.project)
        record = {
            "id": "w1",
            "kind": "work",
            "expected_revision": 0,
            "write_key": "w1",
            "body": {"outcome": "Do work", "acceptance": ["Reviewed"], "checks": {}},
            "links": [],
        }
        store.put(record)
        receipt = assess(self.project, "record:w1", sources=[])
        pin = receipt["source_versions"][0]
        self.assertEqual((pin["kind"], pin["id"], pin["revision"]), ("record", "w1", 1))
        record = {
            "id": "resource1",
            "kind": "resource",
            "expected_revision": 0,
            "write_key": "res1",
            "body": {
                "connector": "sample",
                "operation": "read",
                "lane": "x",
                "observed_at": "today",
                "outcome": "done",
                "work_id": "w1",
            },
            "links": [{"relation": "supports", "target": "w1"}],
        }
        store.put(record)
        self.assertTrue(read_assessment(self.project, receipt["id"])["stale"])
        registry = self.project / "registry"
        registry.mkdir()
        (registry / "program.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "sid": "STP-001",
                            "title": "Registry step",
                            "lane": "program",
                            "owner": "orchestrator",
                        }
                    ]
                }
            )
        )
        ref = "file:registry/program.json#STP-001"
        self.assertNotIn(ref, [w["work_ref"] for w in list_work(self.project)])
        self.assertEqual(inspect_work(self.project, ref, sources=[])["work"]["lane"], "program")

    def test_legacy_trace_identity_read_only_and_four_states(self) -> None:
        project = self.root / "legacy"
        project.mkdir()
        counterfoil = project / ".counterfoil"
        counterfoil.mkdir()
        rows = [
            {
                "id": "w1",
                "revision": 1,
                "kind": "work",
                "work_id": "w1",
                "payload": {"title": "Legacy work"},
            },
            {
                "id": "run:r1",
                "revision": 1,
                "kind": "observation",
                "work_id": "w1",
                "payload": {"run_id": "r1", "execution_status": "completed"},
            },
            {
                "id": "trace-check:r1",
                "revision": 1,
                "kind": "observation",
                "work_id": "w1",
                "recorded_at": "2026-09-05T00:00:00Z",
                "payload": {"run_id": "r1", "verification": {"verified": True}},
            },
        ]
        path = counterfoil / "work.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(
                "CREATE TABLE events(id TEXT, revision INTEGER, body TEXT); "
                "CREATE TABLE heads(id TEXT, revision INTEGER); CREATE TABLE "
                "external_review(verdict TEXT); INSERT INTO external_review "
                "VALUES ('owner-only');"
            )
            for row in rows:
                db.execute(
                    "INSERT INTO events VALUES (?, ?, ?)", (row["id"], 1, json.dumps(row))
                )
                db.execute("INSERT INTO heads VALUES (?, 1)", (row["id"],))
        run = counterfoil / "runs/r1"
        run.mkdir(parents=True)
        trace = run / "verification.json"
        trace.write_text(json.dumps({"run_id": "r1", "work_id": "w1", "verified": True}))
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        result = assess(project, "legacy:w1", sources=[], persist=False)
        self.assertEqual(result["states"]["execution"]["runs"][0]["status"], "completed")
        self.assertEqual(result["states"]["artifact_acceptance"]["status"], "unknown")
        self.assertFalse(result["states"]["remote_verification"]["fresh_remote_check"])
        self.assertEqual(
            len(
                result["trace_assertions"]
                if "trace_assertions" in result
                else result["snapshot"]["trace_assertions"]
            ),
            1,
        )
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        trace.write_text(json.dumps({"run_id": "other", "verified": True}))
        with self.assertRaisesRegex(ValueError, "identity"):
            assess(project, "legacy:w1", sources=[], persist=False)

    def test_explicit_inapplicability_can_be_reviewed_without_fabricated_pass(self) -> None:
        self.body["checks"] = {
            key: {"not_applicable": True, "reason": "Bounded fixture tests only"}
            for key in ("capabilities", "comparisons", "accounting", "learning")
        }
        self.body["states"]["artifact_acceptance"] = {
            "status": "accepted",
            "review_ref": "owner:review",
        }
        self.save()
        receipt = self.check(True)
        self.assertFalse(
            any(f["severity"] in {"error", "question"} for f in receipt["findings"])
        )
        self.assertEqual(self.review(receipt, "accepted")["verdict"], "accepted")
        self.assertIn("no structural contradiction", receipt["workstreams"][0]["status"])

    def test_native_load_requires_work_association_and_exact_returned_bytes(self) -> None:
        definition = self.project / "work/skill.md"
        definition.parent.mkdir()
        definition.write_text("An explicit sanitized skill definition.\n")
        self.body["checks"]["capabilities"] = {
            "required": ["skill-one"],
            "declared": ["skill-one"],
            "observed": [],
            "capture": "partial",
            "definitions": [{"capability": "skill-one", "path": "work/skill.md"}],
        }
        self.save()
        source = self.root / "native.jsonl"
        rows = [
            {"type": "session_meta", "payload": {"id": "run-one", "cwd": str(self.project)}},
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "call_id": "call",
                    "name": "Skill",
                    "arguments": '{"skill":"skill-one"}',
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call",
                    "output": definition.read_text(),
                },
            },
        ]
        source.write_text("\n".join(json.dumps(row) for row in rows))
        spec = {"provider": "codex", "path": str(source)}
        receipt = assess(self.project, self.ref, sources=[spec], persist=False)
        self.assertEqual(receipt["distinctions"]["observed"]["capabilities"]["loaded"], [])
        self.assertIn(
            "capabilities.source-association", [f["rule"] for f in receipt["findings"]]
        )
        spec["work_ref"] = self.ref
        receipt = assess(self.project, self.ref, sources=[spec], persist=False)
        self.assertEqual(
            receipt["distinctions"]["observed"]["capabilities"]["loaded"], ["skill-one"]
        )
        rows[-1]["payload"]["output"] = "Skill call succeeded"
        source.write_text("\n".join(json.dumps(row) for row in rows))
        receipt = assess(self.project, self.ref, sources=[spec], persist=False)
        self.assertEqual(receipt["distinctions"]["observed"]["capabilities"]["loaded"], [])
        self.assertEqual(
            receipt["distinctions"]["observed"]["capabilities"]["called"], ["skill-one"]
        )

    def test_no_silent_truncation_of_checks_or_mandatory_evidence(self) -> None:
        self.body["checks"]["capabilities"]["required"] = [f"cap-{n}" for n in range(81)]
        self.save()
        with self.assertRaisesRegex(ValueError, "80"):
            self.check()
        self.body["checks"] = {}
        self.body["large_array"] = list(range(100))
        self.save()
        snapshot = inspect_work(self.project, self.ref, sources=[])
        self.assertEqual(snapshot["work"]["body"]["large_array"], list(range(100)))
        self.assertEqual(snapshot["evidence"][0]["projection"], "exact")

    def test_outbound_transitive_record_closure_and_all_workstreams(self) -> None:
        store = primitive_store(self.project)
        # Use valid minimal work bodies to isolate closure traversal from primitive schemas.
        for number in (3, 2, 1):
            store.put(
                {
                    "id": f"w{number}",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": f"w{number}",
                    "body": {"outcome": "Dependency", "acceptance": ["reviewed"]},
                    "links": [{"relation": "depends_on", "target": f"w{number + 1}"}]
                    if number < 3
                    else [],
                }
            )
        snapshot = inspect_work(self.project, "record:w1", sources=[])
        self.assertEqual({p["id"] for p in snapshot["source_versions"]}, {"w1", "w2", "w3"})
        self.assertEqual(len(snapshot["graph"]["edges"]), 2)

    def test_file_dependency_closure_upgrades_optional_evidence_to_mandatory(self) -> None:
        evidence = self.owner.parent / "evidence.md"
        evidence.write_text("Required dependency evidence")
        child = self.owner.parent / "child.counterfoil.json"
        child.write_text(
            json.dumps(
                {"title": "Dependency", "evidence": [{"path": "lanes/alpha/evidence.md"}]}
            )
        )
        self.body["evidence"] = [{"path": "lanes/alpha/evidence.md", "mandatory": False}]
        self.body["dependencies"] = ["file:lanes/alpha/child.counterfoil.json"]
        self.save()
        snapshot = inspect_work(self.project, self.ref, sources=[])
        captured = next(
            e for e in snapshot["evidence"] if e["ref"] == "lanes/alpha/evidence.md"
        )
        self.assertTrue(captured["mandatory"])
        self.assertEqual(len(snapshot["source_versions"]), 3)

    def test_plain_json_dependency_matches_named_work_and_retains_transitive_pins(self) -> None:
        evidence = self.owner.parent / "required.md"
        evidence.write_text("Current mandatory evidence")
        for suffix in (".counterfoil.json", ".json"):
            with self.subTest(suffix=suffix):
                child = self.owner.parent / ("child" + suffix)
                grandchild = self.owner.parent / ("grandchild" + suffix)
                grandchild.write_text(
                    json.dumps(
                        {
                            "title": "Grandchild",
                            "evidence": [
                                {
                                    "path": "lanes/alpha/required.md",
                                    "mandatory": False,
                                    "sha256": "0" * 64,
                                }
                            ],
                        }
                    )
                )
                child.write_text(
                    json.dumps(
                        {
                            "title": "Child",
                            "dependencies": [
                                "file:" + str(grandchild.relative_to(self.project))
                            ],
                        }
                    )
                )
                self.body["dependencies"] = ["file:" + str(child.relative_to(self.project))]
                self.save()
                snapshot = inspect_work(self.project, self.ref, sources=[])
                node_ids = {node["id"] for node in snapshot["graph"]["nodes"]}
                self.assertTrue(
                    all(edge["source"] in node_ids for edge in snapshot["graph"]["edges"])
                )
                self.assertEqual(len(snapshot["declared_hash_mismatches"]), 1)
                item = next(
                    e for e in snapshot["evidence"] if e["ref"] == "lanes/alpha/required.md"
                )
                self.assertTrue(item["mandatory"])
                self.assertEqual(len(snapshot["source_versions"]), 4)
                self.assertIn(
                    {
                        "source": str(child.relative_to(self.project)),
                        "target": str(grandchild.relative_to(self.project)),
                        "relation": "depends_on",
                    },
                    snapshot["graph"]["edges"],
                )
                self.assertIn(
                    {
                        "source": self.ref,
                        "target": str(child.relative_to(self.project)),
                        "relation": "dependencies",
                    },
                    snapshot["graph"]["edges"],
                )
                self.assertTrue(
                    all(
                        edge["target"] in node_ids
                        for edge in snapshot["graph"]["edges"]
                        if edge["target"].removeprefix("file:") in node_ids
                    )
                )
                self.assertTrue(
                    any(
                        e["target"] == "lanes/alpha/required.md"
                        for e in snapshot["graph"]["edges"]
                    )
                )

    def test_plain_json_selected_step_traverses_only_its_dependencies(self) -> None:
        child = self.owner.parent / "steps.json"
        evidence = self.owner.parent / "selected.md"
        evidence.write_text("Selected step evidence")
        child.write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "sid": "selected",
                            "evidence": [{"path": "lanes/alpha/selected.md"}],
                            "dependencies": ["file:lanes/alpha/missing.json"],
                        },
                        {
                            "sid": "other",
                            "evidence": [{"path": "lanes/alpha/other-missing.md"}],
                        },
                    ]
                }
            )
        )
        self.body["dependencies"] = ["file:lanes/alpha/steps.json#selected"]
        self.save()
        with self.assertRaisesRegex(ValueError, "missing.json"):
            inspect_work(self.project, self.ref, sources=[])
        document = json.loads(child.read_text())
        document["steps"][0]["dependencies"] = []
        child.write_text(json.dumps(document))
        snapshot = inspect_work(self.project, self.ref, sources=[])
        self.assertEqual(
            {p["path"] for p in snapshot["source_versions"]},
            {
                "lanes/alpha/case.counterfoil.json",
                "lanes/alpha/steps.json",
                "lanes/alpha/selected.md",
            },
        )
        self.assertIn(
            {
                "source": "lanes/alpha/steps.json#selected",
                "target": "lanes/alpha/selected.md",
                "relation": "evidence",
            },
            snapshot["graph"]["edges"],
        )
        node_ids = {node["id"] for node in snapshot["graph"]["nodes"]}
        self.assertTrue(all(edge["source"] in node_ids for edge in snapshot["graph"]["edges"]))
        self.assertIn(
            {
                "source": self.ref,
                "target": "lanes/alpha/steps.json#selected",
                "relation": "dependencies",
            },
            snapshot["graph"]["edges"],
        )

    def test_bare_root_json_step_reference_is_a_file_dependency(self) -> None:
        (self.project / "steps.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {"sid": "chosen", "evidence": [{"path": "deciding.md"}]},
                    ]
                }
            )
        )
        (self.project / "deciding.md").write_text("Exact deciding bytes")
        self.body["dependencies"] = ["steps.json#chosen"]
        self.save()
        snapshot = inspect_work(self.project, self.ref, sources=[])
        self.assertEqual(
            {pin["path"] for pin in snapshot["source_versions"]},
            {
                "lanes/alpha/case.counterfoil.json",
                "steps.json",
                "deciding.md",
            },
        )

    def test_arbitrary_json_evidence_is_not_a_work_dependency_owner(self) -> None:
        child = self.owner.parent / "data.json"
        child.write_text(json.dumps({"evidence": [{"path": "missing.md"}]}))
        self.body["dependencies"] = ["file:lanes/alpha/data.json"]
        self.save()
        snapshot = inspect_work(self.project, self.ref, sources=[])
        self.assertEqual(len(snapshot["source_versions"]), 2)

    def test_native_descendant_is_owned_but_nested_git_owner_is_refused(self) -> None:
        descendant = self.project / "ordinary/nested"
        descendant.mkdir(parents=True)
        source = self.root / "descendant.jsonl"
        source.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {
                        "id": "run-one",
                        "cwd": str(descendant),
                    },
                }
            )
            + "\n"
        )
        snapshot = inspect_work(
            self.project, self.ref, sources=[{"provider": "codex", "path": str(source)}]
        )
        self.assertTrue(snapshot["coverage"]["native_sources"][0]["project_scope_observed"])
        (self.project / "ordinary/.git").mkdir()
        with self.assertRaisesRegex(ValueError, "another project"):
            inspect_work(
                self.project, self.ref, sources=[{"provider": "codex", "path": str(source)}]
            )

    def test_malformed_plain_json_work_dependency_is_refused(self) -> None:
        child = self.owner.parent / "malformed.json"
        child.write_text(json.dumps({"title": "Child", "evidence": "not a list"}))
        self.body["dependencies"] = ["file:lanes/alpha/malformed.json"]
        self.save()
        with self.assertRaisesRegex(ValueError, "evidence must be a list"):
            inspect_work(self.project, self.ref, sources=[])

    def test_native_child_project_owner_is_refused_and_owner_changes_are_stale(self) -> None:
        child = self.project / "ordinary"
        child.mkdir()
        source = self.root / "ownership.jsonl"
        source.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {
                        "id": "run-one",
                        "cwd": str(child),
                    },
                }
            )
            + "\n"
        )
        receipt = assess(
            self.project,
            self.ref,
            sources=[{"provider": "codex", "path": str(source)}],
            persist=True,
        )
        initialize(child)
        with self.assertRaisesRegex(ValueError, "another project"):
            assert_fresh(self.project, receipt)

    def test_native_mixed_owner_slice_records_exact_exclusions_and_breaks_correlation(
        self,
    ) -> None:
        other = self.project / "child-owner"
        other.mkdir()
        (other / ".git").mkdir()
        source = self.root / "mixed.jsonl"
        rows = [
            {"type": "session_meta", "payload": {"id": "run-one", "cwd": str(self.project)}},
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "call_id": "a",
                    "name": "Read",
                    "arguments": "{}",
                },
            },
            {"type": "turn_context", "payload": {"cwd": str(other)}},
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "call_id": "foreign",
                    "name": "Read",
                    "arguments": "{}",
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "foreign",
                    "output": "foreign bytes",
                },
            },
            {"type": "turn_context", "payload": {"cwd": str(self.project)}},
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "a",
                    "output": "selected bytes",
                },
            },
        ]
        source.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
        spec = {
            "provider": "codex",
            "path": str(source),
            "work_ref": self.ref,
            "run_id": "run-one",
        }
        with self.assertRaisesRegex(ValueError, "another project"):
            inspect_work(self.project, self.ref, sources=[spec])
        spec["excluded_cwds"] = [str(other)]
        snapshot = inspect_work(self.project, self.ref, sources=[spec])
        self.assertEqual(len(snapshot["events"]), 2)
        self.assertIsNone(snapshot["events"][1]["correlated_call"])
        coverage = snapshot["coverage"]["native_sources"][0]
        self.assertEqual(coverage["excluded_cwds"], [str(other)])
        self.assertEqual([row["line"] for row in coverage["excluded_lines"]], [3, 4, 5])
        pin = next(p for p in snapshot["source_versions"] if p["kind"] == "log")
        self.assertEqual(pin["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertEqual({row["selected"] for row in pin["native_scope"]}, {True, False})
        self.reviewable_case()
        receipt = assess(self.project, self.ref, sources=[spec], persist=True)
        omission = next(
            f for f in receipt["findings"] if f["rule"] == "native.source-exclusions"
        )
        self.assertEqual(omission["severity"], "question")
        with self.assertRaisesRegex(ValueError, "Unqualified"):
            self.review(receipt, "accepted")
        self.assertEqual(self.review(receipt)["verdict"], "accepted-with-gaps")
        spec["excluded_cwds"] = [str(self.project)]
        with self.assertRaisesRegex(ValueError, "cannot omit selected-project"):
            inspect_work(self.project, self.ref, sources=[spec])

    def test_native_internal_project_scope_is_exact_and_refreshes_on_declaration_change(
        self,
    ) -> None:
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        content = self.project / "content/alpha"
        content.mkdir(parents=True)
        request = InternalProjectRequest(
            "project-alpha", "alpha", "Alpha", ("content/alpha",), "alpha"
        )
        plan = preview_internal_project(self.project, request)
        apply_internal_project(self.project, request, plan.digest, request.retry_key)
        selected = resolve_project(self.project, "project-alpha")
        work = content / "work.json"
        work.write_text(json.dumps({"title": "Alpha"}))
        source = self.root / "alpha.jsonl"
        source.write_text(
            json.dumps(
                {"type": "session_meta", "payload": {"id": "alpha-run", "cwd": str(content)}}
            )
            + "\n"
        )
        spec = {"provider": "codex", "path": str(source), "project_id": "project-alpha"}
        snapshot = inspect_work(selected, "file:content/alpha/work.json", sources=[spec])
        root_source = self.root / "alpha-root.jsonl"
        root_source.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {
                        "id": "alpha-run",
                        "cwd": str(self.project),
                    },
                }
            )
            + "\n"
            + json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "alpha-read",
                        "name": "Read",
                        "arguments": "{}",
                    },
                }
            )
            + "\n"
        )
        root_spec = {
            **spec,
            "path": str(root_source),
            "project": str(self.project),
            "replica_id": selected.replica_id,
            "work_ref": "file:content/alpha/work.json",
            "launch_id": "alpha-launch",
            "provider_session_id": "alpha-run",
        }
        bound = inspect_work(selected, "file:content/alpha/work.json", sources=[root_spec])
        self.assertEqual(
            bound["events"][0]["source"]["work_ref"], "file:content/alpha/work.json"
        )
        self.assertEqual(
            bound["coverage"]["native_sources"][0]["root_cwd_association"]["native_runs"],
            ["alpha-run"],
        )
        for field in ("project", "replica_id", "work_ref", "provider_session_id"):
            unbound = {k: v for k, v in root_spec.items() if k != field}
            with (
                self.subTest(missing=field),
                self.assertRaisesRegex(ValueError, "another project"),
            ):
                inspect_work(selected, "file:content/alpha/work.json", sources=[unbound])
        mismatched = {**root_spec, "provider_session_id": "other-run"}
        with self.assertRaisesRegex(ValueError, "another project"):
            inspect_work(selected, "file:content/alpha/work.json", sources=[mismatched])
        self.assertTrue(snapshot["coverage"]["native_sources"][0]["project_scope_observed"])
        with self.assertRaisesRegex(ValueError, "another project"):
            inspect_work(self.project, self.ref, sources=[spec])
        from counterfoil_session.assessment_sources import assert_pins

        declaration = selected.declaration_path
        manifest = json.loads(declaration.read_text())
        manifest["display_name"] = "Changed Alpha"
        declaration.write_text(json.dumps(manifest))
        # The selected declaration identity remains valid, but changing ownership
        # declaration bytes must invalidate a previously captured source pin.
        with self.assertRaisesRegex(ValueError, "ownership changed"):
            assert_pins(selected, snapshot["source_versions"])

    def test_review_tampering_is_refused(self) -> None:
        receipt = self.check(True)
        review = self.review(receipt)
        receipt["review"] = {**review, "verdict": "accepted"}
        with self.assertRaisesRegex(ValueError, "persisted"):
            assert_fresh(self.project, receipt)

    def test_private_metadata_and_nested_json_are_redacted_explicitly(self) -> None:
        guide = self.project / ".counterfoil/METHOD.md"
        guide.write_text(guide.read_text() + "\napi_key=private-metadata-value\n")
        self.body["nested"] = '{"analysis":"private-analysis-value","public":"fact"}'
        self.save()
        receipt = self.check()
        self.assertNotIn("private-metadata-value", json.dumps(receipt))
        self.assertNotIn("private-analysis-value", json.dumps(receipt))
        self.assertEqual(receipt["snapshot"]["method_projection"], "redacted")
        self.assertEqual(receipt["snapshot"]["evidence"][0]["projection"], "redacted")
        self.assertIn("method.redacted", [f["rule"] for f in receipt["findings"]])

    def input_descriptor(self) -> tuple[str, dict]:
        baseline = inspect_work(self.project, self.ref, sources=[])
        relative = ".counterfoil/review-inputs/case.json"
        path = self.project / relative
        path.parent.mkdir(exist_ok=True)
        descriptor = {
            "schema": "counterfoil-assessment-input-v1",
            "project_id": baseline["project_id"],
            "work_ref": self.ref,
            "base_source_versions": baseline["source_versions"],
            "method_digest": baseline["method_digest"],
            "checks": {
                "capabilities": {
                    "not_applicable": True,
                    "reason": "No native capability claim in this work",
                }
            },
        }
        path.write_text(json.dumps(descriptor))
        return relative, descriptor

    def test_separate_input_preserves_owner_and_binds_descriptor(self) -> None:
        relative, descriptor = self.input_descriptor()
        before = self.owner.read_bytes()
        receipt = assess(self.project, self.ref, sources=[], input_file=relative)
        self.assertEqual(self.owner.read_bytes(), before)
        self.assertEqual(receipt["snapshot"]["checks"], descriptor["checks"])
        self.assertEqual(receipt["snapshot"]["input_file"], relative)
        self.assertEqual(receipt["snapshot"]["evidence"][-1]["role"], "assessment input")
        self.assertEqual(list_assessment_inputs(self.project, self.ref)[0]["path"], relative)
        self.assertFalse(read_assessment(self.project, receipt["id"])["stale"])
        descriptor["checks"] = {}
        (self.project / relative).write_text(json.dumps(descriptor))
        self.assertTrue(read_assessment(self.project, receipt["id"])["stale"])
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.review(receipt)

    def test_separate_input_rejects_cross_identity_stale_base_and_unsafe_path(self) -> None:
        relative, descriptor = self.input_descriptor()
        for key, value in (
            ("project_id", "wrong"),
            ("work_ref", "record:wrong"),
            ("base_source_versions", []),
            ("method_digest", "old"),
        ):
            changed = {**descriptor, key: value}
            (self.project / relative).write_text(json.dumps(changed))
            with self.subTest(key=key), self.assertRaises(ValueError):
                assess(self.project, self.ref, sources=[], input_file=relative, persist=False)
        (self.project / relative).write_text(json.dumps(descriptor))
        self.body["outcome"] = "New owner version"
        self.save()
        with self.assertRaisesRegex(ValueError, "base source versions"):
            assess(self.project, self.ref, sources=[], input_file=relative, persist=False)
        with self.assertRaises(ValueError):
            assess(
                self.project,
                self.ref,
                sources=[],
                input_file=".counterfoil/config.json",
                persist=False,
            )

    def test_descriptor_listing_read_only(self) -> None:
        directory = self.project / ".counterfoil/review-inputs"
        self.assertFalse(directory.exists())
        self.assertEqual(list_assessment_inputs(self.project, self.ref), [])
        self.assertFalse(directory.exists())

    def reviewable_case(self) -> None:
        self.body["checks"] = {
            family: {"not_applicable": True, "reason": "Outside this bounded case"}
            for family in ("capabilities", "comparisons", "accounting", "learning")
        }
        self.body["states"]["artifact_acceptance"] = {
            "status": "accepted",
            "review_ref": "owner:explicit-review",
        }

    def test_omitted_accounting_calls_cannot_be_accepted_as_explicit_zero(self) -> None:
        self.reviewable_case()
        self.body["checks"]["accounting"] = {"coverage": "complete"}
        self.save()
        receipt = self.check(True)
        rules = {finding["rule"] for finding in receipt["findings"]}
        self.assertIn("accounting.calls-missing", rules)
        self.assertNotIn("accounting.zero-assertion", rules)
        with self.assertRaisesRegex(ValueError, "Unqualified"):
            self.review(receipt, "accepted")
        self.body["checks"]["accounting"]["calls"] = []
        self.save()
        receipt = self.check(True)
        self.assertIn("accounting.zero-assertion", {f["rule"] for f in receipt["findings"]})
        self.assertEqual(self.review(receipt, "accepted")["verdict"], "accepted")

    def test_invalid_accounting_identity_never_forms_an_acceptable_partition(self) -> None:
        self.reviewable_case()
        valid = {
            "connector": "sample",
            "account": "a",
            "period": "2026-09",
            "lane": "alpha",
            "evidence_ref": "fixture:call",
            "basis": "billed",
            "units": 1,
        }
        for field in ("connector", "account", "period", "lane", "evidence_ref"):
            for value in (None, "", " ", 42, "x" * 501):
                with self.subTest(field=field, value=value):
                    self.body["checks"]["accounting"] = {
                        "coverage": "complete",
                        "calls": [{**valid, field: value}],
                    }
                    self.save()
                    receipt = self.check(True)
                    self.assertEqual(receipt["accounting_partitions"], [])
                    self.assertEqual(
                        receipt["distinctions"]["observed"]["accounting_unpartitioned_calls"],
                        [{"call_index": 0, "invalid_fields": [field]}],
                    )
                    with self.assertRaisesRegex(ValueError, "Unqualified"):
                        self.review(receipt, "accepted")

    def test_nested_dependency_hash_mismatch_blocks_acceptance_and_names_owner(self) -> None:
        self.reviewable_case()
        child = self.owner.parent / "child.counterfoil.json"
        grandchild = self.owner.parent / "grandchild.counterfoil.json"
        evidence = self.owner.parent / "evidence.md"
        evidence.write_text("Current bytes")
        relative_evidence = str(evidence.relative_to(self.project))
        child.write_text(
            json.dumps({"dependencies": ["file:" + str(grandchild.relative_to(self.project))]})
        )
        declaration = {"evidence": [{"path": relative_evidence, "sha256": "0" * 64}]}
        grandchild.write_text(json.dumps(declaration))
        self.body["dependencies"] = ["file:" + str(child.relative_to(self.project))]
        self.save()
        preserved = {
            path: path.read_bytes() for path in (self.owner, child, grandchild, evidence)
        }
        receipt = self.check(True)
        mismatch = receipt["snapshot"]["declared_hash_mismatches"][0]
        declaring_owner = "file:" + str(grandchild.relative_to(self.project))
        self.assertEqual(
            mismatch,
            {
                "path": relative_evidence,
                "declared": "0" * 64,
                "actual": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                "declaring_owner": declaring_owner,
            },
        )
        finding = next(f for f in receipt["findings"] if f["rule"] == "evidence.hash-mismatch")
        self.assertEqual(finding["severity"], "error")
        self.assertEqual(finding["owner"], declaring_owner)
        self.assertEqual(finding["evidence_refs"], [declaring_owner, relative_evidence])
        with self.assertRaisesRegex(ValueError, "Unqualified"):
            self.review(receipt, "accepted")
        self.assertEqual({path: path.read_bytes() for path in preserved}, preserved)
        declaration["evidence"][0]["sha256"] = mismatch["actual"]
        grandchild.write_text(json.dumps(declaration))
        receipt = self.check(True)
        self.assertEqual(receipt["snapshot"]["declared_hash_mismatches"], [])
        self.assertEqual(self.review(receipt, "accepted")["verdict"], "accepted")

    def test_readonly_template_binds_sources_applies_and_refuses_stale_base(self) -> None:
        before = {
            str(p.relative_to(self.project)): p.read_bytes()
            for p in self.project.rglob("*")
            if p.is_file()
        }
        source = self.root / "template-native.jsonl"
        source.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {"id": "selected-run", "cwd": str(self.project)},
                }
            )
            + "\n"
        )
        sources = [{"provider": "codex", "path": str(source), "work_ref": self.ref}]
        checks = {"accounting": {"coverage": "complete", "calls": []}}
        descriptor = assessment_input_template(
            self.project, self.ref, sources=sources, checks=checks
        )
        self.assertEqual(descriptor["schema"], "counterfoil-assessment-input-v1")
        baseline = inspect_work(self.project, self.ref, sources=sources)
        self.assertEqual(descriptor["base_source_versions"], baseline["source_versions"])
        self.assertEqual(descriptor["method_digest"], baseline["method_digest"])
        self.assertTrue(any(pin["kind"] == "log" for pin in descriptor["base_source_versions"]))
        self.assertEqual(
            {
                str(p.relative_to(self.project)): p.read_bytes()
                for p in self.project.rglob("*")
                if p.is_file()
            },
            before,
        )
        self.assertFalse((self.project / ".counterfoil/review-inputs").exists())
        checks["accounting"]["calls"].append({"caller": "later mutation"})
        self.assertEqual(descriptor["checks"]["accounting"]["calls"], [])
        relative = ".counterfoil/review-inputs/from-template.json"
        (self.project / relative).parent.mkdir()
        (self.project / relative).write_text(json.dumps(descriptor))
        applied = inspect_work(self.project, self.ref, sources=sources, input_file=relative)
        self.assertEqual(applied["checks"], descriptor["checks"])
        self.body["outcome"] = "Changed after template preparation"
        self.save()
        with self.assertRaisesRegex(ValueError, "base source versions"):
            inspect_work(self.project, self.ref, sources=sources, input_file=relative)

    def test_template_supports_unadopted_owner_without_creating_state(self) -> None:
        project = self.root / "unadopted-template"
        (project / "work").mkdir(parents=True)
        (project / "work/case.counterfoil.json").write_text(json.dumps({"title": "Owned work"}))
        descriptor = assessment_input_template(
            project, "file:work/case.counterfoil.json", sources=[]
        )
        self.assertTrue(descriptor["project_id"].startswith("readonly:"))
        self.assertEqual(descriptor["checks"], {})
        self.assertFalse((project / ".counterfoil").exists())

    def test_malformed_structured_evidence(self) -> None:
        for mutate in (
            lambda b: b["checks"].update(capabilities=[]),
            lambda b: b["checks"]["capabilities"].update(observed=[{"capability": "a"}]),
            lambda b: b["checks"]["accounting"].update(coverage="magic"),
            lambda b: b["checks"].update(
                learning={
                    "lessons": [{"id": "a", "supersedes": "b"}, {"id": "b", "supersedes": "a"}]
                }
            ),
        ):
            original = copy.deepcopy(self.body)
            mutate(self.body)
            self.save()
            with self.assertRaises(ValueError):
                self.check()
            self.body = original


if __name__ == "__main__":
    unittest.main()
