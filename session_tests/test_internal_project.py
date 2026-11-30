from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from counterfoil_session.project import (
    initialize,
    load_project,
    main_project_ref,
    primitive_store_for,
    project_identity,
)
from counterfoil_session.project import (
    load_project_ref as project_load_ref,
)
from counterfoil_session.project_scope import (
    list_project_refs,
    load_project_ref,
    resolve_project,
)
from counterfoil_session.replica import initialize_project_replica


def snapshot_tree(root: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


class InternalProjectResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repository)], check=True)
        self.main_manifest = initialize(self.repository)
        for slug in ("alpha", "beta"):
            (self.repository / "content" / slug).mkdir(parents=True)
            self._write_internal(slug, f"project-{slug}")

    def _write_internal(
        self,
        slug: str,
        project_id: str,
        *,
        content_scope: list[str] | None = None,
    ) -> Path:
        directory = self.repository / ".counterfoil" / "projects" / slug
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "METHOD.md").write_text(f"# {slug} method\n")
        (directory / "method.json").write_text('{"revision": 1}\n')
        declaration = directory / "project.json"
        declaration.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-internal-project-v1",
                    "project_id": project_id,
                    "slug": slug,
                    "display_name": slug.title(),
                    "content_scope": content_scope or [f"content/{slug}"],
                    "method_file": f".counterfoil/projects/{slug}/method.json",
                    "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                    "bindings": {},
                    "context_packages": {},
                    "loadouts": {},
                    "default_loadout_id": None,
                }
            )
        )
        return declaration

    def _change(self, folder: str, **changes: object) -> None:
        path = self.repository / ".counterfoil" / "projects" / folder / "project.json"
        payload = json.loads(path.read_text())
        payload.update(changes)
        path.write_text(json.dumps(payload))

    def _resolve_bounded(self, project_id: str) -> subprocess.CompletedProcess[str]:
        script = (
            "import sys; from pathlib import Path; "
            "from counterfoil_session.project_scope import resolve_project; "
            "resolve_project(Path(sys.argv[1]), sys.argv[2])"
        )
        return subprocess.run(
            [sys.executable, "-c", script, str(self.repository), project_id],
            capture_output=True,
            text=True,
            timeout=3,
        )

    def test_lists_main_then_sorted_internal_refs_without_writing(self) -> None:
        before = snapshot_tree(self.repository)
        refs = list_project_refs(self.repository)
        self.assertEqual([ref.kind for ref in refs], ["main", "internal", "internal"])
        self.assertEqual(
            [ref.project_id for ref in refs],
            [self.main_manifest["project_id"], "project-alpha", "project-beta"],
        )
        self.assertEqual(refs[0].method_path, self.repository / ".counterfoil/METHOD.md")
        self.assertEqual(refs[1].content_scope, ("content/alpha",))
        self.assertEqual(snapshot_tree(self.repository), before)
        with self.assertRaises(FrozenInstanceError):
            refs[1].project_id = "replacement"

    def test_resolve_internal_project_without_creating_state(self) -> None:
        before = snapshot_tree(self.repository)
        ref = resolve_project(self.repository, "project-alpha")
        self.assertEqual(ref.kind, "internal")
        self.assertEqual(ref.repository, self.repository.resolve())
        self.assertEqual(
            ref.declaration_path,
            self.repository / ".counterfoil/projects/alpha/project.json",
        )
        self.assertEqual(
            ref.private_state_root,
            self.repository / ".counterfoil/state/projects/project-alpha",
        )
        self.assertIsNone(ref.replica_id)
        with self.assertRaisesRegex(ValueError, "replica-required"):
            ref.require_replica()
        self.assertEqual(snapshot_tree(self.repository), before)

    def test_internal_directory_is_not_a_repository_root(self) -> None:
        with self.assertRaisesRegex(ValueError, "repository-root-required"):
            resolve_project(self.repository / ".counterfoil/projects/alpha")
        with self.assertRaisesRegex(ValueError, "repository-root-required"):
            list_project_refs(self.repository / "content/alpha")

    def test_main_wrappers_keep_legacy_manifest_and_identity(self) -> None:
        main_ref = resolve_project(self.repository)
        self.assertEqual(main_project_ref(self.repository), main_ref)
        self.assertEqual(main_ref.project_id, self.main_manifest["project_id"])
        self.assertEqual(load_project(self.repository), self.main_manifest)
        self.assertEqual(load_project_ref(main_ref), self.main_manifest)
        self.assertEqual(project_load_ref(main_ref), self.main_manifest)
        self.assertEqual(project_identity(self.repository), main_ref.project_id)
        self.assertEqual(
            load_project_ref(resolve_project(self.repository, "project-beta"))["display_name"],
            "Beta",
        )

    def test_main_ref_rejects_changed_replica_before_private_store_access(self) -> None:
        original = initialize_project_replica(
            main_project_ref(self.repository), "00000000-0000-4000-8000-000000000001"
        )
        identity_path = original.private_state_root / "replica.json"
        identity = json.loads(identity_path.read_text())
        identity["replica_id"] = "00000000-0000-4000-8000-000000000002"
        identity_path.write_text(json.dumps(identity))
        self.assertEqual(
            main_project_ref(self.repository).require_replica(),
            "00000000-0000-4000-8000-000000000002",
        )
        with self.assertRaisesRegex(ValueError, "project-ref-stale"):
            primitive_store_for(original)

    def test_explicit_state_root_keeps_scoped_loader_bound_to_it(self) -> None:
        external_state = self.root / "private-state"
        ref = resolve_project(self.repository, "project-alpha", state_root=external_state)
        self.assertEqual(ref.private_state_root, external_state / "projects/project-alpha")
        self.assertEqual(load_project_ref(ref)["project_id"], "project-alpha")
        self.assertFalse(external_state.exists())

    def test_explicit_state_root_rejects_symlinked_ancestor(self) -> None:
        external = self.root / "external"
        external.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            resolve_project(
                self.repository,
                "project-alpha",
                state_root=alias / "state",
            )

    def test_resolver_scans_only_direct_project_children(self) -> None:
        nested = self.repository / ".counterfoil/projects/alpha/nested"
        nested.mkdir()
        (nested / "project.json").write_text('{"project_id": "not-a-project"}')
        self.assertEqual(len(list_project_refs(self.repository)), 3)

    def test_duplicate_project_ids_are_rejected(self) -> None:
        self._change("beta", project_id="project-alpha")
        with self.assertRaisesRegex(ValueError, "duplicate-project-id"):
            list_project_refs(self.repository)
        self._change("beta", project_id=self.main_manifest["project_id"])
        with self.assertRaisesRegex(ValueError, "duplicate-project-id"):
            list_project_refs(self.repository)

    def test_case_alias_project_ids_cannot_share_private_state_root(self) -> None:
        self._change("beta", project_id="project-ALPHA")
        with self.assertRaisesRegex(ValueError, "private-state-path-collision"):
            list_project_refs(self.repository)

    def test_duplicate_or_mismatched_slugs_are_rejected(self) -> None:
        self._change("beta", slug="alpha")
        with self.assertRaisesRegex(ValueError, "slug"):
            list_project_refs(self.repository)

    def test_unknown_keys_and_invalid_ids_are_rejected(self) -> None:
        self._change("alpha", work_session={})
        with self.assertRaisesRegex(ValueError, "unknown|field"):
            list_project_refs(self.repository)
        path = self.repository / ".counterfoil/projects/alpha/project.json"
        payload = json.loads(path.read_text())
        payload.pop("work_session")
        path.write_text(json.dumps(payload))
        self._change("alpha", project_id="../outside")
        with self.assertRaisesRegex(ValueError, "project identity"):
            list_project_refs(self.repository)

    def test_unsafe_or_overlapping_content_scopes_are_rejected(self) -> None:
        for scope in ("../outside", "/tmp", ".counterfoil", ".git", "content/missing"):
            with self.subTest(scope=scope):
                self._change("alpha", content_scope=[scope])
                with self.assertRaises(ValueError):
                    list_project_refs(self.repository)
        self._change("alpha", content_scope=["content"])
        with self.assertRaisesRegex(ValueError, "overlap"):
            list_project_refs(self.repository)

    def test_unhashable_owner_kind_has_schema_error(self) -> None:
        for kind in ([], {}):
            with self.subTest(kind=kind):
                self._change(
                    "alpha", bindings={"work": {"kind": kind, "path": "content/alpha"}}
                )
                with self.assertRaisesRegex(ValueError, "owner binding"):
                    list_project_refs(self.repository)

    def test_case_alias_reserved_scopes_are_rejected(self) -> None:
        for relative in (".COUNTERFOIL", ".GIT"):
            with self.subTest(relative=relative):
                path = self.repository / relative
                if not path.exists():
                    path.mkdir()
                self._change("alpha", content_scope=[relative])
                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    list_project_refs(self.repository)

    def test_case_alias_content_scopes_cannot_overlap(self) -> None:
        alias = self.repository / "content/ALPHA"
        if not alias.exists():
            alias.mkdir()
        self._change("beta", content_scope=["content/ALPHA"])
        with self.assertRaisesRegex(ValueError, "overlap"):
            list_project_refs(self.repository)

    def test_overlapping_scopes_within_one_internal_project_are_rejected(self) -> None:
        (self.repository / "content/alpha/nested").mkdir()
        self._change("alpha", content_scope=["content/alpha", "content/alpha/nested"])
        with self.assertRaisesRegex(ValueError, "overlap"):
            list_project_refs(self.repository)

    def test_symlinked_scope_declaration_and_method_are_rejected(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "METHOD.md").write_text("other project")
        scope = self.repository / "content/alpha/link"
        scope.symlink_to(outside, target_is_directory=True)
        self._change("alpha", content_scope=["content/alpha/link"])
        with self.assertRaisesRegex(ValueError, "Symlink"):
            list_project_refs(self.repository)
        self._change("alpha", content_scope=["content/alpha"])

        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        saved = declaration.read_bytes()
        declaration.unlink()
        (outside / "project.json").write_bytes(saved)
        declaration.symlink_to(outside / "project.json")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            list_project_refs(self.repository)
        declaration.unlink()
        declaration.write_bytes(saved)

        method = self.repository / ".counterfoil/projects/alpha/METHOD.md"
        method.unlink()
        method.symlink_to(outside / "METHOD.md")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            list_project_refs(self.repository)

    def test_separate_checkout_replicas_keep_distinct_private_roots(self) -> None:
        second = self.root / "second-repository"
        shutil.copytree(self.repository, second, ignore=shutil.ignore_patterns("state"))
        first_ref = resolve_project(self.repository, "project-alpha")
        second_ref = resolve_project(second, "project-alpha")
        self.assertEqual(first_ref.project_id, second_ref.project_id)
        self.assertNotEqual(first_ref.private_state_root, second_ref.private_state_root)
        for root, replica in (
            (self.repository, "00000000-0000-4000-8000-000000000001"),
            (second, "00000000-0000-4000-8000-000000000002"),
        ):
            state = root / ".counterfoil/state/projects/project-alpha"
            state.mkdir(parents=True)
            metadata = root.stat()
            identity = state / "replica.json"
            identity.write_text(
                json.dumps(
                    {
                        "schema": "counterfoil-replica-v1",
                        "project_id": "project-alpha",
                        "replica_id": replica,
                        "directory": {"device": metadata.st_dev, "inode": metadata.st_ino},
                    }
                )
            )
            os.chmod(identity, stat.S_IRUSR | stat.S_IWUSR)
        self.assertEqual(
            resolve_project(self.repository, "project-alpha").require_replica(),
            "00000000-0000-4000-8000-000000000001",
        )
        self.assertEqual(
            resolve_project(second, "project-alpha").require_replica(),
            "00000000-0000-4000-8000-000000000002",
        )

    def test_copied_replica_identity_is_not_accepted(self) -> None:
        state = self.repository / ".counterfoil/state/projects/project-alpha"
        state.mkdir(parents=True)
        identity = state / "replica.json"
        identity.write_text(
            json.dumps(
                {
                    "schema": "counterfoil-replica-v1",
                    "project_id": "project-alpha",
                    "replica_id": "00000000-0000-4000-8000-000000000001",
                    "directory": {"device": 0, "inode": 0},
                }
            )
        )
        identity.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "rebind"):
            resolve_project(self.repository, "project-alpha")

    def test_unhealthy_sibling_replica_does_not_block_selected_project(self) -> None:
        state = self.repository / ".counterfoil/state/projects/project-beta"
        state.mkdir(parents=True)
        identity = state / "replica.json"
        identity.write_text("not valid JSON")
        identity.chmod(0o600)
        self.assertEqual(
            resolve_project(self.repository, "project-alpha").project_id,
            "project-alpha",
        )
        self.assertEqual(resolve_project(self.repository).kind, "main")
        with self.assertRaises(ValueError):
            resolve_project(self.repository, "project-beta")
        with self.assertRaises(ValueError):
            list_project_refs(self.repository)

    def test_fifo_declaration_is_rejected_without_blocking(self) -> None:
        declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        declaration.unlink()
        os.mkfifo(declaration)
        result = self._resolve_bounded("project-alpha")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("regular file", result.stderr)

    def test_fifo_replica_is_rejected_without_blocking(self) -> None:
        state = self.repository / ".counterfoil/state/projects/project-alpha"
        state.mkdir(parents=True)
        os.mkfifo(state / "replica.json")
        result = self._resolve_bounded("project-alpha")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("regular file", result.stderr)


if __name__ == "__main__":
    unittest.main()
