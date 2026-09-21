from __future__ import annotations

import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from astra_session.project import (
    discover_project,
    initialize,
    load_project,
    project_context,
    revise_method,
)


class ProjectTests(unittest.TestCase):
    def test_pending_setup_blocks_project_loading(self) -> None:
        initialize(self.project)
        (self.project / ".astra/state/.setup-apply.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "setup"):
            load_project(self.project)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "one project"
        self.project.mkdir()

    def test_initialization_is_idempotent_and_preserves_existing_instructions(self) -> None:
        original = b"# Existing rules\nKeep existing authority.\n"
        (self.project / "AGENTS.md").write_bytes(original)
        first = initialize(self.project)
        before = {
            str(p.relative_to(self.project)): p.read_bytes()
            for p in self.project.rglob("*")
            if p.is_file() and p.suffix != ".db"
        }
        second = initialize(self.project)
        self.assertEqual(first["project_id"], second["project_id"])
        self.assertTrue((self.project / "AGENTS.md").read_bytes().startswith(original))
        self.assertEqual(
            before,
            {
                str(p.relative_to(self.project)): p.read_bytes()
                for p in self.project.rglob("*")
                if p.is_file() and p.suffix != ".db"
            },
        )
        self.assertTrue((self.project / first["database"]).exists())
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
            self.assertEqual(
                (self.project / name).read_text().count("<!-- ASTRA PROJECT START -->"), 1
            )

    def test_concurrent_initialization_commits_one_identity(self) -> None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            values = list(pool.map(lambda _: initialize(self.project), range(4)))
        self.assertEqual(len({v["project_id"] for v in values}), 1)

    def test_nested_git_root_does_not_inherit_outer_project(self) -> None:
        initialize(self.project)
        sub = self.project / "src"
        sub.mkdir()
        self.assertEqual(discover_project(sub), self.project)
        inner = sub / "other"
        inner.mkdir()
        (inner / ".git").write_text("gitdir: /not-read-by-astra\n")
        leaf = inner / "lib"
        leaf.mkdir()
        self.assertEqual(discover_project(leaf), inner)
        other = initialize(inner)
        self.assertNotEqual(other["project_id"], load_project(self.project)["project_id"])

    def test_two_projects_do_not_share_method_revisions(self) -> None:
        initialize(self.project)
        other = self.root / "two"
        other.mkdir()
        initialize(other)
        current = project_context(self.project)
        method = dict(current["method"], WS02="This project only: validate the control.")
        revise_method(self.project, 1, method, "Control defect")
        self.assertEqual(project_context(self.project)["method_revision"], 2)
        self.assertEqual(project_context(other)["method_revision"], 1)
        self.assertNotIn("This project only", project_context(other)["context"])

    def test_lookalike_directories_do_not_assign_owners(self) -> None:
        for name in ("registry", "lanes", "wiki", "department"):
            (self.project / name).mkdir()
        (self.project / "department/astra-method.md").write_text("DO NOT INJECT")
        manifest = initialize(self.project)
        self.assertTrue(all(b["kind"] == "sqlite" for b in manifest["bindings"].values()))
        self.assertNotIn("DO NOT INJECT", project_context(self.project)["context"])

    def test_symlinks_and_unsafe_manifest_paths_refuse_without_external_writes(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.project / ".astra").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            initialize(self.project)
        self.assertEqual(list(outside.iterdir()), [])
        (self.project / ".astra").unlink()
        initialize(self.project)
        path = self.project / ".astra/project.json"
        data = json.loads(path.read_text())
        data["database"] = "../outside/escape.db"
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            load_project(self.project)

    def test_instruction_symlink_and_unmanaged_collision_are_not_overwritten(self) -> None:
        outside = self.root / "instructions"
        outside.write_text("keep")
        (self.project / "CLAUDE.md").symlink_to(outside)
        with self.assertRaises(ValueError):
            initialize(self.project)
        self.assertEqual(outside.read_text(), "keep")
        self.assertFalse((self.project / ".astra/project.json").exists())

    def test_nearer_package_root_wins_but_instruction_cards_do_not_split(self) -> None:
        initialize(self.project)
        child = self.project / "child"
        child.mkdir()
        (child / "CLAUDE.md").write_text("# Local role")
        self.assertEqual(discover_project(child), self.project)
        (child / "package.json").write_text("{}")
        self.assertEqual(discover_project(child), child)

    def test_state_directory_collision_has_no_managed_writes(self) -> None:
        (self.project / ".astra").mkdir()
        state = self.project / ".astra/state"
        state.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "must be a directory"):
            initialize(self.project)
        self.assertFalse((self.project / ".astra/method.json").exists())
        self.assertFalse((self.project / ".astra/.adoption.json").exists())
        self.assertEqual(state.read_text(), "preserve")
        state.unlink()
        initialize(self.project)

    def test_interrupted_adoption_resumes_and_preserves_crlf(self) -> None:
        import astra_session.project as project_module

        original = b"# Rules\r\nKeep these bytes.\r\n"
        (self.project / "AGENTS.md").write_bytes(original)
        real_write = project_module._write_text

        def interrupted(path, content):
            if path.name == "CLAUDE.md":
                raise OSError("simulated interruption")
            real_write(path, content)

        with patch.object(project_module, "_write_text", side_effect=interrupted):
            with self.assertRaises(OSError):
                initialize(self.project)
        pending = json.loads((self.project / ".astra/.adoption.json").read_text())
        recovered = initialize(self.project)
        self.assertEqual(recovered["project_id"], pending["manifest"]["project_id"])
        self.assertTrue((self.project / "AGENTS.md").read_bytes().startswith(original))
        self.assertFalse((self.project / ".astra/.adoption.json").exists())
        self.assertEqual(initialize(self.project), recovered)

    def test_interrupted_adoption_refuses_user_changes(self) -> None:
        import astra_session.project as project_module

        with patch.object(project_module, "_write_text", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                initialize(self.project)
        guide = self.project / ".astra/METHOD.md"
        guide.write_text("User replacement")
        with self.assertRaisesRegex(ValueError, "user changes preserved"):
            initialize(self.project)
        self.assertEqual(guide.read_text(), "User replacement")
        self.assertFalse((self.project / ".astra/project.json").exists())

    def test_existing_legacy_database_is_referenced_without_opening(self) -> None:
        (self.project / ".astra").mkdir()
        legacy = self.project / ".astra/work.db"
        original = b"Unknown application database, do not import"
        legacy.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "explicit"):
            initialize(self.project)
        from astra_session.primitives import FIELDS

        config = self.project / "owners.json"
        config.write_text(
            json.dumps(
                {
                    "schema": "astra-owners-v1",
                    "bindings": {
                        kind: {"kind": "files", "path": ".astra/work.db"}
                        for kind in (*FIELDS, "graph")
                    },
                }
            )
        )
        manifest = initialize(self.project, owners=config)
        self.assertTrue(
            all(
                owner == {"kind": "files", "path": ".astra/work.db"}
                for owner in manifest["bindings"].values()
            )
        )
        self.assertEqual(legacy.read_bytes(), original)

    def test_reinitialization_rejects_modified_or_missing_bridges(self) -> None:
        initialize(self.project)
        entry = self.project / "CLAUDE.md"
        original = entry.read_bytes()
        for contents in (None, b"# User replacement\n"):
            if contents is None:
                entry.unlink()
            else:
                entry.write_bytes(contents)
            with self.assertRaisesRegex(ValueError, "bridge"):
                initialize(self.project)
            self.assertEqual(entry.read_bytes() if entry.exists() else None, contents)
            entry.write_bytes(original)

    def test_new_entry_cards_link_each_other_and_preserve_existing_bytes(self) -> None:
        from astra_session.project import ENTRY_FILES

        originals = {
            name: f"# Existing {name}\r\nKeep these bytes.\r\n".encode() for name in ENTRY_FILES
        }
        for name, original in originals.items():
            (self.project / name).write_bytes(original)
        initialize(self.project)
        for name, original in originals.items():
            content = (self.project / name).read_bytes()
            self.assertTrue(content.startswith(original))
            for peer in ENTRY_FILES:
                if peer != name:
                    self.assertIn(f"[{peer}]({peer})".encode(), content)

    def test_existing_adopted_cards_without_navigation_are_not_migrated(self) -> None:
        from astra_session.project import BRIDGE, ENTRY_FILES

        manifest = initialize(self.project)
        originals = {}
        for name in ENTRY_FILES:
            originals[name] = (f"# Existing {name}\r\n" + BRIDGE).encode()
            (self.project / name).write_bytes(originals[name])
        method_before = (self.project / ".astra/method.json").read_bytes()
        self.assertEqual(initialize(self.project), manifest)
        self.assertEqual((self.project / ".astra/method.json").read_bytes(), method_before)
        for name, original in originals.items():
            self.assertEqual((self.project / name).read_bytes(), original)

    def test_malformed_method_history_and_manifest_header_are_rejected(self) -> None:
        initialize(self.project)
        path = self.project / ".astra/method.json"
        original = json.loads(path.read_text())
        for history in (
            None,
            [],
            [{"revision": 1}],
            [dict(original["history"][0], revision=2)],
        ):
            path.write_text(json.dumps(dict(original, history=history)))
            with self.assertRaises(ValueError):
                project_context(self.project)
            with self.assertRaises(ValueError):
                revise_method(self.project, 1, original["method"], "Should fail")
        path.write_text(json.dumps(original))
        manifest_path = self.project / ".astra/project.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["method_version"]
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "method version"):
            initialize(self.project)

    def test_expected_digest_is_checked_after_project_lock_acquisition(self) -> None:
        from contextlib import contextmanager

        import astra_session.project as project_module

        initialize(self.project)
        current = project_context(self.project)
        real_lock = project_module.project_lock

        @contextmanager
        def changed_before_lock(project, *, write=True):
            if write:
                guide = project / ".astra/METHOD.md"
                guide.write_text(guide.read_text() + "\nConcurrent owner edit\n")
            with real_lock(project, write=write):
                yield

        with patch.object(project_module, "project_lock", changed_before_lock):
            with self.assertRaisesRegex(ValueError, "changed since the draft"):
                revise_method(
                    self.project,
                    1,
                    current["method"],
                    "Draft",
                    expected_digest=current["method_digest"],
                )
        self.assertEqual(project_context(self.project)["method_revision"], 1)


if __name__ == "__main__":
    unittest.main()
