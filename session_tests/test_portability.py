"""Owner declarations, inert labels and unrelated layouts exercise portability."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from counterfoil_session.assessment import assert_fresh, assess
from counterfoil_session.assessment_sources import (
    admitted_path,
    inspect_work,
    list_work,
    work_listing,
)
from counterfoil_session.observer import _project_file, snapshot
from counterfoil_session.owner_config import owner_path
from counterfoil_session.project import initialize, load_project, project_context


class PortabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve() / "sample"
        self.project.mkdir()
        self.config = self.project / "owners.json"

    def write(self, relative: str, text: str) -> Path:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def adopt(self, document: dict) -> dict:
        self.config.write_text(json.dumps(document))
        return initialize(self.project, owners=self.config)

    def test_custom_roots_context_and_old_profile_are_independent(self) -> None:
        self.write(
            "archive/a/b/result.json",
            json.dumps(
                {"title": "Review object", "lane": "alpha", "evidence": [{"path": "proof.txt"}]}
            ),
        )
        self.write("proof.txt", "Observed object")
        self.write("policy/local.txt", "Only this project context")
        self.write("graph.txt", "External owner retains its graph")
        declaration = {
            "schema": "counterfoil-owners-v1",
            "bindings": {
                "work": {"kind": "files", "path": "archive/a"},
                "graph": {"kind": "files", "path": "graph.txt"},
            },
            "context": ["policy/local.txt"],
        }
        manifest = self.adopt(declaration)
        self.assertEqual(initialize(self.project, owners=self.config), manifest)
        ref = "file:archive/a/b/result.json"
        self.assertEqual([r["work_ref"] for r in list_work(self.project)], [ref])
        self.assertEqual(inspect_work(self.project, ref, sources=[])["work"]["lane"], "alpha")
        projection = snapshot(self.project, [])
        self.assertIn("alpha", [lane["id"] for lane in projection["lanes"]])
        self.assertTrue(any("Roster coverage undeclared" in s for s in projection["limits"]))
        original = project_context(self.project)
        self.assertIn("Only this project context", original["context"])
        manifest_path = self.project / ".counterfoil/project.json"
        manifest["profile"] = "arbitrary previous installation label"
        manifest_path.write_text(json.dumps(manifest))
        self.assertEqual(project_context(self.project), original)
        self.assertEqual(load_project(self.project)["bindings"]["graph"]["path"], "graph.txt")
        receipt = assess(self.project, ref, sources=[])
        self.write("policy/local.txt", "Changed context")
        self.assertNotEqual(
            project_context(self.project)["method_digest"], original["method_digest"]
        )
        with self.assertRaises(ValueError):
            assert_fresh(self.project, receipt)

    def test_invalid_configuration_does_not_create_adoption_paths(self) -> None:
        self.write("existing.txt", "exists")
        self.write("existing.json", '{"title":"valid"}')
        self.write("linked.json", "{}").unlink()
        (self.project / "linked.json").symlink_to(self.project / "existing.json")
        invalid = [
            {},
            {"schema": "unknown"},
            {"schema": "counterfoil-owners-v1", "unknown": 1},
            {"schema": "counterfoil-owners-v1", "bindings": {"business": {}}},
            *[
                {"schema": "counterfoil-owners-v1", "bindings": {"work": b}}
                for b in (
                    {"kind": "files", "path": "missing"},
                    {"kind": "files", "path": "../escape"},
                    {"kind": "files", "path": "linked.json"},
                    {"kind": "files", "path": ".env"},
                    {"kind": "files", "path": "existing.txt", "adapter": "magic"},
                    {"kind": "sqlite", "path": "existing.txt"},
                )
            ],
            {"schema": "counterfoil-owners-v1", "context": ["missing.txt"]},
            {"schema": "counterfoil-owners-v1", "context": ["existing.txt"] * 17},
            {"schema": "counterfoil-owners-v1", "observation": {"roster": "missing.json"}},
            {"schema": "counterfoil-owners-v1", "observation": {"ledgers": ["existing.txt"]}},
            {"schema": "counterfoil-owners-v1", "observation": {"records": "existing.json"}},
        ]
        for document in invalid:
            with self.subTest(document=document), self.assertRaises(ValueError):
                self.adopt(document)
            self.assertFalse((self.project / ".counterfoil").exists())
        for text in (
            "x" * 64_001,
            '{"schema":"counterfoil-owners-v1","schema":"counterfoil-owners-v1"}',
        ):
            self.config.write_text(text)
            with self.assertRaises(ValueError):
                initialize(self.project, owners=self.config)
            self.assertFalse((self.project / ".counterfoil").exists())
        with self.assertRaises(ValueError):
            initialize(self.project, owners=self.project / "missing.json")
        self.assertFalse((self.project / ".counterfoil").exists())

    def test_existing_configuration_cannot_be_replaced(self) -> None:
        first = self.adopt({"schema": "counterfoil-owners-v1"})
        self.write("owner.json", '{"title":"Owned elsewhere"}')
        with self.assertRaisesRegex(ValueError, "reconfigured"):
            self.adopt(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "owner.json"}},
                }
            )
        self.assertEqual(load_project(self.project), first)

    def test_declared_step_container_and_sidecars_both_list(self) -> None:
        self.write("tracking/catalog.json", '{"steps":[{"sid":"step-1","title":"Step"}]}')
        self.write("elsewhere/nested/object.json", '{"title":"Object"}')
        self.adopt(
            {
                "schema": "counterfoil-owners-v1",
                "bindings": {
                    "work": {"kind": "files", "path": "tracking"},
                    "evidence": {"kind": "files", "path": "elsewhere"},
                },
            }
        )
        refs = [row["work_ref"] for row in list_work(self.project)]
        self.assertEqual(
            refs, ["file:elsewhere/nested/object.json", "file:tracking/catalog.json#step-1"]
        )
        self.assertEqual(
            inspect_work(self.project, refs[1], sources=[])["work"]["title"], "Step"
        )

    def test_declared_missing_checks_and_undeclared_families_differ(self) -> None:
        self.adopt({"schema": "counterfoil-owners-v1"})
        owner = self.write("result.json", '{"title":"Simple text edit","checks":{}}')
        result = assess(self.project, "file:result.json", sources=[])
        self.assertFalse(any(f["rule"].endswith(".missing") for f in result["findings"]))
        owner.write_text(
            json.dumps({"title": "Comparison", "checks": {"applicable": ["comparisons"]}})
        )
        result = assess(self.project, "file:result.json", sources=[])
        self.assertEqual(
            [f["rule"] for f in result["findings"] if f["rule"].endswith(".missing")],
            ["comparisons.missing"],
        )

    def test_unadopted_lookalikes_never_select_owners_or_read_rules(self) -> None:
        for folder in ("registry", "wiki", "lanes", "department", "work"):
            self.write(folder + "/result.counterfoil.json", '{"title":"Do not enumerate"}')
        self.write("department/counterfoil-method.md", "DO NOT LOAD")
        self.assertEqual(list_work(self.project), [])
        self.assertEqual(snapshot(self.project, [])["sources"], [])
        result = inspect_work(self.project, "file:work/result.counterfoil.json", sources=[])
        self.assertNotIn("DO NOT LOAD", result["context"])
        self.assertFalse((self.project / ".counterfoil").exists())

    def cli_listing(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "counterfoil_session/run.py"),
                "--state-dir",
                str(self.project.parent / "session-state"),
                "work",
                "list",
                "--json",
            ],
            cwd=self.project,
            text=True,
            capture_output=True,
            check=True,
        )

    def test_mixed_owner_keeps_supported_work_and_reports_omissions(self) -> None:
        self.write("shared/nested/item.json", '{"title":"Supported item","lane":"alpha"}')
        self.write("shared/steps.json", '{"steps":[{"sid":"one","title":"Supported step"}]}')
        self.write("shared/evidence.json", '[{"value":1}]')
        self.write("shared/calendar.json", '{"days":[1,2]}')
        self.write("shared/broken.json", '{"title":')
        self.adopt(
            {
                "schema": "counterfoil-owners-v1",
                "bindings": {"work": {"kind": "files", "path": "shared"}},
            }
        )
        listing = work_listing(self.project)
        self.assertEqual(
            [r["work_ref"] for r in listing["works"]],
            ["file:shared/nested/item.json", "file:shared/steps.json#one"],
        )
        self.assertEqual(list_work(self.project), listing["works"])
        self.assertEqual(listing["coverage"]["status"], "partial")
        self.assertEqual(
            {r["path"] for r in listing["coverage"]["omitted"]},
            {"shared/evidence.json", "shared/calendar.json", "shared/broken.json"},
        )
        command = self.cli_listing()
        self.assertEqual(json.loads(command.stdout), listing["works"])
        self.assertIn("Coverage omitted: shared/calendar.json", command.stderr)
        projection = snapshot(self.project, [])
        self.assertIn("alpha", [lane["id"] for lane in projection["lanes"]])
        self.assertFalse(any("Unsupported work record" in e for e in projection["errors"]))
        self.assertTrue(any("Malformed Counterfoil record" in e for e in projection["errors"]))
        skipped = [
            x for x in projection["limits"] if x.startswith("Record observation skipped")
        ]
        self.assertEqual(len(skipped), 1)
        self.assertIn("shared/calendar.json", skipped[0])
        self.assertIn("shared/evidence.json", skipped[0])
        for item in listing["coverage"]["omitted"]:
            with self.subTest(path=item["path"]), self.assertRaises(ValueError):
                inspect_work(self.project, "file:" + item["path"], sources=[])

    def test_safe_hidden_owner_observation_and_evidence_paths_agree(self) -> None:
        self.write(
            ".records/deep/.archive/work.json",
            json.dumps(
                {
                    "title": "Hidden owner",
                    "lane": "alpha",
                    "evidence": [{"path": ".proof/data.txt"}],
                }
            ),
        )
        self.write(".proof/data.txt", "Declared hidden evidence")
        self.write(".selected.json", '{"title":"Explicit observation","lane":"beta"}')
        self.adopt(
            {
                "schema": "counterfoil-owners-v1",
                "bindings": {"work": {"kind": "files", "path": ".records"}},
                "observation": {"records": [".selected.json"]},
            }
        )
        refs = ["file:.records/deep/.archive/work.json", "file:.selected.json"]
        self.assertEqual([r["work_ref"] for r in list_work(self.project)], refs)
        self.assertEqual([r["work_ref"] for r in json.loads(self.cli_listing().stdout)], refs)
        result = inspect_work(self.project, refs[0], sources=[])
        self.assertIn(".proof/data.txt", [e["ref"] for e in result["evidence"]])
        projection = snapshot(self.project, [])
        self.assertFalse(projection["errors"])
        self.assertEqual({lane["id"] for lane in projection["lanes"]}, {"alpha", "beta"})
        self.assertIn(
            str(self.project / ".proof/data.txt"), [s["path"] for s in projection["sources"]]
        )
        for relative in (
            ".git/data.json",
            ".ssh/data.json",
            ".aws/data.json",
            ".env.json",
            "private-token.json",
            "node_modules/work.json",
        ):
            with self.subTest(relative=relative):
                with self.assertRaises(ValueError):
                    owner_path(self.project, relative)
                with self.assertRaises(ValueError):
                    admitted_path(self.project, relative)
                self.assertIsNone(_project_file(self.project, relative))
