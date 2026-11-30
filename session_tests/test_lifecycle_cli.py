"""Project lifecycle commands create fresh sessions and expose read-only context."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.cli import main
from counterfoil_session.project import (
    RUNTIME_MIGRATION_PENDING,
    SETUP_PENDING,
    UPGRADE_PENDING,
    initialize,
    project_context,
    revise_method,
)
from counterfoil_session.store import Store


def refusal_object(kind: str) -> dict[str, str]:
    """The JSON error object a --json entry prints for a Session binding refusal."""
    return {"schema": "counterfoil-cli-error-v1", "error": kind}


class LifecycleCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "state"
        self.project = self.root / "adopted"
        self.project.mkdir()
        initialize(self.project)

    def invoke(self, *arguments: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                code = main(["--state-dir", str(self.state), *arguments])
            except SystemExit as exc:
                code = int(exc.code)
        return code, output.getvalue(), errors.getvalue()

    def test_new_cli_session_never_reuses_a_matching_project_session(self) -> None:
        existing = Store(self.state).project_session(self.project, "Release")

        code, output, errors = self.invoke("new", str(self.project), "--purpose", "Release")

        self.assertEqual(code, 0, errors)
        created = json.loads(output)
        self.assertNotEqual(created["id"], existing["id"])
        self.assertEqual(created["project"], str(self.project))
        self.assertEqual(created["method_source"], "project")
        self.assertEqual(len(Store(self.state).sessions()), 2)

    def test_open_without_a_purpose_honours_the_launch_environment(self) -> None:
        store = Store(self.state)
        bound = store.create(self.project, "Elsewhere", project_bound=True)

        with patch.dict("os.environ", {"COUNTERFOIL_SESSION_ID": bound["id"]}):
            code, output, errors = self.invoke("open", str(self.project), "--no-shell")

        self.assertEqual(code, 0, errors)
        self.assertEqual(output.strip(), bound["id"])
        self.assertEqual(len(store.sessions()), 1)

    def test_open_refuses_an_environment_session_of_another_project(self) -> None:
        other = self.root / "other"
        other.mkdir()
        initialize(other)
        store = Store(self.state)
        foreign = store.project_session(other)

        with patch.dict("os.environ", {"COUNTERFOIL_SESSION_ID": foreign["id"]}):
            code, output, errors = self.invoke("open", str(self.project), "--no-shell")

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("Session belongs to a different project", errors)
        self.assertIn("env -u COUNTERFOIL_SESSION_ID", errors)
        self.assertEqual([entry["id"] for entry in store.sessions()], [foreign["id"]])

    def test_open_without_a_purpose_reuses_the_standing_session(self) -> None:
        first = self.invoke("open", str(self.project), "--no-shell")
        second = self.invoke("open", str(self.project), "--no-shell")

        self.assertEqual((first[0], second[0]), (0, 0), first[2] + second[2])
        self.assertEqual(first[1], second[1])
        self.assertEqual(
            [entry["id"] for entry in Store(self.state).sessions()], [first[1].strip()]
        )

    def test_open_with_a_purpose_selects_that_standing_session_whatever_the_environment(
        self,
    ) -> None:
        other = self.root / "other"
        other.mkdir()
        initialize(other)
        store = Store(self.state)
        foreign = store.project_session(other)
        elsewhere = store.create(self.project, "Elsewhere", project_bound=True)

        created = []
        for environment in (foreign["id"], elsewhere["id"], "no-such-session"):
            with patch.dict("os.environ", {"COUNTERFOIL_SESSION_ID": environment}):
                code, output, errors = self.invoke(
                    "open", str(self.project), "--purpose", "Release", "--no-shell"
                )
            self.assertEqual(code, 0, errors)
            created.append(output.strip())

        self.assertEqual(len(set(created)), 1)
        standing = store.read(created[0])
        self.assertNotIn(standing["id"], (foreign["id"], elsewhere["id"]))
        self.assertEqual(
            (standing["project"], standing["purpose"]), (str(self.project), "Release")
        )
        self.assertEqual(len(store.sessions()), 3)

    def test_open_with_a_source_always_creates_a_fresh_session_whatever_the_environment(
        self,
    ) -> None:
        store = Store(self.state)
        existing = store.project_session(self.project)

        with patch.dict("os.environ", {"COUNTERFOIL_SESSION_ID": existing["id"]}):
            code, output, errors = self.invoke(
                "open",
                str(self.project),
                "--source",
                str(self.root / "visible.jsonl"),
                "--provider",
                "claude",
                "--no-shell",
            )

        self.assertEqual(code, 0, errors)
        self.assertNotEqual(output.strip(), existing["id"])
        self.assertEqual(len(store.sessions()), 2)

    def test_new_ignores_the_launch_environment(self) -> None:
        other = self.root / "other"
        other.mkdir()
        initialize(other)
        store = Store(self.state)
        standing = store.project_session(self.project)
        foreign = store.project_session(other)

        for environment in (standing["id"], foreign["id"], "no-such-session"):
            with patch.dict("os.environ", {"COUNTERFOIL_SESSION_ID": environment}):
                code, output, errors = self.invoke("new", str(self.project))
            self.assertEqual(code, 0, errors)
            created = json.loads(output)
            self.assertNotIn(created["id"], (standing["id"], foreign["id"]))
            self.assertEqual(created["project"], str(self.project))

        self.assertEqual(len(store.sessions()), 5)

    def test_new_refuses_a_project_with_an_interrupted_setup_migration_or_upgrade(self) -> None:
        for journal, expected in (
            (SETUP_PENDING, "Interrupted setup apply"),
            (RUNTIME_MIGRATION_PENDING, "Interrupted runtime migration"),
            (UPGRADE_PENDING, "Interrupted method upgrade"),
        ):
            with self.subTest(journal=journal):
                pending = self.project / journal
                pending.parent.mkdir(parents=True, exist_ok=True)
                pending.write_text("{}")
                try:
                    code, output, errors = self.invoke("new", str(self.project))
                finally:
                    pending.unlink()
                self.assertEqual((code, output), (1, ""))
                self.assertIn(expected, errors)
        self.assertEqual(Store(self.state).sessions(), [])

    def test_new_refuses_an_over_long_purpose_without_creating_a_session(self) -> None:
        code, output, errors = self.invoke("new", str(self.project), "--purpose", "x" * 4001)

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("Session purpose is too long", errors)
        self.assertEqual(Store(self.state).sessions(), [])

    def test_context_budget_binds_the_launch_environment_and_refuses_a_foreign_one(
        self,
    ) -> None:
        store = Store(self.state)
        matching = store.create(self.project, project_bound=True)
        other = self.root / "other"
        other.mkdir()
        initialize(other)
        mismatched = store.create(other, project_bound=True)
        budget = ("context", str(self.project), "--budget", "--json")

        with patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": matching["id"]}):
            code, output, errors = self.invoke(*budget)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["session"]["id"], matching["id"])

        with patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": mismatched["id"]}):
            code, output, errors = self.invoke(*budget)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), refusal_object("foreign-project"))
        self.assertIn("Session belongs to a different project", errors)
        self.assertIn("env -u COUNTERFOIL_SESSION_ID", errors)

    def test_session_start_cli_prints_retry_key_and_requires_exact_apply_digest(self) -> None:
        project = self.root / "managed"
        project.mkdir()

        def git(*argv: str) -> None:
            subprocess.run(["git", *argv], cwd=project, check=True, capture_output=True)

        git("init", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (project / "work").mkdir()
        (project / "work/item.json").write_text('{"title":"CLI work"}\n')
        owners = self.root / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "work"}},
                }
            )
        )
        initialize(project, owners=owners)
        manifest_path = project / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["work_session"] = {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {"id": "check", "argv": ["git", "status"], "timeout_seconds": 10}
            ],
        }
        manifest_path.write_text(json.dumps(manifest) + "\n")
        git("add", ".")
        git("commit", "-m", "base")

        code, output, errors = self.invoke(
            "session", "start", str(project), "--work", "file:work/item.json", "--json"
        )
        self.assertEqual(code, 0, errors)
        plan = json.loads(output)
        self.assertTrue(plan["ready"])
        self.assertTrue(plan["retry_key"])
        self.assertFalse(self.state.exists())

        code, output, errors = self.invoke(
            "session",
            "start",
            str(project),
            "--work",
            "file:work/item.json",
            "--apply",
            "--expected-digest",
            "0" * 64,
            "--retry-key",
            plan["retry_key"],
            "--json",
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("digest", errors)

        code, output, errors = self.invoke(
            "session",
            "start",
            str(project),
            "--work",
            "file:work/item.json",
            "--apply",
            "--expected-digest",
            plan["digest"],
            "--retry-key",
            plan["retry_key"],
            "--json",
        )
        self.assertEqual(code, 0, errors)
        receipt = json.loads(output)
        self.assertEqual(receipt["work_session_id"], plan["work_session_id"])
        self.assertEqual(receipt["plan_digest"], plan["digest"])

    def test_bootstrap_defaults_to_projects_under_home_and_adopts_the_result(self) -> None:
        home = self.root / "home"
        home.mkdir()
        from unittest.mock import patch

        with patch("pathlib.Path.home", return_value=home):
            code, output, errors = self.invoke("bootstrap", "first-project")

        self.assertEqual(code, 0, errors)
        created = json.loads(output)
        destination = home / "Projects" / "first-project"
        self.assertEqual(created["project"], str(destination))
        self.assertTrue((destination / ".counterfoil/project.json").is_file())
        self.assertEqual(
            created["manifest"]["project_id"], initialize(destination)["project_id"]
        )

    def test_bootstrap_uses_an_explicit_parent_and_refuses_an_existing_target(self) -> None:
        parent = self.root / "custom-parent"
        parent.mkdir()

        code, output, errors = self.invoke(
            "bootstrap", "fresh-project", "--parent", str(parent)
        )

        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["project"], str(parent / "fresh-project"))
        target = parent / "existing-project"
        target.mkdir()
        marker = target / "keep.txt"
        marker.write_text("preserve")

        code, output, errors = self.invoke(
            "bootstrap", "existing-project", "--parent", str(parent)
        )

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("already exists", errors)
        self.assertEqual(marker.read_text(), "preserve")
        self.assertFalse((target / ".counterfoil").exists())

    def test_bootstrap_refuses_a_target_swapped_to_a_symlink_after_creation(self) -> None:
        parent = self.root / "parent"
        parent.mkdir()
        target = parent / "swapped"
        outside = self.root / "outside"
        outside.mkdir()
        real_mkdir = Path.mkdir

        def swapped_mkdir(path: Path, *args: object, **kwargs: object) -> None:
            real_mkdir(path, *args, **kwargs)
            if path == target:
                path.rmdir()
                path.symlink_to(outside, target_is_directory=True)

        with patch.object(Path, "mkdir", swapped_mkdir):
            code, output, errors = self.invoke("bootstrap", "swapped", "--parent", str(parent))

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("symlink", errors)
        self.assertTrue(target.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])

    def test_concurrent_bootstrap_has_one_winner_and_preserves_one_adoption(self) -> None:
        from counterfoil_session.lifecycle import bootstrap_project

        parent = self.root / "parent"
        parent.mkdir()
        start = threading.Barrier(2)
        results: list[dict] = []
        errors: list[Exception] = []

        def bootstrap() -> None:
            start.wait()
            try:
                results.append(bootstrap_project("shared", parent))
            except ValueError as exc:
                errors.append(exc)

        first = threading.Thread(target=bootstrap)
        second = threading.Thread(target=bootstrap)
        first.start()
        second.start()
        first.join()
        second.join()

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIn("already exists", str(errors[0]))
        target = parent / "shared"
        self.assertTrue((target / ".counterfoil/project.json").is_file())
        self.assertEqual(results[0]["project"], str(target))

    def test_bootstrap_refuses_a_target_replaced_before_initialization(self) -> None:
        import counterfoil_session.lifecycle as lifecycle

        parent = self.root / "parent"
        parent.mkdir()
        target = parent / "replaced"
        moved = parent / "original-directory"
        outside = self.root / "outside"
        outside.mkdir()
        real_initialize = lifecycle.initialize

        def replace_before_initialize(
            path: Path, owners: Path | None = None, **kwargs: object
        ) -> dict:
            path.rename(moved)
            path.symlink_to(outside, target_is_directory=True)
            return real_initialize(path, owners, **kwargs)

        with patch.object(lifecycle, "initialize", side_effect=replace_before_initialize):
            with self.assertRaisesRegex(ValueError, "changed|identity"):
                lifecycle.bootstrap_project("replaced", parent)

        self.assertTrue(target.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list(moved.iterdir()), [])

    def test_context_json_inventories_exact_read_only_sources(self) -> None:
        configured = self.root / "context-project"
        configured.mkdir()
        local_context = configured / "decision.md"
        local_context.write_text("Use the dated conversion report as the baseline.\n")
        local_owners = configured / "owners.json"
        local_owners.write_text(
            json.dumps({"schema": "counterfoil-owners-v1", "context": ["decision.md"]})
        )
        manifest = initialize(configured, owners=local_owners)

        code, output, errors = self.invoke("context", str(configured), "--json")

        self.assertEqual(code, 0, errors)
        inventory = json.loads(output)
        self.assertEqual(inventory["project"], str(configured))
        self.assertEqual(inventory["method_revision"], 1)
        self.assertEqual(inventory["declared_context_status"], "declared")
        by_path = {source["path"]: source for source in inventory["sources"]}
        source = by_path[str(local_context)]
        self.assertEqual(source["role"], "declared context")
        self.assertEqual(source["availability"], "available")
        self.assertEqual(
            source["digest"], hashlib.sha256(local_context.read_bytes()).hexdigest()
        )
        self.assertEqual(source["modified_at"], local_context.stat().st_mtime_ns)
        self.assertTrue(source["declared_context"])
        self.assertEqual(inventory["manifest"]["project_id"], manifest["project_id"])

    def test_context_inventory_lists_root_cards_with_roles_and_unavailable_rows(self) -> None:
        (self.project / "CLAUDE.md").unlink()

        code, output, errors = self.invoke("context", str(self.project), "--json")

        self.assertEqual(code, 0, errors)
        by_path = {source["path"]: source for source in json.loads(output)["sources"]}
        self.assertEqual(
            by_path.get(str(self.project / "AGENTS.md"), {}).get("role"), "project entry card"
        )
        self.assertEqual(
            by_path.get(str(self.project / "CLAUDE.md"), {}).get("role"),
            "Claude provider discovery",
        )
        self.assertEqual(
            by_path.get(str(self.project / "GEMINI.md"), {}).get("role"),
            "Gemini provider discovery",
        )
        self.assertEqual(
            by_path.get(str(self.project / "CLAUDE.md"), {}).get("availability"), "unavailable"
        )
        self.assertIn(str(self.project / ".counterfoil/project.json"), by_path)
        self.assertIn(str(self.project / ".counterfoil/METHOD.md"), by_path)

    def test_context_inventory_pins_sizes_and_transport_without_additive_claims(self) -> None:
        code, output, errors = self.invoke("context", str(self.project), "--json")

        self.assertEqual(code, 0, errors)
        inventory = json.loads(output)
        for source in inventory["sources"]:
            path = Path(source["path"])
            expected_size = (
                path.stat().st_size if source["availability"] == "available" else None
            )
            self.assertEqual(source["size_bytes"], expected_size)
            self.assertIn(
                source["transport"],
                {"embedded", "represented", "provider-discovery", "not-available"},
            )
        by_path = {source["path"]: source for source in inventory["sources"]}
        self.assertEqual(
            by_path[str(self.project / "AGENTS.md")]["transport"], "provider-discovery"
        )
        self.assertEqual(
            by_path[str(self.project / ".counterfoil/project.json")]["transport"], "represented"
        )
        self.assertEqual(
            by_path[str(self.project / ".counterfoil/METHOD.md")]["transport"], "embedded"
        )

    def test_declared_root_card_has_embedded_and_provider_discovery_rows(self) -> None:
        configured = self.root / "declared-root-card"
        configured.mkdir()
        (configured / "AGENTS.md").write_text("# Existing root card\n")
        owners = self.root / "root-card-owners.json"
        owners.write_text(
            json.dumps({"schema": "counterfoil-owners-v1", "context": ["AGENTS.md"]})
        )
        initialize(configured, owners=owners)
        session = Store(self.state).create(configured, project_bound=True)

        code, output, errors = self.invoke(
            "context", str(configured), "--budget", "--session", session["id"], "--json"
        )

        self.assertEqual(code, 0, errors)
        report = json.loads(output)
        cards = [
            source
            for source in report["sources"]
            if source["path"] == str(configured / "AGENTS.md")
        ]
        self.assertEqual(
            [(source["declared_context"], source["transport"]) for source in cards],
            [(False, "provider-discovery"), (True, "embedded")],
        )

    def test_context_budget_requires_the_exact_matching_session(self) -> None:
        store = Store(self.state)
        matching = store.create(self.project, project_bound=True)
        other = self.root / "other"
        other.mkdir()
        initialize(other)
        mismatched = store.create(other, project_bound=True)

        code, output, errors = self.invoke("context", str(self.project), "--budget", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), refusal_object("explicit-session-required"))
        self.assertIn("requires an explicit session", errors)

        code, output, errors = self.invoke(
            "context", str(self.project), "--budget", "--session", mismatched["id"], "--json"
        )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), refusal_object("foreign-project"))
        self.assertIn("Session belongs to a different project", errors)

        code, output, errors = self.invoke(
            "context", str(self.project), "--budget", "--session", "no-such-session", "--json"
        )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), refusal_object("unknown-session"))
        self.assertIn("is not saved in", errors)

        code, output, errors = self.invoke(
            "context",
            str(self.project),
            "--budget",
            "--session",
            matching["id"],
            "--input-budget-tokens",
            "99999",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        report = json.loads(output)
        self.assertEqual(report["session"]["id"], matching["id"])
        self.assertEqual(report["prompt"]["allocation_status"], "within-estimate")
        self.assertNotIn("model_window", report)
        from counterfoil_session.launch import prompt_for

        preflight_marker = "00000000-0000-0000-0000-000000000000"
        session = store.for_launch(matching["id"])
        self.assertEqual(
            report["prompt"]["utf8_bytes"],
            len(prompt_for(session, preflight_marker).encode("utf-8")),
        )
        self.assertNotEqual(
            report["prompt"]["utf8_bytes"], len(prompt_for(session).encode("utf-8"))
        )

    def test_context_inventory_refuses_method_update_between_metadata_and_sources(self) -> None:
        import counterfoil_session.lifecycle as lifecycle

        before = project_context(self.project)
        method_path = self.project / ".counterfoil/method.json"
        before_bytes = method_path.read_bytes()
        updated = False

        def revise_after_metadata(project: Path) -> dict:
            nonlocal updated
            current = project_context(project)
            if not updated:
                revise_method(
                    project,
                    1,
                    dict(current["method"], WS00="Inspect the new dated source."),
                    "Concurrent update during inventory",
                )
                updated = True
            return current

        with patch.object(lifecycle, "project_context", side_effect=revise_after_metadata):
            with self.assertRaisesRegex(ValueError, "changed.*reload|changed.*refresh"):
                lifecycle.context_inventory(self.project)

        self.assertTrue(updated)
        self.assertNotEqual(method_path.read_bytes(), before_bytes)
        inventory = lifecycle.context_inventory(self.project)
        self.assertEqual(inventory["method_revision"], 2)
        self.assertNotEqual(inventory["method_digest"], before["method_digest"])
        method_source = next(
            source for source in inventory["sources"] if source["path"] == str(method_path)
        )
        self.assertEqual(
            method_source["digest"], hashlib.sha256(method_path.read_bytes()).hexdigest()
        )

    def test_context_source_refuses_a_symlink_without_hashing_its_target(self) -> None:
        from counterfoil_session.lifecycle import _source

        target = self.root / "target.md"
        target.write_text("target bytes must not become inventory evidence\n")
        source_path = self.root / "linked.md"
        source_path.symlink_to(target)

        source = _source(source_path, "declared context", declared_context=True)

        self.assertEqual(source["availability"], "refused")
        self.assertIsNone(source["digest"])
        self.assertIsNone(source["modified_at"])
        self.assertIsNone(source["size_bytes"])
        self.assertTrue(source["declared_context"])

    def test_context_source_refuses_a_descriptor_changed_during_read(self) -> None:
        import counterfoil_session.lifecycle as lifecycle

        source_path = self.root / "source.md"
        source_path.write_text("original evidence\n")
        real_open = lifecycle.os.open
        real_read = lifecycle.os.read
        source_fds: set[int] = set()
        swapped = False

        def track_open(path: str | Path, *args: object, **kwargs: object) -> int:
            fd = real_open(path, *args, **kwargs)
            if Path(path) == source_path:
                source_fds.add(fd)
            return fd

        def swap_after_read(fd: int, size: int) -> bytes:
            nonlocal swapped
            data = real_read(fd, size)
            if fd in source_fds and not swapped:
                source_path.write_text("replacement bytes are different\n")
                swapped = True
            return data

        with (
            patch.object(lifecycle.os, "open", side_effect=track_open),
            patch.object(lifecycle.os, "read", side_effect=swap_after_read),
        ):
            source = lifecycle._source(source_path, "declared context", declared_context=True)

        self.assertTrue(swapped)
        self.assertEqual(source["availability"], "refused")
        self.assertIsNone(source["digest"])
        self.assertIsNone(source["modified_at"])
        self.assertIsNone(source["size_bytes"])

    def test_store_retries_a_session_id_collision_without_replacing_existing_bytes(
        self,
    ) -> None:
        fixed = type("FixedUuid", (), {"hex": "a" * 32})()
        replacement = type("ReplacementUuid", (), {"hex": "b" * 32})()
        with patch(
            "counterfoil_session.store.uuid.uuid4", side_effect=[fixed, fixed, replacement]
        ):
            existing = Store(self.state).create(self.project, "first")
            path = Store(self.state).directory(existing["id"]) / "session.json"
            before = path.read_bytes()
            created = Store(self.state).create(self.project, "second")

        self.assertNotEqual(created["id"], existing["id"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(Store(self.state).read(created["id"])["purpose"], "second")

    def test_store_refuses_a_symlinked_sessions_root_without_writing_through_it(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        self.state.mkdir()
        (self.state / "sessions").symlink_to(outside, target_is_directory=True)

        with self.assertRaisesRegex((ValueError, OSError), "sessions"):
            Store(self.state).create(self.project, "must not escape")

        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
