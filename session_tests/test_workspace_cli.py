"""Versioned workspace CLI delegates to selected shared services without fallback."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from counterfoil_session.cli import main
from counterfoil_session.project import initialize
from counterfoil_session.store import Store


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=repository, check=True, capture_output=True, timeout=10
    )


class WorkspaceCliTests(unittest.TestCase):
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
        (self.repository / "work").mkdir()
        (self.repository / "work/item.json").write_text('{"title":"Work"}\n')
        (self.repository / "context").mkdir()
        self.source = self.repository / "context/guide.md"
        self.source.write_text("private launch context\n")
        owners = self.root / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "work"}},
                }
            )
        )
        manifest = initialize(self.repository, owners=owners)
        self.project_id = manifest["project_id"]
        declaration = self.repository / ".counterfoil/project.json"
        manifest["work_session"] = {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {"id": "check", "argv": ["git", "status"], "timeout_seconds": 10}
            ],
        }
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
                    }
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
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".")
        _git(self.repository, "commit", "-m", "base")

    def invoke(self, *arguments: str) -> tuple[int, dict, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["--state-dir", str(self.state), *arguments])
        return (
            code,
            json.loads(output.getvalue()) if output.getvalue() else {},
            errors.getvalue(),
        )

    def test_workspace_status_is_versioned_read_only_and_keeps_unknown_health(self) -> None:
        before = {
            str(path.relative_to(self.repository)): path.read_bytes()
            for path in self.repository.rglob("*")
            if path.is_file()
        }
        code, body, errors = self.invoke(
            "workspace", "status", "--entry", str(self.repository), "--json"
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(body["schema"], "counterfoil-workspace-view-v1")
        row = body["result"]["repositories"][0]["projects"][0]
        self.assertEqual(row["key"]["project_id"], self.project_id)
        self.assertEqual(row["provider_health"], "unknown")
        self.assertEqual(row["external_health"], "unknown")
        self.assertFalse(self.state.exists())
        self.assertEqual(
            {
                str(path.relative_to(self.repository)): path.read_bytes()
                for path in self.repository.rglob("*")
                if path.is_file()
            },
            before,
        )

    def test_repository_register_requires_exact_digest_and_retry_key(self) -> None:
        other = self.root / "other"
        other.mkdir()
        _git(other, "init", "-b", "main")
        initialize(other)
        code, preview, errors = self.invoke(
            "workspace", "repository", "register", str(other), "--json"
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(preview["schema"], "counterfoil-workspace-registry-plan-v1")
        self.assertFalse(self.state.exists())
        code, error, _ = self.invoke(
            "workspace", "repository", "register", str(other), "--apply", "--json"
        )
        self.assertEqual((code, error["error"]), (1, "confirmation-required"))
        code, error, _ = self.invoke(
            "workspace",
            "repository",
            "register",
            str(other),
            "--apply",
            "--expected-digest",
            "0" * 64,
            "--retry-key",
            "register-other",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "stale-plan"))
        code, receipt, errors = self.invoke(
            "workspace",
            "repository",
            "register",
            str(other),
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            "register-other",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(receipt["result"]["repository_path"], str(other))
        code, retried, errors = self.invoke(
            "workspace",
            "repository",
            "register",
            str(other),
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            "register-other",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(retried, receipt)
        code, removal, errors = self.invoke(
            "workspace", "repository", "remove", str(other), "--json"
        )
        self.assertEqual(code, 0, errors)
        code, removed, errors = self.invoke(
            "workspace",
            "repository",
            "remove",
            str(other),
            "--apply",
            "--expected-digest",
            removal["result"]["digest"],
            "--retry-key",
            "remove-other",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(removed["result"]["action"], "remove")

    def test_project_create_previews_before_confirmed_apply(self) -> None:
        code, preview, errors = self.invoke(
            "project",
            "create",
            "--repository",
            str(self.repository),
            "--name",
            "Holiday",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(preview["schema"], "counterfoil-project-create-plan-v1")
        plan = preview["result"]
        self.assertEqual(plan["slug"], "holiday")
        self.assertEqual(
            json.loads(plan["files"]["project.json"])["project_id"], plan["project_id"]
        )
        self.assertFalse((self.repository / ".counterfoil/projects/holiday").exists())
        code, error, _ = self.invoke(
            "project",
            "create",
            "--repository",
            str(self.repository),
            "--name",
            "Holiday",
            "--apply",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "confirmation-required"))
        self.assertFalse((self.repository / ".counterfoil/projects/holiday").exists())
        code, error, _ = self.invoke(
            "project",
            "create",
            "--repository",
            str(self.repository),
            "--name",
            "Holiday",
            "--project-id",
            plan["project_id"],
            "--retry-key",
            plan["retry_key"],
            "--expected-digest",
            "0" * 64,
            "--apply",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "stale-plan"))
        self.assertFalse((self.repository / ".counterfoil/projects/holiday").exists())
        code, receipt, errors = self.invoke(
            "project",
            "create",
            "--repository",
            str(self.repository),
            "--name",
            "Holiday",
            "--project-id",
            plan["project_id"],
            "--retry-key",
            plan["retry_key"],
            "--expected-digest",
            plan["digest"],
            "--apply",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(receipt["result"]["integration_status"], "pending-integration")
        self.assertTrue(
            (self.repository / ".counterfoil/projects/holiday/project.json").is_file()
        )

    def test_project_and_loadout_reads_preserve_exact_selection_and_redact_source(self) -> None:
        code, projects, errors = self.invoke(
            "project", "list", "--repository", str(self.repository), "--json"
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(projects["result"]["projects"][0]["project_id"], self.project_id)
        code, listing, errors = self.invoke(
            "loadout",
            "list",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(listing["result"]["default_loadout_id"], "default")
        code, shown, errors = self.invoke(
            "loadout",
            "show",
            "default",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(shown["result"]["project_id"], self.project_id)
        self.assertNotIn("private launch context", json.dumps(shown))
        code, error, _ = self.invoke(
            "loadout", "show", "missing", "--repository", str(self.repository), "--json"
        )
        self.assertEqual((code, error["error"]), (1, "loadout-not-found"))

    def test_session_new_requires_work_and_provider_without_fallback(self) -> None:
        common = (
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
        )
        code, error, _ = self.invoke(*common, "--json")
        self.assertEqual(
            (code, error["schema"], error["error"]),
            (1, "counterfoil-cli-error-v1", "work-required"),
        )
        code, error, _ = self.invoke(*common, "--work", "file:work/item.json", "--json")
        self.assertEqual((code, error["error"]), (1, "provider-required"))
        self.assertFalse(self.state.exists())
        self.assertEqual(Store(self.state).sessions(), [])
        code, error, _ = self.invoke(
            *common, "--work", "file:work/item.json", "--provider", "missing", "--json"
        )
        self.assertEqual((code, error["error"]), (1, "provider-not-found"))
        self.assertFalse(self.state.exists())
        code, error, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            "missing-project",
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "project-not-found"))

    def test_human_workspace_output_keeps_unknown_labels(self) -> None:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(
                [
                    "--state-dir",
                    str(self.state),
                    "workspace",
                    "status",
                    "--entry",
                    str(self.repository),
                ]
            )
        self.assertEqual(code, 0, errors.getvalue())
        self.assertIn("provider_health", output.getvalue())
        self.assertIn("unknown", output.getvalue())

    def test_session_new_preview_binds_selected_identity_and_rejects_other_replica(
        self,
    ) -> None:
        code, preview, errors = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(preview["result"]["start"]["project_id"], self.project_id)
        self.assertEqual(preview["result"]["resolution"]["loadout_id"], "default")
        code, error, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--replica-id",
            "wrong-replica",
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "project-replica-stale"))
        self.assertFalse(self.state.exists())
        code, error, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--work-session-id",
            preview["result"]["work_session_id"],
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "invalid-request"))

    def test_session_new_apply_uses_managed_launch_service(self) -> None:
        arguments = (
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
        )
        code, preview, errors = self.invoke(*arguments, "--json")
        self.assertEqual(code, 0, errors)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            code, receipt, errors = self.invoke(
                *arguments,
                "--apply",
                "--expected-digest",
                preview["result"]["digest"],
                "--retry-key",
                preview["result"]["retry_key"],
                "--json",
            )
        self.assertEqual(code, 0, errors)
        self.assertEqual(receipt["schema"], "counterfoil-managed-session-receipt-v1")
        self.assertEqual(receipt["result"]["project_id"], self.project_id)
        saved = Store(self.state).read(receipt["result"]["saved_session_id"])
        self.assertEqual(saved["managed_launch"]["work_ref"], "file:work/item.json")
        code, retried, errors = self.invoke(
            *arguments,
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(retried, receipt)
        self.source.write_text("changed source after successful launch\n")
        code, retried, errors = self.invoke(
            *arguments,
            "--work-session-id",
            preview["result"]["work_session_id"],
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(retried, receipt)
        code, error, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--work",
            "file:work/other.json",
            "--provider",
            "codex",
            "--work-session-id",
            preview["result"]["work_session_id"],
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "stale-plan"))

    def test_exact_retry_rejects_replaced_source_checkout_before_old_receipt(self) -> None:
        arguments = (
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
        )
        code, preview, errors = self.invoke(*arguments, "--json")
        self.assertEqual(code, 0, errors)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            code, receipt, errors = self.invoke(
                *arguments,
                "--apply",
                "--expected-digest",
                preview["result"]["digest"],
                "--retry-key",
                preview["result"]["retry_key"],
                "--json",
            )
        self.assertEqual(code, 0, errors)
        original = self.root / "original-checkout"
        self.repository.rename(original)
        shutil.copytree(original, self.repository)
        before = Store(self.state).read(receipt["result"]["saved_session_id"])
        code, error, errors = self.invoke(
            *arguments,
            "--work-session-id",
            preview["result"]["work_session_id"],
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual(errors, "")
        self.assertEqual(
            (code, error["schema"], error["error"]),
            (1, "counterfoil-cli-error-v1", "stale-plan"),
        )
        self.assertEqual(Store(self.state).read(receipt["result"]["saved_session_id"]), before)

    def test_exact_retry_rejects_replaced_target_replica_before_old_receipt(self) -> None:
        arguments = (
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
        )
        code, preview, errors = self.invoke(*arguments, "--json")
        self.assertEqual(code, 0, errors)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            code, receipt, errors = self.invoke(
                *arguments,
                "--apply",
                "--expected-digest",
                preview["result"]["digest"],
                "--retry-key",
                preview["result"]["retry_key"],
                "--json",
            )
        self.assertEqual(code, 0, errors)
        target = Path(preview["result"]["start"]["worktree_path"])
        replica = target / ".counterfoil/state/replica.json"
        payload = json.loads(replica.read_text())
        payload["replica_id"] = "00000000-0000-4000-8000-000000000099"
        replica.write_text(json.dumps(payload) + "\n")
        code, error, errors = self.invoke(
            *arguments,
            "--work-session-id",
            preview["result"]["work_session_id"],
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual(errors, "")
        self.assertEqual(
            (code, error["schema"], error["error"]),
            (1, "counterfoil-cli-error-v1", "stale-plan"),
        )
        self.assertEqual(
            Store(self.state).read(receipt["result"]["saved_session_id"])["id"],
            receipt["result"]["saved_session_id"],
        )

    def test_exact_retry_rejects_replaced_target_checkout_inode(self) -> None:
        arguments = (
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
        )
        code, preview, errors = self.invoke(*arguments, "--json")
        self.assertEqual(code, 0, errors)
        with patch(
            "counterfoil_session.session_orchestration._spawn_provider",
            return_value=SimpleNamespace(pid=os.getpid()),
        ):
            code, receipt, errors = self.invoke(
                *arguments,
                "--apply",
                "--expected-digest",
                preview["result"]["digest"],
                "--retry-key",
                preview["result"]["retry_key"],
                "--json",
            )
        self.assertEqual(code, 0, errors)
        target = Path(preview["result"]["start"]["worktree_path"])
        original = self.root / "former-target"
        target.rename(original)
        shutil.copytree(original, target)
        before = Store(self.state).read(receipt["result"]["saved_session_id"])
        code, error, errors = self.invoke(
            *arguments,
            "--work-session-id",
            preview["result"]["work_session_id"],
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual(errors, "")
        self.assertEqual(
            (code, error["schema"], error["error"]),
            (1, "counterfoil-cli-error-v1", "stale-plan"),
        )
        self.assertEqual(Store(self.state).read(receipt["result"]["saved_session_id"]), before)

    def test_new_uses_default_only_and_custom_accepts_saved_loadout(self) -> None:
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["loadouts"]["alternate"] = {
            "display_name": "Alternate",
            "purpose": "Saved alternative",
            "revision": 1,
            "package_ids": ["core"],
            "requested_skill_ids": [],
        }
        declaration.write_text(json.dumps(manifest) + "\n")
        _git(self.repository, "add", ".counterfoil/project.json")
        _git(self.repository, "commit", "-m", "alternate loadout")
        common = (
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        code, default, errors = self.invoke("session", "new", *common)
        self.assertEqual(code, 0, errors)
        self.assertEqual(default["result"]["resolution"]["loadout_id"], "default")
        code, error, _ = self.invoke("session", "new", "--loadout", "alternate", *common)
        self.assertEqual(
            (code, error["schema"], error["error"]),
            (2, "counterfoil-cli-error-v1", "invalid-arguments"),
        )
        code, selected, errors = self.invoke(
            "session", "custom", "--loadout", "alternate", *common
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(selected["result"]["resolution"]["loadout_id"], "alternate")
        code, error, _ = self.invoke(
            "session", "custom", "--loadout", "alternate", "--package", "core", *common
        )
        self.assertEqual(
            (code, error["schema"], error["error"]),
            (1, "counterfoil-cli-error-v1", "invalid-request"),
        )
        self.assertFalse(self.state.exists())

    def test_malformed_valid_json_intent_returns_typed_error_without_write(self) -> None:
        arguments = (
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
        )
        code, preview, errors = self.invoke(*arguments, "--json")
        self.assertEqual(code, 0, errors)
        intent = self.state / "managed-launch" / f"{preview['result']['work_session_id']}.json"
        intent.parent.mkdir(parents=True, mode=0o700)
        for malformed in ("[]", "{}"):
            with self.subTest(malformed=malformed):
                intent.write_text(malformed)
                intent.chmod(0o600)
                before = intent.read_bytes()
                code, error, errors = self.invoke(
                    *arguments,
                    "--work-session-id",
                    preview["result"]["work_session_id"],
                    "--apply",
                    "--expected-digest",
                    preview["result"]["digest"],
                    "--retry-key",
                    preview["result"]["retry_key"],
                    "--json",
                )
                self.assertEqual(errors, "")
                self.assertEqual(
                    (code, error["schema"], error["error"]),
                    (1, "counterfoil-cli-error-v1", "invalid-request"),
                )
                self.assertEqual(intent.read_bytes(), before)
                self.assertEqual(Store(self.state).sessions(), [])

    def test_session_new_refuses_runtime_v2_before_partial_start(self) -> None:
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["runtime_contract"] = {
            "schema": "counterfoil-runtime-v2",
            "record_schema": 2,
            "replica_id": "00000000-0000-4000-8000-000000000000",
            "runtime_id": "runtime:00000000-0000-4000-8000-000000000000",
            "database": ".counterfoil/state/runtime-v2.db",
            "legacy_database": manifest["database"],
        }
        declaration.write_text(json.dumps(manifest) + "\n")
        code, error, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "runtime-v2-worktree-unsupported"))
        self.assertFalse(self.state.exists())

    def test_session_new_refuses_pending_internal_project(self) -> None:
        _, preview, _ = self.invoke(
            "project",
            "create",
            "--repository",
            str(self.repository),
            "--name",
            "Holiday",
            "--json",
        )
        plan = preview["result"]
        code, _, errors = self.invoke(
            "project",
            "create",
            "--repository",
            str(self.repository),
            "--name",
            "Holiday",
            "--project-id",
            plan["project_id"],
            "--retry-key",
            plan["retry_key"],
            "--expected-digest",
            plan["digest"],
            "--apply",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        code, error, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--project-id",
            plan["project_id"],
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "project-not-integrated"))
        self.assertEqual(Store(self.state).sessions(), [])

    def test_session_new_unready_preview_returns_nonzero_with_findings(self) -> None:
        declaration = self.repository / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["display_name"] = "Changed but not committed"
        declaration.write_text(json.dumps(manifest) + "\n")
        code, preview, _ = self.invoke(
            "session",
            "new",
            "--repository",
            str(self.repository),
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--json",
        )
        self.assertEqual(preview["schema"], "counterfoil-managed-session-plan-v1")
        self.assertFalse(preview["result"]["ready"])
        self.assertIn("uncommitted-work-session-policy", preview["result"]["start"]["findings"])
        self.assertEqual(code, 1)

    def test_loadout_save_requires_strict_request_and_exact_confirmation(self) -> None:
        request = self.root / "loadout.json"
        body = {
            "schema": "counterfoil-loadout-save-request-v1",
            "definition": {
                "loadout_id": "alternate",
                "display_name": "Alternate",
                "purpose": "Alternative context",
                "revision": 1,
                "package_ids": ["core"],
                "requested_skill_ids": [],
            },
            "packages": {},
        }
        request.write_text(json.dumps(body))
        arguments = (
            "loadout",
            "save",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--file",
            str(request),
            "--expected-revision",
            "0",
            "--retry-key",
            "save-alternate",
        )
        before = (self.repository / ".counterfoil/project.json").read_bytes()
        code, preview, errors = self.invoke(*arguments, "--json")
        self.assertEqual(code, 0, errors)
        self.assertEqual(preview["schema"], "counterfoil-loadout-save-plan-v1")
        self.assertEqual((self.repository / ".counterfoil/project.json").read_bytes(), before)
        code, error, _ = self.invoke(*arguments, "--apply", "--json")
        self.assertEqual((code, error["error"]), (1, "confirmation-required"))
        code, receipt, errors = self.invoke(
            *arguments, "--apply", "--expected-digest", preview["result"]["digest"], "--json"
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(receipt["result"]["loadout_id"], "alternate")
        plan_file = self.root / "saved-preview.json"
        plan_file.write_text(json.dumps(preview))
        code, retried, errors = self.invoke(
            "loadout",
            "save",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--plan-file",
            str(plan_file),
            "--retry-key",
            "save-alternate",
            "--apply",
            "--expected-digest",
            preview["result"]["digest"],
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(retried, receipt)
        body["extra"] = True
        request.write_text(json.dumps(body))
        code, error, _ = self.invoke(*arguments, "--json")
        self.assertEqual((code, error["error"]), (1, "invalid-save-request"))

    def test_malformed_new_command_with_json_has_typed_error(self) -> None:
        code, error, errors = self.invoke("project", "list", "--bogus", "--json")
        self.assertEqual(code, 2, errors)
        self.assertEqual(
            error, {"schema": "counterfoil-cli-error-v1", "error": "invalid-arguments"}
        )
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main([f"--state-dir={self.state}", "project", "list", "--bogus", "--json"])
        self.assertEqual(code, 2, errors.getvalue())
        self.assertEqual(json.loads(output.getvalue()), error)

    def test_session_custom_pins_adhoc_selection_without_saving_it(self) -> None:
        before = (self.repository / ".counterfoil/project.json").read_bytes()
        code, preview, errors = self.invoke(
            "session",
            "custom",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--package",
            "core",
            "--json",
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(preview["schema"], "counterfoil-managed-session-plan-v1")
        self.assertIsNone(preview["result"]["resolution"]["loadout_id"])
        self.assertNotIn("private launch context", json.dumps(preview))
        self.assertEqual((self.repository / ".counterfoil/project.json").read_bytes(), before)
        code, error, _ = self.invoke(
            "session",
            "custom",
            "--repository",
            str(self.repository),
            "--project-id",
            self.project_id,
            "--work",
            "file:work/item.json",
            "--provider",
            "codex",
            "--package",
            "core",
            "--apply",
            "--expected-digest",
            "0" * 64,
            "--retry-key",
            preview["result"]["retry_key"],
            "--json",
        )
        self.assertEqual((code, error["error"]), (1, "stale-plan"))
        self.assertFalse(self.state.exists())

    def test_existing_session_start_and_exact_resume_keep_legacy_contract(self) -> None:
        code, legacy, errors = self.invoke(
            "session", "start", str(self.repository), "--work", "file:work/item.json", "--json"
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(legacy["schema"], "counterfoil-work-session-start-plan-v1")
        self.assertFalse(self.state.exists())
        session = Store(self.state).create(self.repository, "legacy")
        with patch("counterfoil_session.cli.shell", return_value=27) as shell:
            code, _, _ = self.invoke("resume", session["id"])
        self.assertEqual(code, 27)
        shell.assert_called_once()
        self.assertEqual(shell.call_args.args[1], session["id"])
