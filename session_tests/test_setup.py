"""Strict, no-write project-local Astra setup previews."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from astra_session.context_budget import measure_launch_context
from astra_session.project import initialize, load_project, project_context
from astra_session.setup import (
    SETUP_END,
    SETUP_START,
    deterministic_setup_proposal,
    preview_setup,
    validate_setup_proposal,
)


class SetupTestCase(unittest.TestCase):
    """Real adopted projects keep validation and preview boundaries observable."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.project = Path(self.temporary.name) / "project"
        self.project.mkdir()
        (self.project / "evidence.md").write_text("Bounded local evidence.\n")
        self.manifest = initialize(self.project)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def proposal(self) -> dict:
        return {
            "schema": "astra-setup-proposal-v1",
            "project_id": self.manifest["project_id"],
            "cards": {
                "AGENTS.md": "Local agent orientation.",
                "CLAUDE.md": "Local Claude orientation.",
                "GEMINI.md": "Local Gemini orientation.",
            },
            "setup_guide": "Review this local setup before an external action.",
            "sources": ["evidence.md"],
            "owner_recommendations": [
                {"owner": "project operator", "recommendation": "Review this preview."}
            ],
            "limits": ["This proposal does not authorize any external action."],
        }


class SetupProposalTests(SetupTestCase):
    """The production break caught here is accepting model text outside its schema."""

    def test_rejects_missing_and_extra_schema_fields(self) -> None:
        missing = self.proposal()
        del missing["cards"]
        extra = self.proposal() | {"command": "git reset --hard"}

        with self.assertRaisesRegex(ValueError, "fields"):
            validate_setup_proposal(self.project, missing)
        with self.assertRaisesRegex(ValueError, "fields|command"):
            validate_setup_proposal(self.project, extra)

    def test_rejects_a_proposal_for_another_project(self) -> None:
        value = self.proposal()
        value["project_id"] = "00000000-0000-0000-0000-000000000000"

        with self.assertRaisesRegex(ValueError, "project identity"):
            validate_setup_proposal(self.project, value)

    def test_rejects_over_limit_sources_and_owner_recommendations(self) -> None:
        sources = self.proposal()
        sources["sources"] = ["evidence.md"] * 33
        owners = self.proposal()
        owners["owner_recommendations"] = [{"owner": "owner", "recommendation": "review"}] * 17

        with self.assertRaisesRegex(ValueError, "32"):
            validate_setup_proposal(self.project, sources)
        with self.assertRaisesRegex(ValueError, "16"):
            validate_setup_proposal(self.project, owners)

    def test_rejects_absolute_parent_secret_and_symlink_sources(self) -> None:
        outside = Path(self.temporary.name) / "outside.md"
        outside.write_text("outside\n")
        linked = self.project / "linked.md"
        linked.symlink_to(outside)

        for source in ("/tmp/outside.md", "../outside.md", ".env", "linked.md"):
            value = self.proposal()
            value["sources"] = [source]
            with (
                self.subTest(source=source),
                self.assertRaisesRegex(ValueError, "path|Path|Secret|Symlink"),
            ):
                validate_setup_proposal(self.project, value)

    def test_rejects_oversized_text_and_commands_embedded_in_nested_fields(self) -> None:
        oversized = self.proposal()
        oversized["cards"]["AGENTS.md"] = "x" * 16_001
        command = self.proposal()
        command["owner_recommendations"][0]["command"] = "rm -rf /"

        with self.assertRaisesRegex(ValueError, "exceeds"):
            validate_setup_proposal(self.project, oversized)
        with self.assertRaisesRegex(ValueError, "fields|command"):
            validate_setup_proposal(self.project, command)

    def test_rejects_markers_embedded_in_a_managed_body(self) -> None:
        value = self.proposal()
        value["cards"]["AGENTS.md"] = f"orientation\n{SETUP_START}"

        with self.assertRaisesRegex(ValueError, "marker"):
            validate_setup_proposal(self.project, value)

    def test_accepts_a_valid_deterministic_provider_off_proposal(self) -> None:
        context = project_context(self.project)
        budget = measure_launch_context(
            {
                "id": "session-1",
                "project": str(self.project),
                "project_id": self.manifest["project_id"],
                "method_revision": context["method_revision"],
                "method_digest": context["method_digest"],
            },
            "Astra prompt",
            {
                "project": str(self.project),
                "project_id": self.manifest["project_id"],
                "method_revision": context["method_revision"],
                "method_digest": context["method_digest"],
                "manifest": self.manifest,
                "sources": [],
            },
        )

        proposal = deterministic_setup_proposal(self.project, budget)

        self.assertEqual(validate_setup_proposal(self.project, proposal), proposal)
        self.assertIn("capability availability is unknown", proposal["limits"])
        self.assertIn("whole-repository coverage is unknown", proposal["limits"])


class SetupPreviewTests(SetupTestCase):
    """The production breaks caught here mutate or mis-pin a no-write preview."""

    def test_preview_creates_one_managed_block_without_writing(self) -> None:
        proposal = self.proposal()
        before = {path: path.read_bytes() for path in self.project.rglob("*") if path.is_file()}

        plan = preview_setup(self.project, proposal)

        self.assertTrue(plan["ready"])
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        changes = {change["path"]: change for change in plan["targets"]}
        agents = changes["AGENTS.md"]
        self.assertEqual(agents["action"], "replace")
        self.assertIn(SETUP_START, agents["after"])
        self.assertIn(SETUP_END, agents["after"])
        self.assertEqual(agents["before_sha256"], _sha256(before[self.project / "AGENTS.md"]))
        self.assertEqual(agents["after_sha256"], _sha256(agents["after"].encode()))
        self.assertEqual(changes[".astra/SETUP.md"]["action"], "create")

    def test_preview_replaces_exactly_one_block_and_preserves_lf_and_crlf_outside_bytes(
        self,
    ) -> None:
        agents = self.project / "AGENTS.md"
        agents.write_bytes(
            b"before\r\n"
            + SETUP_START.encode()
            + b"\r\nold\r\n"
            + SETUP_END.encode()
            + b"\r\nafter\r\n"
        )
        claude = self.project / "CLAUDE.md"
        claude.write_bytes(
            b"before\n" + SETUP_START.encode() + b"\nold\n" + SETUP_END.encode() + b"\nafter\n"
        )

        plan = preview_setup(self.project, self.proposal())
        targets = {item["path"]: item for item in plan["targets"]}

        self.assertTrue(targets["AGENTS.md"]["after"].encode().startswith(b"before\r\n"))
        self.assertTrue(targets["AGENTS.md"]["after"].encode().endswith(b"\r\nafter\r\n"))
        self.assertNotIn(b"\n", targets["AGENTS.md"]["after"].encode().replace(b"\r\n", b""))
        self.assertTrue(targets["CLAUDE.md"]["after"].encode().startswith(b"before\n"))
        self.assertTrue(targets["CLAUDE.md"]["after"].encode().endswith(b"\nafter\n"))

    def test_preview_normalizes_multiline_managed_bodies_to_a_crlf_target(self) -> None:
        agents = self.project / "AGENTS.md"
        agents.write_bytes(
            b"before\r\n"
            + SETUP_START.encode()
            + b"\r\nold\r\n"
            + SETUP_END.encode()
            + b"\r\nafter\r\n"
        )
        proposal = self.proposal()
        proposal["cards"]["AGENTS.md"] = "first line\nsecond line\nthird line"

        plan = preview_setup(self.project, proposal)

        after = next(
            item["after"].encode() for item in plan["targets"] if item["path"] == "AGENTS.md"
        )
        self.assertTrue(after.startswith(b"before\r\n"))
        self.assertTrue(after.endswith(b"\r\nafter\r\n"))
        self.assertNotIn(b"\n", after.replace(b"\r\n", b""))

    def test_preview_reports_noop_hashes_source_pins_and_canonical_digest(self) -> None:
        first = preview_setup(self.project, self.proposal())
        proposal = self.proposal()
        for target in first["targets"]:
            (self.project / target["path"]).parent.mkdir(parents=True, exist_ok=True)
            (self.project / target["path"]).write_text(target["after"])

        plan = preview_setup(self.project, proposal)

        self.assertTrue(plan["ready"])
        self.assertTrue(all(item["action"] == "no-op" for item in plan["targets"]))
        self.assertEqual(
            plan["sources"],
            [
                {
                    "path": "evidence.md",
                    "sha256": _sha256(b"Bounded local evidence.\n"),
                    "bytes": 24,
                }
            ],
        )
        self.assertEqual(plan["project_id"], load_project(self.project)["project_id"])
        self.assertEqual(
            plan["manifest_sha256"],
            _sha256((self.project / ".astra/project.json").read_bytes()),
        )
        self.assertEqual(
            plan["method"]["revision"], project_context(self.project)["method_revision"]
        )
        self.assertEqual(plan["plan_digest"], _plan_digest(plan))

    def test_preview_refuses_invalid_managed_targets_without_writing(self) -> None:
        for contents in (
            SETUP_START + "\nonly start\n",
            SETUP_START + "\na\n" + SETUP_END + "\n" + SETUP_START + "\nb\n" + SETUP_END,
        ):
            agents = self.project / "AGENTS.md"
            agents.write_text(contents)
            before = agents.read_bytes()
            plan = preview_setup(self.project, self.proposal())
            self.assertFalse(plan["ready"])
            self.assertTrue(plan["conflicts"])
            self.assertEqual(agents.read_bytes(), before)

    def test_preview_refuses_symlink_non_utf8_oversized_and_unmanaged_setup_files(self) -> None:
        outside = Path(self.temporary.name) / "outside"
        outside.write_text("do not touch")
        agents = self.project / "AGENTS.md"
        agents.unlink()
        agents.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            preview_setup(self.project, self.proposal())
        agents.unlink()
        agents.write_bytes(b"\xff")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            preview_setup(self.project, self.proposal())
        agents.write_bytes(b"x" * 300_001)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            preview_setup(self.project, self.proposal())
        agents.write_text("restored\n")
        setup = self.project / ".astra/SETUP.md"
        setup.write_text("unmanaged local configuration\n")
        with self.assertRaisesRegex(ValueError, "Unmanaged"):
            preview_setup(self.project, self.proposal())

    def test_owner_recommendations_never_become_manifest_changes(self) -> None:
        before = (self.project / ".astra/project.json").read_bytes()
        proposal = self.proposal()
        proposal["owner_recommendations"] = [
            {"owner": "new owner", "recommendation": "This remains a recommendation."}
        ]

        plan = preview_setup(self.project, proposal)

        self.assertEqual((self.project / ".astra/project.json").read_bytes(), before)
        self.assertEqual(
            {target["path"] for target in plan["targets"]},
            {"AGENTS.md", "CLAUDE.md", "GEMINI.md", ".astra/SETUP.md"},
        )
        self.assertEqual(plan["owner_recommendations"], proposal["owner_recommendations"])

    def test_preview_omits_the_optional_setup_guide_target(self) -> None:
        proposal = self.proposal()
        del proposal["setup_guide"]

        plan = preview_setup(self.project, proposal)

        self.assertTrue(plan["ready"])
        self.assertEqual(
            {target["path"] for target in plan["targets"]},
            {"AGENTS.md", "CLAUDE.md", "GEMINI.md"},
        )


def _sha256(value: bytes) -> str:
    import hashlib

    return hashlib.sha256(value).hexdigest()


def _plan_digest(plan: dict) -> str:
    import hashlib
    import json

    value = copy.deepcopy(plan)
    del value["plan_digest"]
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


if __name__ == "__main__":
    unittest.main()
