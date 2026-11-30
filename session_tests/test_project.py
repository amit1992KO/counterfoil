from __future__ import annotations

import concurrent.futures
import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

import counterfoil_session.project as project_module
from counterfoil_session.project import (
    discover_project,
    initialize,
    load_project,
    project_context,
    revise_method,
)


class ProjectTests(unittest.TestCase):
    def _write_work_session_policy(self, policy: object) -> None:
        path = self.project / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        manifest["work_session"] = policy
        path.write_text(json.dumps(manifest))

    def _valid_work_session_policy(self) -> dict:
        return {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {"id": "unit", "argv": ["python3", "-m", "unittest"], "timeout_seconds": 120}
            ],
        }

    def test_work_session_policy_is_optional_for_legacy_reads_but_required_for_managed_start(
        self,
    ) -> None:
        initialize(self.project)
        manifest = load_project(self.project)
        self.assertNotIn("work_session", manifest)
        self.assertIsNone(project_module.work_session_policy(manifest))
        with self.assertRaisesRegex(ValueError, "policy-required"):
            project_module.require_work_session_policy(manifest)

    def test_work_session_policy_normalizes_exact_local_and_remote_modes(self) -> None:
        initialize(self.project)
        local = self._valid_work_session_policy()
        self._write_work_session_policy(local)
        normalized = project_module.require_work_session_policy(load_project(self.project))
        self.assertEqual(normalized.integration_ref, "refs/heads/main")
        self.assertEqual(normalized.publication, "local-only")
        self.assertIsNone(normalized.remote)
        self.assertEqual(normalized.required_checks[0].id, "unit")
        self.assertEqual(normalized.required_checks[0].argv, ("python3", "-m", "unittest"))
        self.assertEqual(normalized.required_checks[0].timeout_seconds, 120)
        self.assertIsInstance(normalized.required_checks, tuple)
        with self.assertRaises(FrozenInstanceError):
            normalized.publication = "remote-required"
        with self.assertRaises(FrozenInstanceError):
            normalized.required_checks[0].timeout_seconds = 1

        remote = dict(local, publication="remote-required", remote="origin")
        self._write_work_session_policy(remote)
        normalized = project_module.require_work_session_policy(load_project(self.project))
        self.assertEqual(normalized.publication, "remote-required")
        self.assertEqual(normalized.remote, "origin")

    def test_work_session_policy_preserves_empty_argument_after_executable(self) -> None:
        initialize(self.project)
        policy = self._valid_work_session_policy()
        policy["required_checks"][0]["argv"] = ["python3", "-c", ""]
        self._write_work_session_policy(policy)
        normalized = project_module.require_work_session_policy(load_project(self.project))
        self.assertEqual(normalized.required_checks[0].argv, ("python3", "-c", ""))

    def test_work_session_policy_rejects_malformed_and_unsafe_values(self) -> None:
        initialize(self.project)
        base = self._valid_work_session_policy()
        check = base["required_checks"][0]
        cases = {
            "null policy": None,
            "unknown policy key": dict(base, extra=True),
            "missing policy key": {k: v for k, v in base.items() if k != "remote"},
            "invalid publication": dict(base, publication="automatic"),
            "remote required but absent": dict(base, publication="remote-required"),
            "local-only with remote": dict(base, remote="origin"),
            "empty checks": dict(base, required_checks=[]),
            "invalid ref short": dict(base, integration_ref="main"),
            "invalid ref option": dict(base, integration_ref="refs/heads/-main"),
            "invalid ref path": dict(base, integration_ref="refs/heads/main/../other"),
            "invalid ref lock suffix": dict(base, integration_ref="refs/heads/topic.lock"),
            "invalid ref shell": dict(base, integration_ref="refs/heads/main;echo pwned"),
            "invalid remote space": dict(
                base, publication="remote-required", remote="my remote"
            ),
            "invalid remote option": dict(
                base, publication="remote-required", remote="-origin"
            ),
            "invalid remote shell": dict(
                base, publication="remote-required", remote="origin;echo"
            ),
            "invalid remote double dot": dict(
                base, publication="remote-required", remote="origin..backup"
            ),
            "invalid remote lock suffix": dict(
                base, publication="remote-required", remote="origin.lock"
            ),
            "invalid remote trailing dot": dict(
                base, publication="remote-required", remote="origin."
            ),
            "shell command string": dict(
                base, required_checks=[dict(check, argv="ruff check .")]
            ),
            "unknown check key": dict(base, required_checks=[dict(check, shell=False)]),
            "invalid check ID": dict(base, required_checks=[dict(check, id="-unit")]),
            "empty argv": dict(base, required_checks=[dict(check, argv=[])]),
            "empty executable": dict(base, required_checks=[dict(check, argv=["", "--help"])]),
            "blank executable": dict(base, required_checks=[dict(check, argv=["   "])]),
            "non-string argument": dict(base, required_checks=[dict(check, argv=["echo", 1])]),
            "NUL argument": dict(base, required_checks=[dict(check, argv=["echo", "a\0b"])]),
            "C1 control argument": dict(
                base, required_checks=[dict(check, argv=["echo", "\u0085"])]
            ),
            "unencodable argument": dict(
                base, required_checks=[dict(check, argv=["echo", "\ud800"])]
            ),
            "duplicate check IDs": dict(base, required_checks=[check, dict(check)]),
            "too many checks": dict(
                base,
                required_checks=[dict(check, id=f"check-{number}") for number in range(17)],
            ),
            "too many arguments": dict(base, required_checks=[dict(check, argv=["echo"] * 33)]),
            "oversized argument": dict(base, required_checks=[dict(check, argv=["a" * 1001])]),
            "zero timeout": dict(base, required_checks=[dict(check, timeout_seconds=0)]),
            "excessive timeout": dict(
                base, required_checks=[dict(check, timeout_seconds=3601)]
            ),
            "boolean timeout": dict(base, required_checks=[dict(check, timeout_seconds=True)]),
        }
        for label, policy in cases.items():
            with self.subTest(label=label):
                self._write_work_session_policy(policy)
                with self.assertRaises(ValueError):
                    load_project(self.project)

    def test_work_session_policy_accepts_exact_check_boundaries(self) -> None:
        initialize(self.project)
        policy = self._valid_work_session_policy()
        policy["required_checks"] = [
            {"id": f"check-{number}", "argv": ["a" * 1000] * 32, "timeout_seconds": 3600}
            for number in range(16)
        ]
        policy["required_checks"][0]["timeout_seconds"] = 1
        self._write_work_session_policy(policy)
        normalized = project_module.require_work_session_policy(load_project(self.project))
        self.assertEqual(len(normalized.required_checks), 16)
        self.assertEqual(len(normalized.required_checks[0].argv), 32)
        self.assertEqual(normalized.required_checks[0].timeout_seconds, 1)

    def test_pending_setup_blocks_project_loading(self) -> None:
        initialize(self.project)
        (self.project / ".counterfoil/state/.setup-apply.json").write_text("{}")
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
                (self.project / name).read_text().count("<!-- COUNTERFOIL PROJECT START -->"), 1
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
        (inner / ".git").write_text("gitdir: /not-read-by-counterfoil\n")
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
        (self.project / "department/counterfoil-method.md").write_text("DO NOT INJECT")
        manifest = initialize(self.project)
        self.assertTrue(all(b["kind"] == "sqlite" for b in manifest["bindings"].values()))
        self.assertNotIn("DO NOT INJECT", project_context(self.project)["context"])

    def test_symlinks_and_unsafe_manifest_paths_refuse_without_external_writes(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.project / ".counterfoil").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            initialize(self.project)
        self.assertEqual(list(outside.iterdir()), [])
        (self.project / ".counterfoil").unlink()
        initialize(self.project)
        path = self.project / ".counterfoil/project.json"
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
        self.assertFalse((self.project / ".counterfoil/project.json").exists())

    def test_nearer_package_root_wins_but_instruction_cards_do_not_split(self) -> None:
        initialize(self.project)
        child = self.project / "child"
        child.mkdir()
        (child / "CLAUDE.md").write_text("# Local role")
        self.assertEqual(discover_project(child), self.project)
        (child / "package.json").write_text("{}")
        self.assertEqual(discover_project(child), child)

    def test_state_directory_collision_has_no_managed_writes(self) -> None:
        (self.project / ".counterfoil").mkdir()
        state = self.project / ".counterfoil/state"
        state.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "must be a directory"):
            initialize(self.project)
        self.assertFalse((self.project / ".counterfoil/method.json").exists())
        self.assertFalse((self.project / ".counterfoil/.adoption.json").exists())
        self.assertEqual(state.read_text(), "preserve")
        state.unlink()
        initialize(self.project)

    def test_interrupted_adoption_resumes_and_preserves_crlf(self) -> None:
        import counterfoil_session.project as project_module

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
        pending = json.loads((self.project / ".counterfoil/.adoption.json").read_text())
        recovered = initialize(self.project)
        self.assertEqual(recovered["project_id"], pending["manifest"]["project_id"])
        self.assertTrue((self.project / "AGENTS.md").read_bytes().startswith(original))
        self.assertFalse((self.project / ".counterfoil/.adoption.json").exists())
        self.assertEqual(initialize(self.project), recovered)

    def test_interrupted_adoption_refuses_user_changes(self) -> None:
        import counterfoil_session.project as project_module

        with patch.object(project_module, "_write_text", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                initialize(self.project)
        guide = self.project / ".counterfoil/METHOD.md"
        guide.write_text("User replacement")
        with self.assertRaisesRegex(ValueError, "user changes preserved"):
            initialize(self.project)
        self.assertEqual(guide.read_text(), "User replacement")
        self.assertFalse((self.project / ".counterfoil/project.json").exists())

    def test_existing_legacy_database_is_referenced_without_opening(self) -> None:
        (self.project / ".counterfoil").mkdir()
        legacy = self.project / ".counterfoil/work.db"
        original = b"Unknown application database, do not import"
        legacy.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "explicit"):
            initialize(self.project)
        from counterfoil_session.primitives import FIELDS

        config = self.project / "owners.json"
        config.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {
                        kind: {"kind": "files", "path": ".counterfoil/work.db"}
                        for kind in (*FIELDS, "graph")
                    },
                }
            )
        )
        manifest = initialize(self.project, owners=config)
        self.assertTrue(
            all(
                owner == {"kind": "files", "path": ".counterfoil/work.db"}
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
        from counterfoil_session.project import ENTRY_FILES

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
        from counterfoil_session.project import BRIDGE, ENTRY_FILES

        manifest = initialize(self.project)
        originals = {}
        for name in ENTRY_FILES:
            originals[name] = (f"# Existing {name}\r\n" + BRIDGE).encode()
            (self.project / name).write_bytes(originals[name])
        method_before = (self.project / ".counterfoil/method.json").read_bytes()
        self.assertEqual(initialize(self.project), manifest)
        self.assertEqual(
            (self.project / ".counterfoil/method.json").read_bytes(), method_before
        )
        for name, original in originals.items():
            self.assertEqual((self.project / name).read_bytes(), original)

    def test_malformed_method_history_and_manifest_header_are_rejected(self) -> None:
        initialize(self.project)
        path = self.project / ".counterfoil/method.json"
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
        manifest_path = self.project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["method_version"]
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "method version"):
            initialize(self.project)

    def test_expected_digest_is_checked_after_project_lock_acquisition(self) -> None:
        from contextlib import contextmanager

        import counterfoil_session.project as project_module

        initialize(self.project)
        current = project_context(self.project)
        real_lock = project_module.project_lock

        @contextmanager
        def changed_before_lock(project, *, write=True):
            if write:
                guide = project / ".counterfoil/METHOD.md"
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
