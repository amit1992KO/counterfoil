"""Behavioral tests for evidence integrity and acceptance bypasses; local fixtures only."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from counterfoil_harness.grounding import Grounding, digest
from counterfoil_harness.kernel import Harness, Record, Store


class GroundingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.sources = root / "sources"
        self.out = root / "outputs"
        self.sources.mkdir()
        self.out.mkdir()
        self.db = self.out / "work.db"
        self.store = Store(self.db)
        self.g = Grounding(self.store, read_roots=(self.sources,), output_root=self.out)
        self.work = self.g.put(
            "work",
            "work",
            "work",
            {
                "title": "Fixture assessment",
                "outcome": "Bounded repository report",
                "operative_interpretation": "Read fixture records",
                "grounding": "claims-v1",
                "domain_id": "domain",
                "deliverables": {"main": {"claims": ["chosen"], "criteria": ["criterion"]}},
            },
        )
        self.domain_path = self.sources / "domain.json"
        self.domain_path.write_text(
            json.dumps(
                {
                    "profile": "claims-v1",
                    "owners": {"decision|status": "source"},
                    "standards": {
                        "repo": {
                            "uses": ["report"],
                            "bases": ["reported", "computed"],
                            "modalities": ["repository_text"],
                            "max_source_age_seconds": 3600,
                        }
                    },
                }
            )
        )
        self.domain_source = self.g.capture("work", "domain-source", self.domain_path)
        self.domain = self.g.load_domain("work", self.domain_source)
        self.path = self.sources / "evidence.json"
        self.path.write_text(
            json.dumps(
                {"decision": "approved", "expected": 11, "actual": 16, "alternative": 11}
            )
        )
        self.source = self.g.capture("work", "source", self.path)
        self.chosen = self.claim("chosen", "decision", "status", "approved", self.source)
        self.assessed = self.assess("assessment", self.chosen)
        self.criterion = self.g.put(
            "work",
            "criterion",
            "criterion",
            {
                "name": "Recorded filtered total",
                "scope": "Repository report of a prior query",
                "operator": "equals",
                "expected": 11,
                "expectation_source": self.source.ref.as_dict(),
                "selector": {"type": "json_pointer", "pointer": "/expected"},
                "measurement": {
                    "source_id": "source",
                    "selector": {"type": "json_pointer", "pointer": "/actual"},
                },
                "evidence": [{"source": self.source.ref.as_dict(), "quote": '"expected": 11'}],
            },
            (self.source,),
        )
        self.check = self.g.check(
            "work",
            "check",
            self.criterion,
            self.source,
            {"type": "json_pointer", "pointer": "/actual"},
        )
        self.alternative = self.claim(
            "alternative", "query", "reconciled_count", 11, self.source
        )
        self.alternative_assessment = self.assess("alternative-assessment", self.alternative)
        self.adjudication = self.g.put(
            "work",
            "adjudication",
            "adjudication",
            {
                "check": self.check.ref.as_dict(),
                "alternative_assessment": self.alternative_assessment.ref.as_dict(),
                "reviewer": "test-fixture",
                "outcome": "accept_bounded",
                "rationale": (
                    "The source separately reports an alternative count; retain the mismatch."
                ),
                "limits": ["Reported count only; original search check remains failed."],
                "uses": ["report"],
            },
            (self.check, self.alternative_assessment),
        )

    def tearDown(self) -> None:
        self.store.close()
        self.temp.cleanup()

    def claim(
        self,
        identity: str,
        subject: str,
        predicate: str,
        value: Any,
        source: Record,
        *,
        expected: int = 0,
    ) -> Record:
        return self.g.put(
            "work",
            identity,
            "claim",
            {
                "subject": subject,
                "predicate": predicate,
                "value": value,
                "statement": f"The source reports {subject} {predicate} = {value}.",
                "basis": "reported",
                "lifecycle": "active",
                "valid_time": None,
                "evidence": [{"source": source.ref.as_dict(), "quote": source.payload["text"]}],
            },
            (source,),
            expected=expected,
        )

    def assess(
        self,
        identity: str,
        claim: Record,
        *,
        conflicts: tuple[Record, ...] = (),
        expected: int = 0,
        **changes: Any,
    ) -> Record:
        p = {
            "claim": claim.ref.as_dict(),
            "domain": self.domain.ref.as_dict(),
            "standard": "repo",
            "reviewer": "test-fixture",
            "conclusion": "bounded",
            "rationale": "Report the quoted source.",
            "limits": ["No live observation."],
            "uses": ["report"],
            "conditions": {},
            "resolutions": [
                {"claim": r.ref.as_dict(), "reason": "Owning source governs this state."}
                for r in conflicts
            ],
        }
        p.update(changes)
        return self.g.put(
            "work",
            identity,
            "assessment",
            p,
            (claim, self.domain) + conflicts,
            expected=expected,
        )

    def delivery(
        self,
        name: str = "report",
        *,
        assessments: tuple[Record, ...] | None = None,
        checks: tuple[Record, ...] | None = None,
        adjudications: tuple[Record, ...] | None = None,
    ) -> Record:
        artifact = self.g.artifact(
            "work",
            name,
            self.out / f"{name}.md",
            "main",
            assessments if assessments is not None else (self.assessed,),
            checks if checks is not None else (self.check,),
            adjudications if adjudications is not None else (self.adjudication,),
        )
        return self.g.put(
            "work",
            name + "-delivery",
            "delivery",
            {
                "artifact": artifact.ref.as_dict(),
                "reviewed_sha256": artifact.payload["sha256"],
                "reviewer": "test-fixture",
                "rationale": "Review exact claim report and disclosed mismatch.",
                "uses": ["report"],
            },
            (artifact,),
        )

    def gate(self, record: Record, use: str = "report", **kwargs: Any) -> bool:
        return Harness(self.store).gate(record.ref, use, **kwargs).allowed

    def test_mismatch_preserved_while_bounded_report_is_accepted(self) -> None:
        result = self.delivery()
        self.assertTrue(self.gate(result))
        self.assertEqual(self.store.get("check").payload["result"], "mismatch")
        self.assertIn("Original result: mismatch", (self.out / "report.md").read_text())
        self.assertFalse(self.gate(result, "execute"))

    def test_missing_failed_check_or_adjudication_blocks_completion(self) -> None:
        self.assertFalse(self.gate(self.delivery("missing-check", checks=(), adjudications=())))
        self.assertFalse(self.gate(self.delivery("missing-adjudication", adjudications=())))

    def test_required_claim_cannot_be_replaced_by_an_easy_claim(self) -> None:
        self.assertFalse(
            self.gate(
                self.delivery("missing-claim", assessments=(self.alternative_assessment,))
            )
        )

    def test_content_change_after_review_blocks_use(self) -> None:
        delivery = self.delivery()
        self.assertTrue(self.gate(delivery))
        (self.out / "report.md").write_text("All original checks passed. Ready to launch.")
        self.assertFalse(self.gate(delivery))

    def test_artifact_hash_cannot_legitimize_unmapped_prose(self) -> None:
        delivery = self.delivery()
        artifact = self.store.get("report")
        body = artifact.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["payload"]["sha256"] = digest(b"Invented result")
        with self.assertRaisesRegex(ValueError, "declared report"):
            self.store.commit(body, expected=1, key="forged-report")
        self.assertTrue(self.gate(delivery))

    def test_unregistered_domain_and_unknown_standard_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown domain standard"):
            self.assess("bad-standard", self.chosen, standard="invented")
        body = self.domain.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        with self.assertRaisesRegex(ValueError, "trusted host"):
            self.store.commit(body, expected=1, key="model-domain")

    def test_domain_adequacy_flag_and_legacy_warrant_do_not_bypass_contract(self) -> None:
        legacy = self.g.put(
            "work",
            "legacy",
            "warrant",
            {
                "purpose": "Report",
                "rationale": "Trust the flag",
                "permitted_uses": ["report"],
                "conditions": {"domain_adequacy": "assessed"},
            },
            (self.source,),
        )
        self.assertFalse(self.gate(legacy, context={"domain_adequacy": "assessed"}))
        self.assertFalse(self.gate(self.chosen))

    def test_new_conflict_requires_explicit_resolution(self) -> None:
        self.assertTrue(self.gate(self.assessed))
        other = self.sources / "card.md"
        other.write_text("open")
        source = self.g.capture("work", "card", other)
        claim = self.claim("card-claim", "decision", "status", "open", source)
        self.assertFalse(self.gate(self.assessed))
        revised = self.assess("assessment", self.chosen, conflicts=(claim,), expected=1)
        self.assertTrue(self.gate(revised))
        agenda = Harness(self.store).capsule("work")["agenda"]
        self.assertFalse(any(a["operation"] == "resolve_claim_conflict" for a in agenda))

    def test_non_owner_claim_cannot_pass_by_resolving_the_owner_away(self) -> None:
        other = self.sources / "card.md"
        other.write_text("open")
        source = self.g.capture("work", "card", other)
        claim = self.claim("card-claim", "decision", "status", "open", source)
        assessment = self.assess("card-assessment", claim, conflicts=(self.chosen,))
        self.assertFalse(self.gate(assessment))

    def test_equivalent_times_and_reordered_scopes_still_conflict(self) -> None:
        records = []
        for i, (time, value, scope) in enumerate(
            (
                ("2026-09-05T12:00:00Z", "approved", ["work", "same-scope"]),
                ("2026-09-05T15:00:00+03:00", "open", ["same-scope", "work"]),
            )
        ):
            body = self.chosen.as_dict()
            for field in ("recorded_at", "revision"):
                body.pop(field)
            body["id"] = f"timed-{i}"
            body["scope"] = scope
            body["payload"].update(valid_time=time, value=value)
            records.append(self.store.commit(body, expected=0, key=f"timed-{i}"))
        assessment = self.assess("timed-assessment", records[0])
        self.assertFalse(self.gate(assessment))

    def test_unchanged_refresh_keeps_material_revision_and_existing_assessment(self) -> None:
        count = len(self.store.history())
        same = self.g.capture("work", "source", self.path)
        self.assertEqual(same.ref, self.source.ref)
        self.assertEqual(len(self.store.history()), count + 1)
        self.assertTrue(self.gate(self.assessed))
        reloaded = self.g.load_domain("work", self.domain_source)
        self.assertEqual(reloaded.ref, self.domain.ref)
        self.assertTrue(self.gate(self.assessed))

    def test_changed_source_blocks_before_refresh_and_reopens_only_dependents(self) -> None:
        other = self.sources / "independent.md"
        other.write_text("separate")
        independent_source = self.g.capture("work", "independent", other)
        claim = self.claim("other-claim", "other", "status", "separate", independent_source)
        assessment = self.assess("other-assessment", claim)
        self.path.write_text("changed")
        self.assertFalse(self.gate(self.assessed))
        updated = self.g.capture("work", "source", self.path)
        self.assertEqual(updated.revision, 2)
        self.assertIn("assessment", self.store.impact("source"))
        self.assertNotIn("other-assessment", self.store.impact("source"))
        self.assertTrue(self.gate(assessment))
        self.assertEqual(
            self.store.get("source", 1).payload["sha256"], self.source.payload["sha256"]
        )

    def test_failed_read_preserves_prior_source_and_blocks_current_use(self) -> None:
        self.path.unlink()
        missing = self.g.capture("work", "source", self.path)
        self.assertEqual(missing.payload["availability"], "unavailable")
        self.assertIsNone(missing.payload["text"])
        self.assertFalse(self.gate(self.assessed))
        self.assertIsNotNone(self.store.get("source", 1).payload["text"])

    def test_unchanged_read_refreshes_observation_age_without_revising_material(self) -> None:
        old_time = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        past_path = self.sources / "past.md"
        past_path.write_text("unchanged")
        past = self.g.capture("work", "past", past_path, now=old_time)
        claim = self.claim("past-claim", "past", "status", "unchanged", past)
        assessment = self.assess("past-assessment", claim)
        self.assertFalse(self.gate(assessment))
        fresh = self.g.capture("work", "past", past_path)
        self.assertEqual(fresh.ref, past.ref)
        self.assertTrue(self.gate(assessment))

    def test_domain_use_and_conditions_are_applied(self) -> None:
        with self.assertRaisesRegex(ValueError, "domain standard"):
            self.assess("overreach", self.chosen, uses=["execute"])
        conditional = self.assess(
            "conditional", self.chosen, conditions={"scope": "repository"}
        )
        self.assertFalse(self.gate(conditional))
        self.assertTrue(self.gate(conditional, context={"scope": "repository"}))
        inconclusive = self.assess("unresolved", self.chosen, conclusion="inconclusive")
        self.assertFalse(self.gate(inconclusive))

    def test_model_cannot_forge_source_or_check_or_expectation(self) -> None:
        for record in (self.source, self.check):
            body = record.as_dict()
            for field in ("recorded_at", "revision"):
                body.pop(field)
            with self.assertRaisesRegex(ValueError, "trusted host"):
                self.store.commit(body, expected=1, key=record.id + "-forgery")
        body = self.criterion.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["payload"]["expected"] = 16
        with self.assertRaisesRegex(ValueError, "expectation does not match"):
            self.store.commit(body, expected=1, key="redefine-success")

    def test_expected_value_and_measurement_cannot_be_changed_to_launder_failure(self) -> None:
        body = self.criterion.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["payload"]["expected"] = 16
        body["payload"]["selector"]["pointer"] = "/actual"
        with self.assertRaisesRegex(ValueError, "semantics cannot change"):
            self.store.commit(body, expected=1, key="change-bar")
        with self.assertRaisesRegex(ValueError, "bound measurement"):
            self.g.check(
                "work",
                "wrong-measurement",
                self.criterion,
                self.source,
                {"type": "json_pointer", "pointer": "/alternative"},
            )

    def test_model_cannot_forge_a_source_refresh_timestamp(self) -> None:
        trace = next(r for r in self.store.current() if r.kind == "observation")
        body = trace.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["id"] = "forged-refresh"
        body["payload"]["observed_at"] = datetime.now(UTC).isoformat()
        with self.assertRaisesRegex(ValueError, "trusted host"):
            self.store.commit(body, expected=0, key="fresh-without-reading")

    def test_quote_and_dependency_omissions_are_rejected(self) -> None:
        body = self.chosen.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["payload"]["evidence"][0]["quote"] = "not present in the source"
        with self.assertRaisesRegex(ValueError, "quotation not found"):
            self.store.commit(body, expected=1, key="fake-quote")
        body["payload"]["evidence"][0]["quote"] = self.source.payload["text"]
        body["dependencies"] = []
        with self.assertRaisesRegex(ValueError, "omitted"):
            self.store.commit(body, expected=1, key="missing-edge")

    def test_work_cannot_drop_the_acceptance_contract(self) -> None:
        body = self.work.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["payload"]["deliverables"]["main"]["criteria"] = []
        with self.assertRaisesRegex(ValueError, "downgraded"):
            self.store.commit(body, expected=1, key="drop-check")

    def test_legacy_wrapper_cannot_bypass_strict_grounding(self) -> None:
        self.g.put(
            "legacy",
            "legacy",
            "work",
            {
                "title": "Legacy work",
                "outcome": "Legacy report",
                "operative_interpretation": "Legacy report",
            },
        )
        with self.assertRaisesRegex(ValueError, "cross grounding contracts"):
            self.g.put(
                "legacy",
                "wrapper",
                "warrant",
                {
                    "purpose": "Report",
                    "rationale": "Imported strict assessment",
                    "permitted_uses": ["report", "execute"],
                    "conditions": {"scope": "any"},
                },
                (self.assessed,),
            )

    def test_strict_artifact_cannot_omit_content_contract(self) -> None:
        with self.assertRaisesRegex(ValueError, "bound content contract"):
            self.g.put("work", "unbound-artifact", "artifact", {"text": "Trust me"})

    def test_legacy_work_cannot_upgrade_and_strand_existing_dependencies(self) -> None:
        legacy = self.g.put(
            "legacy",
            "legacy",
            "work",
            {
                "title": "Legacy",
                "outcome": "Legacy",
                "operative_interpretation": "Legacy",
            },
        )
        body = legacy.as_dict()
        for field in ("recorded_at", "revision"):
            body.pop(field)
        body["payload"].update(
            grounding="claims-v1",
            domain_id="domain",
            deliverables=self.work.payload["deliverables"],
        )
        with self.assertRaisesRegex(ValueError, "mode is immutable"):
            self.store.commit(body, expected=1, key="in-place-upgrade")

    def test_read_root_and_output_boundaries(self) -> None:
        with self.assertRaisesRegex(ValueError, "read roots"):
            self.g.capture("work", "outside", self.out / "outside.txt")
        with self.assertRaisesRegex(ValueError, "Output"):
            self.g.artifact(
                "work", "bad-output", self.sources / "bad.md", "main", (self.assessed,)
            )

    def test_cli_refresh_persists_changed_source_and_returns_reassessment(self) -> None:
        self.path.write_text("changed fixture")
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "counterfoil_harness",
                "refresh",
                "--db",
                str(self.db),
                "--work",
                "work",
                "--read-root",
                str(self.sources),
                "--out",
                str(self.out),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(result.stdout)
        self.assertIn({"id": "source", "revision": 2}, payload["sources"])
        self.assertTrue(
            any(
                item["target"] == "assessment" and item["operation"] == "reassess_dependencies"
                for item in payload["capsule"]["agenda"]
            )
        )

    def test_restart_retains_assessment_check_adjudication_and_content_binding(self) -> None:
        delivery = self.delivery()
        self.store.close()
        self.store = Store(self.db)
        self.assertTrue(self.gate(delivery))
        capsule = Harness(self.store).capsule("work")
        self.assertEqual(capsule["work"]["id"], "work")
        kinds = {r["kind"] for r in capsule["records"]}
        self.assertTrue({"claim", "assessment", "check", "adjudication", "delivery"} <= kinds)


if __name__ == "__main__":
    unittest.main()
