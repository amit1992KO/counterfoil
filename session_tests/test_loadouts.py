"""Project-owned loadout declarations and exact launch-time resolution."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import FrozenInstanceError, asdict
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.loadouts import (
    ContextPackage,
    ContextSource,
    LoadoutDefinition,
    apply_save_loadout,
    preview_save_loadout,
    resolve_loadout,
)
from counterfoil_session.method_upgrade import _sync_directory as real_sync_directory
from counterfoil_session.project import initialize, load_project, load_project_ref
from counterfoil_session.project_scope import resolve_project


class LoadoutTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name).resolve() / "repository"
        self.repository.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repository)], check=True)
        initialize(self.repository)
        self.content = self.repository / "content" / "alpha"
        self.content.mkdir(parents=True)
        (self.content / "brand.md").write_bytes("Café שלום\n".encode())
        (self.content / "product.txt").write_text("Product facts\n")
        self.declaration = self.repository / ".counterfoil/projects/alpha/project.json"
        self.declaration.parent.mkdir(parents=True)
        (self.declaration.parent / "method.json").write_bytes(
            (self.repository / ".counterfoil/method.json").read_bytes()
        )
        (self.declaration.parent / "METHOD.md").write_text("Alpha method\n")
        self.manifest = {
            "schema": "counterfoil-internal-project-v1",
            "project_id": "project-alpha",
            "slug": "alpha",
            "display_name": "Alpha",
            "content_scope": ["content/alpha"],
            "method_file": ".counterfoil/projects/alpha/method.json",
            "guide_file": ".counterfoil/projects/alpha/METHOD.md",
            "bindings": {},
            "context_packages": {},
            "loadouts": {},
            "default_loadout_id": None,
        }
        self._write_manifest()
        self.ref = resolve_project(self.repository, "project-alpha")

    def _write_manifest(self) -> None:
        self.declaration.write_text(json.dumps(self.manifest, ensure_ascii=False) + "\n")

    def _source(
        self,
        source_id: str,
        path: str,
        required: bool = True,
        transport: str = "supplied",
    ) -> dict:
        return {
            "source_id": source_id,
            "path": path,
            "required": required,
            "transport": transport,
        }

    def _package(self, sources: list[dict], revision: int = 1) -> dict:
        return {
            "display_name": "Knowledge",
            "purpose": "Selected launch context",
            "revision": revision,
            "sources": sources,
        }

    def _loadout(
        self,
        package_ids: list[str],
        requested_skill_ids: list[str] | None = None,
        revision: int = 1,
    ) -> dict:
        return {
            "display_name": "Default",
            "purpose": "Start with project context",
            "revision": revision,
            "package_ids": package_ids,
            "requested_skill_ids": requested_skill_ids or [],
        }

    def _declare(self, *, optional: bool = False) -> None:
        self.manifest["context_packages"] = {
            "core": self._package([self._source("brand", "content/alpha/brand.md")]),
            "extra": self._package(
                [self._source("product", "content/alpha/product.txt", not optional)]
            ),
        }
        self.manifest["loadouts"] = {"default": self._loadout(["core", "extra"], ["review"])}
        self.manifest["default_loadout_id"] = "default"
        self._write_manifest()

    def test_exact_utf8_bytes_and_requested_skill_truth(self) -> None:
        self._declare()
        result = resolve_loadout(self.ref, "default", byte_limit=10_000)
        brand = result.sources[0]
        self.assertEqual(brand.source_id, "brand")
        self.assertEqual(brand.utf8_bytes, len("Café שלום\n".encode()))
        self.assertEqual(brand.sha256, hashlib.sha256("Café שלום\n".encode()).hexdigest())
        self.assertEqual(brand.supplied_text, "Café שלום\n")
        self.assertEqual(brand.transport, "supplied")
        self.assertTrue(result.context_fully_supplied)
        self.assertEqual(result.requested_skills[0].skill_id, "review")
        self.assertTrue(result.requested_skills[0].selected)
        self.assertFalse(result.requested_skills[0].supplied)
        self.assertIsNone(result.requested_skills[0].provider_confirmed)
        self.assertFalse(result.fully_loaded)

    def test_required_bytes_take_priority_over_optional_declared_first(self) -> None:
        self._declare(optional=True)
        self.manifest["context_packages"]["extra"]["sources"] = [
            self._source("product", "content/alpha/product.txt", False)
        ]
        self.manifest["loadouts"]["default"]["package_ids"] = ["extra", "core"]
        self._write_manifest()
        required_size = len("Café שלום\n".encode())
        result = resolve_loadout(self.ref, "default", byte_limit=required_size)
        self.assertEqual([row.source_id for row in result.sources], ["product", "brand"])
        self.assertEqual(result.omissions[0].source_id, "product")
        self.assertEqual(result.omissions[0].reason, "context-budget")
        self.assertEqual(result.sources[0].transport, "omitted")
        self.assertEqual(result.sources[1].transport, "supplied")
        self.assertFalse(result.context_fully_supplied)

    def test_required_missing_and_over_budget_block_resolution(self) -> None:
        self._declare()
        with self.assertRaisesRegex(ValueError, "required-context-budget"):
            resolve_loadout(self.ref, "default", byte_limit=1)
        (self.content / "brand.md").unlink()
        with self.assertRaisesRegex(ValueError, "required-context-unavailable"):
            resolve_loadout(self.ref, "default", byte_limit=10_000)

    def test_optional_missing_has_receipt_without_copied_text(self) -> None:
        self._declare(optional=True)
        (self.content / "product.txt").unlink()
        result = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual(result.omissions[0].reason, "unavailable")
        self.assertEqual(result.sources[1].transport, "omitted")
        self.assertIsNone(result.sources[1].supplied_text)
        self.assertFalse(result.context_fully_supplied)

    def test_optional_missing_parent_has_omission_receipt(self) -> None:
        self._declare(optional=True)
        self.manifest["context_packages"]["extra"]["sources"][0]["path"] = (
            "content/alpha/not-here/product.txt"
        )
        self._write_manifest()
        result = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual(result.omissions[0].reason, "unavailable")

    def test_same_source_in_two_packages_is_supplied_once(self) -> None:
        self._declare()
        self.manifest["context_packages"]["extra"]["sources"].insert(
            0, self._source("brand", "content/alpha/brand.md")
        )
        self._write_manifest()
        result = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual([source.source_id for source in result.sources], ["brand", "product"])

    def test_source_identity_cannot_be_replaced_across_packages(self) -> None:
        self._declare()
        self.manifest["context_packages"]["extra"]["sources"].append(
            self._source("brand", "content/alpha/product.txt")
        )
        self._write_manifest()
        with self.assertRaisesRegex(ValueError, "source-identity-conflict"):
            resolve_loadout(self.ref, "default", byte_limit=10_000)

    def test_discoverable_is_not_counted_as_supplied(self) -> None:
        self._declare()
        self.manifest["context_packages"]["core"]["sources"][0]["transport"] = "discoverable"
        self._write_manifest()
        result = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual(result.sources[0].transport, "discoverable")
        self.assertIsNone(result.sources[0].supplied_text)
        self.assertFalse(result.context_fully_supplied)

    def test_strict_schema_and_references_reject_invalid_declarations(self) -> None:
        self._declare()
        valid = json.loads(json.dumps(self.manifest))
        cases = {
            "unknown source field": lambda m: m["context_packages"]["core"]["sources"][
                0
            ].update(extra=1),
            "unknown package field": lambda m: m["context_packages"]["core"].update(
                include=["extra"]
            ),
            "unknown loadout field": lambda m: m["loadouts"]["default"].update(
                provider_constraints={}
            ),
            "duplicate package": lambda m: m["loadouts"]["default"].update(
                package_ids=["core", "core"]
            ),
            "unknown package": lambda m: m["loadouts"]["default"].update(
                package_ids=["missing"]
            ),
            "duplicate skill": lambda m: m["loadouts"]["default"].update(
                requested_skill_ids=["review", "review"]
            ),
            "invalid skill ID": lambda m: m["loadouts"]["default"].update(
                requested_skill_ids=["unknown skill"]
            ),
            "unhashable transport": lambda m: m["context_packages"]["core"]["sources"][
                0
            ].update(transport=[]),
            "duplicate source": lambda m: m["context_packages"]["core"].update(
                sources=[self._source("brand", "content/alpha/brand.md")] * 2
            ),
            "wrong default": lambda m: m.update(default_loadout_id="missing"),
            "unbounded purpose": lambda m: m["loadouts"]["default"].update(purpose="x" * 2001),
            "invalid revision": lambda m: m["loadouts"]["default"].update(revision=True),
        }
        for label, change in cases.items():
            with self.subTest(label=label):
                self.manifest = json.loads(json.dumps(valid))
                change(self.manifest)
                self._write_manifest()
                with self.assertRaises(ValueError):
                    resolve_loadout(self.ref, "default", byte_limit=10_000)

    def test_project_read_rejects_malformed_loadout_declaration(self) -> None:
        self._declare()
        self.manifest["context_packages"]["core"]["sources"][0]["extra"] = True
        self._write_manifest()
        with self.assertRaisesRegex(ValueError, "exact fields"):
            load_project_ref(self.ref)

    def test_main_declaration_requires_all_loadout_fields(self) -> None:
        path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        manifest["loadouts"] = {}
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Incomplete loadout"):
            load_project(self.repository)

    def test_main_declaration_rejects_duplicate_json_fields(self) -> None:
        path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        manifest["context_packages"] = {}
        manifest["loadouts"] = {}
        manifest["default_loadout_id"] = None
        serialized = json.dumps(manifest)
        path.write_text(serialized[:-1] + ',"loadouts":{}}')
        with self.assertRaisesRegex(ValueError, "Duplicate configuration field"):
            load_project(self.repository)

    def test_symlink_escape_and_scope_escape_are_refused(self) -> None:
        self._declare()
        outside = self.repository / "outside.md"
        outside.write_text("Other project\n")
        cases = ["../outside.md", "outside.md", "content/alpha/link.md"]
        (self.content / "link.md").symlink_to(outside)
        for path in cases:
            with self.subTest(path=path):
                self.manifest["context_packages"]["core"]["sources"][0]["path"] = path
                self._write_manifest()
                with self.assertRaises(ValueError):
                    resolve_loadout(self.ref, "default", byte_limit=10_000)

    def test_main_loadout_cannot_select_internal_content_scope(self) -> None:
        path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        manifest["context_packages"] = {
            "other": self._package([self._source("alpha-brand", "content/alpha/brand.md")])
        }
        manifest["loadouts"] = {"default": self._loadout(["other"])}
        manifest["default_loadout_id"] = "default"
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "internal project content scope"):
            resolve_loadout(resolve_project(self.repository), "default", byte_limit=10_000)

    def test_resolution_remains_immutable_after_source_and_declaration_change(self) -> None:
        self._declare()
        first = resolve_loadout(self.ref, "default", byte_limit=10_000)
        frozen = json.dumps(asdict(first), sort_keys=True, ensure_ascii=False)
        with self.assertRaises(FrozenInstanceError):
            first.sources[0].supplied_text = "mutated"
        (self.content / "brand.md").write_text("Changed\n")
        self.manifest["loadouts"]["default"]["revision"] = 2
        self._write_manifest()
        second = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual(json.dumps(asdict(first), sort_keys=True, ensure_ascii=False), frozen)
        self.assertNotEqual(second.digest, first.digest)

    def test_source_replacement_with_identical_bytes_changes_resolution_pin(self) -> None:
        self._declare()
        first = resolve_loadout(self.ref, "default", byte_limit=10_000)
        original = (self.content / "brand.md").read_bytes()
        replacement = self.content / "replacement.md"
        replacement.write_bytes(original)
        replacement.replace(self.content / "brand.md")
        second = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual(first.sources[0].sha256, second.sources[0].sha256)
        self.assertNotEqual(first.digest, second.digest)

    def test_same_byte_package_revision_change_updates_ordered_resolution_pins(self) -> None:
        self._declare()
        first = resolve_loadout(self.ref, "default", byte_limit=10_000)
        frozen = json.dumps(asdict(first), sort_keys=True, ensure_ascii=False)
        self.assertEqual(first.package_pins, (("core", 1), ("extra", 1)))
        self.manifest["context_packages"]["extra"]["revision"] = 2
        self._write_manifest()
        second = resolve_loadout(self.ref, "default", byte_limit=10_000)
        self.assertEqual(second.package_pins, (("core", 1), ("extra", 2)))
        self.assertEqual(first.sources, second.sources)
        self.assertNotEqual(first.digest, second.digest)
        self.assertEqual(json.dumps(asdict(first), sort_keys=True, ensure_ascii=False), frozen)

    def test_virtual_main_default_has_no_declaration_write(self) -> None:
        main = resolve_project(self.repository)
        declaration = main.declaration_path.read_bytes()
        result = resolve_loadout(main, "default", byte_limit=100_000)
        self.assertIsNone(result.revision)
        self.assertEqual(result.loadout_id, "default")
        self.assertEqual(result.sources[0].source_id, "project-context")
        self.assertTrue(result.context_fully_supplied)
        self.assertEqual(main.declaration_path.read_bytes(), declaration)

    def test_main_with_packages_but_no_saved_loadout_keeps_virtual_default(self) -> None:
        path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(path.read_text())
        manifest["context_packages"] = {
            "main": self._package([self._source("main-guide", "AGENTS.md")])
        }
        manifest["loadouts"] = {}
        manifest["default_loadout_id"] = None
        path.write_text(json.dumps(manifest))
        result = resolve_loadout(resolve_project(self.repository), None, byte_limit=100_000)
        self.assertEqual(result.loadout_id, "default")
        self.assertIsNone(result.revision)

    def test_adhoc_selection_resolves_without_save(self) -> None:
        self._declare()
        before = self.declaration.read_bytes()
        result = resolve_loadout(
            self.ref,
            {"package_ids": ["extra"], "requested_skill_ids": ["review"]},
            byte_limit=10_000,
        )
        self.assertIsNone(result.loadout_id)
        self.assertEqual([row.source_id for row in result.sources], ["product"])
        self.assertEqual(self.declaration.read_bytes(), before)

    def test_save_preview_apply_changes_only_selected_declaration_and_pins_revision(
        self,
    ) -> None:
        other = self.repository / ".counterfoil/project.json"
        other_before = other.read_bytes()
        before = self.declaration.read_bytes()
        package = ContextPackage(
            package_id="core",
            display_name="Knowledge",
            purpose="Selected launch context",
            revision=1,
            sources=(ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition(
            loadout_id="default",
            display_name="Default",
            purpose="Start with project context",
            revision=1,
            package_ids=("core",),
            requested_skill_ids=("review",),
        )
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        self.assertEqual(self.declaration.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "digest"):
            apply_save_loadout(self.ref, plan, expected_digest="0" * 64)
        receipt = apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(receipt.new_revision, 1)
        self.assertEqual(other.read_bytes(), other_before)
        self.assertEqual(load_project_ref(self.ref)["default_loadout_id"], "default")
        self.assertEqual(resolve_loadout(self.ref, "default", byte_limit=10_000).revision, 1)
        self.assertEqual(
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest), receipt
        )
        (self.content / "brand.md").write_text("Changed after save\n")
        self.assertEqual(
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest), receipt
        )

    def test_first_save_syncs_new_journal_directory_parent_before_journal(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        journal_directory = self.ref.private_state_root / "loadout-saves"
        self.assertFalse(journal_directory.exists())
        fsynced: list[tuple[int, int]] = []
        real_fsync = os.fsync

        def record_and_sync(descriptor: int) -> None:
            metadata = os.fstat(descriptor)
            fsynced.append((metadata.st_dev, metadata.st_ino))
            real_fsync(descriptor)

        with patch("counterfoil_session.loadouts.os.fsync", side_effect=record_and_sync):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        parent = journal_directory.parent.stat()
        journal = journal_directory.stat()
        parent_identity = (parent.st_dev, parent.st_ino)
        journal_identity = (journal.st_dev, journal.st_ino)
        self.assertIn(parent_identity, fsynced)
        self.assertIn(journal_identity, fsynced)
        self.assertLess(fsynced.index(parent_identity), fsynced.index(journal_identity))

    def test_retry_syncs_existing_journal_parent_after_interrupted_first_sync(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        journal_directory = self.ref.private_state_root / "loadout-saves"
        parent = journal_directory.parent

        def interrupt_first_parent_sync(path: Path) -> None:
            if path == parent:
                raise OSError("parent sync interrupted")
            real_sync_directory(path)

        with patch(
            "counterfoil_session.loadouts._sync_directory",
            side_effect=interrupt_first_parent_sync,
        ):
            with self.assertRaisesRegex(OSError, "parent sync interrupted"):
                apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertTrue(journal_directory.is_dir())
        self.assertEqual(load_project_ref(self.ref)["loadouts"], {})
        synced: list[Path] = []

        def record_sync(path: Path) -> None:
            synced.append(path)
            real_sync_directory(path)

        with patch("counterfoil_session.loadouts._sync_directory", side_effect=record_sync):
            receipt = apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(receipt.new_revision, 1)
        self.assertIn(parent, synced)

    def test_source_edit_after_preview_stales_apply(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        (self.content / "brand.md").write_text("Changed after preview\n")
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(load_project_ref(self.ref)["loadouts"], {})

    def test_identical_bytes_in_replacement_file_stale_preview(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        original = (self.content / "brand.md").read_bytes()
        replacement = self.content / "replacement.md"
        replacement.write_bytes(original)
        replacement.replace(self.content / "brand.md")
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)

    def test_competing_previews_require_current_revision(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        first = LoadoutDefinition("default", "Default", "First", 1, ("core",), ())
        second = LoadoutDefinition("default", "Default", "Second", 1, ("core",), ())
        first_plan = preview_save_loadout(
            self.ref,
            first,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="first-save",
        )
        second_plan = preview_save_loadout(
            self.ref,
            second,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="second-save",
        )
        apply_save_loadout(self.ref, first_plan, expected_digest=first_plan.digest)
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, second_plan, expected_digest=second_plan.digest)
        self.assertEqual(load_project_ref(self.ref)["loadouts"]["default"]["purpose"], "First")

    def test_declaration_edit_after_preview_stales_apply(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        self.manifest["display_name"] = "Changed project"
        self._write_manifest()
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(load_project_ref(self.ref)["loadouts"], {})

    def test_retry_key_conflict_refuses_different_save(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        first = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            first,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        changed = LoadoutDefinition("default", "Default", "New purpose", 2, ("core",), ())
        changed_plan = preview_save_loadout(
            self.ref, changed, (), expected_revision=1, retry_key="save-default"
        )
        with self.assertRaisesRegex(ValueError, "retry-key-conflict"):
            apply_save_loadout(self.ref, changed_plan, expected_digest=changed_plan.digest)

    def test_exact_retry_does_not_reapply_after_declaration_revert(self) -> None:
        original = self.declaration.read_bytes()
        package = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.declaration.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(self.declaration.read_bytes(), original)

    def test_unselected_package_source_is_still_pinned_by_save_preview(self) -> None:
        core = ContextPackage(
            "core",
            "Knowledge",
            "Selected launch context",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        extra = ContextPackage(
            "extra",
            "Other knowledge",
            "Later use",
            1,
            (ContextSource("product", "content/alpha/product.txt", False),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (core, extra),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        (self.content / "product.txt").write_text("Changed optional context\n")
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)

    def test_source_deletion_or_symlink_after_preview_is_stale(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Purpose",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        source = self.content / "brand.md"
        original = source.read_bytes()
        source.unlink()
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        outside = self.repository / "outside.md"
        outside.write_bytes(original)
        source.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)

    def test_interrupted_prepublication_retry_finishes_exact_plan(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Purpose",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        with patch(
            "counterfoil_session.project._write_text", side_effect=RuntimeError("crash")
        ):
            with self.assertRaisesRegex(RuntimeError, "crash"):
                apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(load_project_ref(self.ref)["loadouts"], {})
        receipt = apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        self.assertEqual(receipt.new_revision, 1)

    def test_corrupt_retry_journal_cannot_confirm_a_save(self) -> None:
        package = ContextPackage(
            "core",
            "Knowledge",
            "Purpose",
            1,
            (ContextSource("brand", "content/alpha/brand.md", True),),
        )
        loadout = LoadoutDefinition("default", "Default", "Purpose", 1, ("core",), ())
        plan = preview_save_loadout(
            self.ref,
            loadout,
            (package,),
            expected_revision=0,
            make_default=True,
            retry_key="save-default",
        )
        apply_save_loadout(self.ref, plan, expected_digest=plan.digest)
        journal = (
            self.ref.private_state_root
            / "loadout-saves"
            / f"{hashlib.sha256(b'save-default').hexdigest()}.json"
        )
        value = json.loads(journal.read_text())
        value["expected_sha256"] = "0" * 64
        journal.write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, "journal"):
            apply_save_loadout(self.ref, plan, expected_digest=plan.digest)

    def test_nested_mutable_save_inputs_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ContextPackage(
                "core",
                "Knowledge",
                "Purpose",
                1,
                [ContextSource("brand", "content/alpha/brand.md", True)],
            )
        with self.assertRaises(ValueError):
            LoadoutDefinition("default", "Default", "Purpose", 1, ["core"], ())


if __name__ == "__main__":
    unittest.main()
