"""`counterfoil learn review-loadout`: provider-drafted loadout cleanup, seen from the CLI."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import main
from counterfoil_session.project import initialize


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=repository, check=True, capture_output=True, timeout=10
    )


class LoadoutReviewCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "private-state"
        self.repository = self.root / "entry"
        self.repository.mkdir()
        _git(self.repository, "init", "-b", "main")
        _git(self.repository, "config", "user.name", "Test")
        _git(self.repository, "config", "user.email", "test@example.invalid")
        (self.repository / "context").mkdir()
        (self.repository / "context/guide.md").write_text("core launch guide\n")
        (self.repository / "context/playbook.md").write_text("rarely needed playbook " * 40)
        manifest = initialize(self.repository)
        self.project_id = manifest["project_id"]
        manifest["context_packages"] = {
            "core": {
                "display_name": "Core",
                "purpose": "Launch context",
                "revision": 1,
                "sources": [
                    {
                        "source_id": "guide",
                        "path": "context/guide.md",
                        "required": True,
                        "transport": "supplied",
                    },
                    {
                        "source_id": "playbook",
                        "path": "context/playbook.md",
                        "required": False,
                        "transport": "supplied",
                    },
                ],
            }
        }
        manifest["loadouts"] = {
            "default": {
                "display_name": "Default",
                "purpose": "Launch context",
                "revision": 1,
                "package_ids": ["core"],
                "requested_skill_ids": [],
            }
        }
        manifest["default_loadout_id"] = "default"
        (self.repository / ".counterfoil/project.json").write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".")
        _git(self.repository, "commit", "-m", "base")

    def fake_provider(self, review: dict) -> Path:
        path = self.root / "fake-provider"
        path.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"review = {review!r}\n"
            "print(json.dumps({'result': json.dumps(review)}))\n"
        )
        path.chmod(0o700)
        return path

    def invoke(self, *arguments: str) -> tuple[int, dict, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["--state-dir", str(self.state), *arguments])
        return (
            code,
            json.loads(output.getvalue()) if output.getvalue() else {},
            errors.getvalue(),
        )

    def review(self, proposal: dict) -> tuple[int, dict, str]:
        with patch("shutil.which", return_value=str(self.fake_provider(proposal))):
            return self.invoke(
                "learn",
                "review-loadout",
                "default",
                "--provider",
                "claude",
                "--repository",
                str(self.repository),
                "--json",
            )

    def project_files(self) -> dict[Path, bytes]:
        return {
            path: path.read_bytes()
            for path in self.repository.rglob("*")
            if path.is_file() and ".git" not in path.parts
        }

    def test_keep_is_a_valid_review_and_changes_nothing(self) -> None:
        before = self.project_files()
        code, payload, errors = self.review(
            {"outcome": "keep", "changes": [], "rationale": "Already lean."}
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(payload["schema"], "counterfoil-loadout-review-v1")
        result = payload["result"]
        self.assertEqual(result["loadout_id"], "default")
        self.assertEqual(result["revision"], 1)
        self.assertEqual(result["outcome"], "keep")
        self.assertEqual(result["changes"], [])
        self.assertIsNone(result["save_request"])
        self.assertEqual(self.project_files(), before)

    def test_revise_drafts_a_save_request_the_existing_save_path_accepts(self) -> None:
        before = self.project_files()
        code, payload, errors = self.review(
            {
                "outcome": "revise",
                "changes": [
                    {
                        "source_id": "playbook",
                        "change": "make-discoverable",
                        "reason": "Only needed for escalations.",
                    }
                ],
                "rationale": "Most launches never read the playbook.",
            }
        )
        self.assertEqual(code, 0, errors)
        result = payload["result"]
        self.assertEqual(result["outcome"], "revise")
        self.assertEqual(result["always_on_bytes"], {"before": 938, "after": 18})
        self.assertEqual(self.project_files(), before, "a review never writes the project")

        request = self.root / "save-request.json"
        request.write_text(json.dumps(result["save_request"]))
        code, plan, errors = self.invoke(
            "loadout",
            "save",
            "--file",
            str(request),
            "--expected-revision",
            "1",
            "--retry-key",
            "review-1",
            "--repository",
            str(self.repository),
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(plan["schema"], "counterfoil-loadout-save-plan-v1")
        self.assertEqual(plan["result"]["revision"], 2)
        proposed = plan["result"]["plan"]
        sources = {
            source["source_id"]: source
            for source in json.loads(proposed["proposed_declaration"])["context_packages"][
                "core"
            ]["sources"]
        }
        self.assertEqual(sources["playbook"]["transport"], "discoverable")
        self.assertEqual(sources["guide"]["transport"], "supplied")

    def test_unsafe_drafts_are_refused_and_change_nothing(self) -> None:
        before = self.project_files()
        unsafe = {
            "drop-required": {"source_id": "guide", "change": "drop", "reason": "x"},
            "unknown-source": {"source_id": "ghost", "change": "drop", "reason": "x"},
            "unknown-change": {"source_id": "playbook", "change": "rewrite", "reason": "x"},
        }
        for name, change in unsafe.items():
            with self.subTest(name):
                code, payload, _ = self.review(
                    {"outcome": "revise", "changes": [change], "rationale": "x"}
                )
                self.assertEqual(code, 1)
                self.assertEqual(payload["error"], "invalid-loadout-review")
        self.assertEqual(self.project_files(), before)


if __name__ == "__main__":
    unittest.main()
