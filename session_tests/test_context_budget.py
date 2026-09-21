"""Exact Astra-owned launch-context measurements."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from astra_session.context_budget import (
    TokenEstimate,
    estimate_tokens,
    measure_launch_context,
    source_transport,
)
from astra_session.project import initialize, load_project


class ContextBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Path("/workspace/project")
        self.manifest = {
            "project_id": "project-123",
            "method_file": ".astra/method.json",
            "guide_file": ".astra/METHOD.md",
            "context": ["evidence.md"],
        }
        self.session = {
            "id": "session-123",
            "project": str(self.project),
            "project_id": "project-123",
            "method_revision": 7,
            "method_digest": "a" * 64,
        }
        self.inventory = {
            "project": str(self.project),
            "project_id": "project-123",
            "manifest": self.manifest,
            "method_revision": 7,
            "method_digest": "a" * 64,
            "sources": [
                {
                    "path": str(self.project / "AGENTS.md"),
                    "role": "project entry card",
                    "availability": "available",
                    "digest": "b" * 64,
                    "modified_at": 12,
                    "size_bytes": 20,
                },
                {
                    "path": str(self.project / ".astra/project.json"),
                    "role": "project manifest",
                    "availability": "available",
                    "digest": "c" * 64,
                    "modified_at": 13,
                    "size_bytes": 30,
                },
                {
                    "path": str(self.project / ".astra/METHOD.md"),
                    "role": "project guide",
                    "availability": "available",
                    "digest": "d" * 64,
                    "modified_at": 14,
                    "size_bytes": 40,
                },
                {
                    "path": str(self.project / "missing.md"),
                    "role": "declared context",
                    "availability": "unavailable",
                    "digest": None,
                    "modified_at": None,
                    "size_bytes": None,
                },
            ],
        }

    def test_estimate_tokens_uses_the_documented_utf8_heuristic(self) -> None:
        self.assertEqual(estimate_tokens(0), TokenEstimate(0))
        self.assertEqual(estimate_tokens(1), TokenEstimate(1))
        self.assertEqual(estimate_tokens(4), TokenEstimate(1))
        self.assertEqual(estimate_tokens(5), TokenEstimate(2))
        self.assertEqual(estimate_tokens(len("שלום".encode())).value, 2)
        self.assertEqual(estimate_tokens(len("😀".encode())).value, 1)
        with self.assertRaisesRegex(ValueError, "non-negative integer"):
            estimate_tokens(True)
        with self.assertRaisesRegex(ValueError, "non-negative integer"):
            estimate_tokens(-1)

    def test_source_transport_distinguishes_all_context_surfaces(self) -> None:
        self.assertEqual(
            source_transport(
                self.project / "AGENTS.md", self.manifest, role="project entry card"
            ),
            "provider-discovery",
        )
        self.assertEqual(
            source_transport(
                self.project / ".astra/project.json", self.manifest, role="project manifest"
            ),
            "represented",
        )
        self.assertEqual(
            source_transport(
                self.project / ".astra/METHOD.md", self.manifest, role="project guide"
            ),
            "embedded",
        )
        self.assertEqual(
            source_transport(
                self.project / "evidence.md",
                self.manifest,
                role="declared context",
                declared_context=True,
            ),
            "embedded",
        )
        self.assertEqual(
            source_transport(self.project / "other.md", self.manifest, role="unrelated"),
            "not-available",
        )

    def test_source_transport_uses_real_manifest_and_explicit_source_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary) / "project"
            project.mkdir()
            (project / "nested").mkdir()
            (project / "nested/AGENTS.md").write_text("Nested declared context\n")
            owners = Path(temporary) / "owners.json"
            owners.write_text(
                json.dumps({"schema": "astra-owners-v1", "context": ["nested/AGENTS.md"]})
            )
            initialize(project, owners=owners)
            manifest = load_project(project)

            self.assertNotIn("project", manifest)
            self.assertEqual(
                source_transport(project / "AGENTS.md", manifest, role="project entry card"),
                "provider-discovery",
            )
            self.assertEqual(
                source_transport(
                    project / "nested/AGENTS.md",
                    manifest,
                    role="declared context",
                    declared_context=True,
                ),
                "embedded",
            )

    def test_measurement_reports_only_astra_owned_prompt_and_unknown_surfaces(self) -> None:
        report = measure_launch_context(self.session, "שלום 😀", self.inventory)

        self.assertEqual(report["schema"], "astra-context-budget-v1")
        self.assertEqual(
            report["session"],
            {
                "id": "session-123",
                "project": str(self.project),
                "project_id": "project-123",
                "method_revision": 7,
                "method_digest": "a" * 64,
            },
        )
        self.assertEqual(report["prompt"]["utf8_bytes"], len("שלום 😀".encode()))
        self.assertEqual(report["prompt"]["token_estimate"], TokenEstimate(4).__dict__)
        self.assertEqual(report["prompt"]["allocation_status"], "not-evaluated")
        self.assertNotIn("model_window", report)
        self.assertNotIn("allocation_tokens", report["prompt"])
        self.assertEqual(
            [source["transport"] for source in report["sources"]],
            ["provider-discovery", "represented", "embedded", "embedded"],
        )
        self.assertEqual(
            report["excluded_surfaces"],
            [
                "provider system instructions",
                "tool schemas/results",
                "skill catalogs and bodies",
                "conversation history",
                "later repository reads",
                "output reserve",
            ],
        )
        self.assertEqual(report["capability_lifecycle"]["available"], "unknown")
        self.assertIn("unavailable", " ".join(report["warnings"]))

    def test_operator_allocation_only_changes_estimate_status(self) -> None:
        within = measure_launch_context(
            self.session, "12345", self.inventory, allocated_input_tokens=2
        )
        exceeds = measure_launch_context(
            self.session, "12345", self.inventory, allocated_input_tokens=1
        )

        self.assertEqual(within["prompt"]["allocation_tokens"], 2)
        self.assertEqual(within["prompt"]["allocation_status"], "within-estimate")
        self.assertEqual(exceeds["prompt"]["allocation_status"], "exceeds-estimate")
        with self.assertRaisesRegex(ValueError, "positive integer"):
            measure_launch_context(
                self.session, "prompt", self.inventory, allocated_input_tokens=0
            )


if __name__ == "__main__":
    unittest.main()
