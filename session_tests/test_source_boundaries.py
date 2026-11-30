"""Regressions for bounded redaction and root-level evidence dependencies."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from counterfoil_session import handoff
from counterfoil_session.assessment import (
    assert_fresh,
    assess,
    inspect_work,
    review_assessment,
)
from counterfoil_session.observer import _safe_text
from counterfoil_session.project import initialize


class AssignmentBoundaryTests(unittest.TestCase):
    def test_long_words_and_surrounding_secrets_finish_without_truncation(self) -> None:
        script = """
import sys
from counterfoil_session.assessment_sources import public
from counterfoil_session.observer import _safe_text
word = sys.argv[1] * 30000
assert public(word) == word
raw = ("API_KEY='before-value' sk-proj-abcdefghijklmnopqrstuvwx " + word
       + ' refresh_token="after-value" ghp_1234567890abcdefghijklmnop')
expected = ("API_KEY=[REDACTED] [REDACTED TOKEN] " + word
            + ' refresh_token=[REDACTED] [REDACTED TOKEN]')
assert public(raw) == expected
assert _safe_text(raw, 25) == expected[:25] + " … [excerpt truncated]"
key = sys.argv[1] * 15000 + 'api_key' + sys.argv[1] * 15000
assert public(key + '=long-key-value') == key + '=[REDACTED]'
repeated = 'secret' * 5000
assert public(repeated) == repeated
assert public(repeated + '=repeated-key-value') == repeated + '=[REDACTED]'
"""
        for character in ("ת", "x"):
            with self.subTest(character=character):
                completed = subprocess.run(
                    [sys.executable, "-c", script, character],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_nonsecret_assignments_do_not_hide_nested_sensitive_assignments(self) -> None:
        cases = [
            ('message="api_key=hidden"', 'message="api_key=[REDACTED]'),
            (
                '{"note":"public", "prefixed-secret-suffix":"hidden"}',
                '{"note":"public", "prefixed-secret-suffix":[REDACTED]}',
            ),
            (
                "notes=plain access-token : 'hidden value'",
                "notes=plain access-token : [REDACTED]",
            ),
            ("תapi_keyת=hidden; ordinary=value", "תapi_keyת=[REDACTED]; ordinary=value"),
            ("private_key=hidden", "private_key=[REDACTED]"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(_safe_text(raw), expected)


class RootDependencyBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        initialize(self.project)
        self.owner = self.project / "work.counterfoil.json"
        self.child = self.project / "child.counterfoil.json"
        self.proof = self.project / "proof.txt"
        self.proof.write_text("Required public evidence " + "ת" * 30000)
        self.child_body = {"evidence": [{"path": "proof.txt", "mandatory": False}]}
        self.child.write_text(json.dumps(self.child_body))
        self.body = {
            "title": "Root dependency fixture",
            "dependencies": ["file:child.counterfoil.json"],
            "evidence": [{"path": "proof.txt", "mandatory": False}],
        }
        self.owner.write_text(json.dumps(self.body))
        self.ref = "file:work.counterfoil.json"

    def reviewed(self) -> dict:
        receipt = assess(self.project, self.ref, sources=[])
        review_assessment(
            self.project,
            receipt["id"],
            "accepted-with-gaps",
            "Fixture reviewer",
            "Proceed within the explicitly unresolved fixture findings",
            expected_digest=receipt["digest"],
        )
        return receipt

    def test_root_file_references_capture_and_hash_full_mandatory_closure(self) -> None:
        for dependency in (
            "file:child.counterfoil.json",
            "child.counterfoil.json",
            {"path": "file:child.counterfoil.json"},
            {"path": "child.counterfoil.json"},
        ):
            with self.subTest(dependency=dependency):
                self.body["dependencies"] = [dependency]
                self.owner.write_text(json.dumps(self.body))
                snapshot = inspect_work(self.project, self.ref, sources=[])
                evidence = {item["ref"]: item for item in snapshot["evidence"]}
                self.assertEqual(
                    set(evidence),
                    {"work.counterfoil.json", "child.counterfoil.json", "proof.txt"},
                )
                for relative, item in evidence.items():
                    self.assertTrue(item["mandatory"])
                    self.assertEqual(item["projection"], "exact")
                    self.assertEqual(item["content"], (self.project / relative).read_text())
                    self.assertEqual(
                        item["source_version"]["sha256"],
                        hashlib.sha256((self.project / relative).read_bytes()).hexdigest(),
                    )

    def test_root_child_hash_mismatch_names_declaring_owner(self) -> None:
        self.child_body["evidence"][0]["sha256"] = "0" * 64
        self.child.write_text(json.dumps(self.child_body))
        receipt = assess(self.project, self.ref, sources=[])
        mismatch = receipt["snapshot"]["declared_hash_mismatches"]
        self.assertEqual(
            mismatch,
            [
                {
                    "path": "proof.txt",
                    "declared": "0" * 64,
                    "actual": hashlib.sha256(self.proof.read_bytes()).hexdigest(),
                    "declaring_owner": "file:child.counterfoil.json",
                }
            ],
        )
        finding = next(f for f in receipt["findings"] if f["rule"] == "evidence.hash-mismatch")
        self.assertEqual(finding["owner"], "file:child.counterfoil.json")
        self.assertEqual(finding["severity"], "error")

    def test_changed_child_invalidates_review_and_handoff(self) -> None:
        receipt = self.reviewed()
        self.assertTrue(handoff.preview_handoff(self.project, self.ref)["ready"])
        self.child_body["title"] = "Changed owner assertion"
        self.child.write_text(json.dumps(self.child_body))
        with self.assertRaises(ValueError):
            assert_fresh(self.project, receipt)
        self.assertFalse(handoff.preview_handoff(self.project, self.ref)["ready"])

    def test_qualified_handoff_retains_exact_root_child_and_deciding_evidence(self) -> None:
        self.reviewed()
        result = handoff.preview_handoff(self.project, self.ref)
        self.assertTrue(result["ready"], result)
        packet = result["packet"]
        self.assertEqual(packet["review"]["verdict"], "accepted-with-gaps")
        self.assertTrue(packet["review"]["unresolved_findings"])
        evidence = {item["ref"]: item for item in packet["evidence"]}
        for path in (self.child, self.proof):
            self.assertTrue(evidence[path.name]["mandatory"])
            self.assertEqual(evidence[path.name]["content"], path.read_text())
        handoff.pack_handoff(self.project, self.ref, "packet.json")
        self.assertTrue(handoff.verify_handoff(self.project, "packet.json")["valid"])

    def test_owner_reference_kinds_and_bare_ids_remain_graph_references(self) -> None:
        refs = ["child-id", "record:child.counterfoil.json", "legacy:child.counterfoil.json"]
        self.body["dependencies"] = refs
        self.owner.write_text(json.dumps(self.body))
        snapshot = inspect_work(self.project, self.ref, sources=[])
        self.assertNotIn("child.counterfoil.json", {e["ref"] for e in snapshot["evidence"]})
        self.assertTrue(set(refs).issubset({e["target"] for e in snapshot["graph"]["edges"]}))

    def test_explicit_root_files_use_existing_path_admission_checks(self) -> None:
        linked = self.project / "linked.counterfoil.json"
        linked.symlink_to(self.child)
        for reference in (
            "file:../outside.counterfoil.json",
            "file:/outside.counterfoil.json",
            "file:secret.counterfoil.json",
            "file:linked.counterfoil.json",
            "file:missing.counterfoil.json",
            "file:unsupported.bin",
        ):
            with self.subTest(reference=reference):
                self.body["dependencies"] = [reference]
                self.owner.write_text(json.dumps(self.body))
                with self.assertRaises(ValueError):
                    inspect_work(self.project, self.ref, sources=[])


if __name__ == "__main__":
    unittest.main()
