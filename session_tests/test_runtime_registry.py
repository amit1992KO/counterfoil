from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import project
from counterfoil_session.owner_adapters import (
    LocalOwnerAdapter,
    OwnerCreateRequest,
    OwnerRecord,
    ReadOnlyOwnerAdapter,
)
from counterfoil_session.owner_config import runtime_owner_binding
from counterfoil_session.replica import load_or_create_replica
from counterfoil_session.runtime_contracts import RegistrationState
from counterfoil_session.runtime_migration import (
    apply_runtime_migration,
    preview_runtime_migration,
)
from counterfoil_session.runtime_registry import RuntimeRegistry, runtime_id_for
from counterfoil_session.runtime_store import RuntimeStore


@dataclass
class FakeOwner:
    owner_ref: str = "owner:entities"

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self.entities: dict[str, OwnerRecord] = {}
        self.commit_calls: list[OwnerCreateRequest] = []
        self.lookup_calls: list[str] = []

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest:
        return request

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None:
        with self._lock:
            self.lookup_calls.append(entity_id)
            return self.entities.get(entity_id)

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        with self._lock:
            self.commit_calls.append(request)
            existing = self.entities.get(request.entity_id)
            if existing is not None:
                return existing
            record = OwnerRecord(
                entity_id=request.entity_id,
                owner_ref=request.owner_ref,
                version=f"version:{len(self.entities) + 1}",
            )
            self.entities[request.entity_id] = record
            return record

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: dict[str, object],
        retry_key: str,
    ) -> str:
        return "pending"


class RacingOwner:
    """Deliberately violates retry idempotency to test the registry's lease fence."""

    owner_ref = "owner:racing"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.commit_count = 0
        self.first_commit_started = threading.Event()
        self.release_first_commit = threading.Event()

    def prepare_create(self, request: OwnerCreateRequest) -> OwnerCreateRequest:
        return request

    def lookup_entity(self, entity_id: str) -> OwnerRecord | None:
        return None

    def commit_create(self, request: OwnerCreateRequest) -> OwnerRecord:
        with self._lock:
            self.commit_count += 1
            number = self.commit_count
        if number == 1:
            self.first_commit_started.set()
            if not self.release_first_commit.wait(timeout=5):
                raise RuntimeError("test owner timed out")
        return OwnerRecord(request.entity_id, request.owner_ref, f"version:{number}")

    def request_edit(
        self,
        *,
        entity_id: str,
        expected_version: str,
        change: dict[str, object],
        retry_key: str,
    ) -> str:
        return "pending"


class RegistryFixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "runtime-v2.db"
        self.store = RuntimeStore(self.path, "project-one", "replica-one")
        self.store.initialize_empty_for_migration()
        self.project_runtime_id = "runtime:replica-one"
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    self.project_runtime_id,
                    "project-one",
                    "project",
                    json.dumps({"manifest": ".counterfoil/project.json"}),
                    "active",
                    "2026-09-21T00:00:00+00:00",
                ),
            )
        self.registry = RuntimeRegistry(self.store)
        self.owner = FakeOwner()

    def register(
        self,
        entity_id: str,
        *,
        parent_runtime_id: str | None = None,
        retry_key: str | None = None,
    ):
        return self.registry.register_entity(
            entity_id=entity_id,
            parent_runtime_id=parent_runtime_id or self.project_runtime_id,
            owner=self.owner,
            retry_key=retry_key or f"create:{entity_id}",
        )


class RuntimeRegistryTests(RegistryFixture):
    def test_owner_binding_lookup_is_exact_and_preserves_external_authority(self) -> None:
        manifest = {
            "bindings": {
                "work": {"kind": "files", "path": "external/work.json"},
                "evidence": {"kind": "sqlite", "path": ".counterfoil/state/work.db"},
            }
        }
        self.assertEqual(
            runtime_owner_binding(manifest, "work"),
            {"kind": "files", "path": "external/work.json"},
        )
        with self.assertRaisesRegex(ValueError, "declared owner binding"):
            runtime_owner_binding(manifest, "missing")

    def test_project_loader_opens_only_the_migrated_attested_runtime(self) -> None:
        selected = self.root / "adopted"
        selected.mkdir()
        project.initialize(selected)
        replica = load_or_create_replica(selected)
        sessions = self.root / "sessions"
        preview = preview_runtime_migration(selected, sessions)
        apply_runtime_migration(selected, preview["expected_digest"], sessions)

        loaded = project.load_runtime_registry(selected)

        root = loaded.project_runtime()
        self.assertEqual(root.entity_id, project.project_identity(selected))
        self.assertEqual(root.address.replica_id, replica.replica_id)
        local_owner = LocalOwnerAdapter(loaded.store, owner_ref="owner:local")
        loaded.register_entity(
            entity_id="entity:post-cutover",
            parent_runtime_id=root.address.runtime_id,
            owner=local_owner,
            retry_key="create:post-cutover",
        )
        reopened = project.load_runtime_registry(selected)
        self.assertEqual(reopened.project_runtime().entity_id, root.entity_id)
        self.assertIsNotNone(reopened.resolve_entity("entity:post-cutover"))

    def test_project_and_evergreen_entities_have_one_distinct_runtime_each(self) -> None:
        root = self.registry.project_runtime()
        first = self.register("entity:alpha")
        repeated = self.register("entity:alpha")
        second = self.register("entity:beta")

        self.assertEqual(root.entity_id, "project-one")
        self.assertEqual(root.address.runtime_id, self.project_runtime_id)
        self.assertEqual(first, repeated)
        self.assertNotEqual(first.runtime.runtime_id, first.entity_id)
        self.assertNotEqual(first.runtime.runtime_id, second.runtime.runtime_id)
        self.assertEqual(
            first.runtime.runtime_id,
            runtime_id_for("project-one", "entity:alpha"),
        )
        self.assertNotEqual(
            runtime_id_for("project-one", "entity:ab"),
            runtime_id_for("project-one:entity", "ab"),
        )
        with self.store.transaction() as database:
            count = database.execute("SELECT count(*) FROM runtime_entities").fetchone()[0]
        self.assertEqual(count, 3)

    def test_documents_sessions_and_invocations_do_not_create_runtimes(self) -> None:
        with self.store.transaction(write=True) as database:
            database.execute(
                "INSERT INTO runtime_invocations VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "invocation-one",
                    "project-one",
                    "replica-one",
                    self.project_runtime_id,
                    "{}",
                    "2026-09-21T00:00:00+00:00",
                ),
            )
            database.execute(
                "INSERT INTO runtime_records("
                "id, revision, runtime_id, scope, semantic_class, provenance, "
                "applicability, uncertainty, corrections, legacy, body, recorded_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "document-one",
                    1,
                    self.project_runtime_id,
                    "project-common",
                    "information",
                    "[]",
                    "{}",
                    "[]",
                    "[]",
                    None,
                    '{"kind":"document"}',
                    "2026-09-21T00:00:00+00:00",
                ),
            )

        self.assertEqual(
            self.registry.project_runtime().address.runtime_id, self.project_runtime_id
        )
        with self.store.transaction() as database:
            self.assertEqual(
                database.execute("SELECT count(*) FROM runtime_entities").fetchone()[0],
                1,
            )

    def test_exact_entity_lookup_and_cursor_paged_children(self) -> None:
        for number in range(7):
            self.register(f"entity:{number}")

        resolved = self.registry.resolve_entity("entity:3")
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.entity_id, "entity:3")
        first = self.registry.children_page(self.project_runtime_id, None, 3)
        second = self.registry.children_page(self.project_runtime_id, first.next_cursor, 3)
        third = self.registry.children_page(self.project_runtime_id, second.next_cursor, 3)
        self.assertEqual(len(first.items), 3)
        self.assertEqual(len(second.items), 3)
        self.assertEqual(len(third.items), 1)
        self.assertFalse(first.complete)
        self.assertTrue(third.complete)
        self.assertEqual(
            {item.entity_id for page in (first, second, third) for item in page.items},
            {f"entity:{number}" for number in range(7)},
        )
        with self.store.transaction() as database:
            plan = database.execute(
                "EXPLAIN QUERY PLAN SELECT runtime_id FROM runtime_entities WHERE entity_id=?",
                ("entity:3",),
            ).fetchall()
        self.assertTrue(any("INDEX" in row[3] for row in plan))

    def test_iterative_twenty_level_ancestor_walk_reparents_without_recursion(self) -> None:
        parent = self.project_runtime_id
        runtimes: list[str] = []
        for number in range(20):
            registration = self.register(f"entity:depth-{number}", parent_runtime_id=parent)
            parent = registration.runtime.runtime_id
            runtimes.append(parent)
        leaf = self.register("entity:leaf")
        before = self.registry.structural_revision()

        after = self.registry.reparent(leaf.runtime.runtime_id, runtimes[-1], before)

        self.assertEqual(after, before + 1)
        children = self.registry.children_page(runtimes[-1], None, 10)
        self.assertEqual([item.entity_id for item in children.items], ["entity:leaf"])

    def test_ancestor_walk_stops_at_explicit_work_budget(self) -> None:
        parent = self.project_runtime_id
        for number in range(6):
            parent = self.register(
                f"entity:bounded-{number}", parent_runtime_id=parent
            ).runtime.runtime_id
        leaf = self.register("entity:bounded-leaf")
        bounded = RuntimeRegistry(self.store, traversal_budget=5)

        with self.assertRaisesRegex(ValueError, "work budget"):
            bounded.reparent(
                leaf.runtime.runtime_id,
                parent,
                bounded.structural_revision(),
            )

    def test_reparent_refuses_cycles_tombstones_and_stale_revision(self) -> None:
        first = self.register("entity:first")
        second = self.register("entity:second", parent_runtime_id=first.runtime.runtime_id)
        revision = self.registry.structural_revision()
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.registry.reparent(
                first.runtime.runtime_id, second.runtime.runtime_id, revision
            )

        revision = self.registry.tombstone(
            second.runtime.runtime_id, expected_structural_revision=revision
        )
        with self.assertRaisesRegex(ValueError, "tombstoned"):
            self.registry.reparent(
                first.runtime.runtime_id, second.runtime.runtime_id, revision
            )
        revision = self.registry.restore(
            second.runtime.runtime_id, expected_structural_revision=revision
        )
        with self.assertRaisesRegex(ValueError, "structural revision"):
            self.registry.reparent(
                second.runtime.runtime_id, self.project_runtime_id, revision - 1
            )

    def test_reciprocal_concurrent_reparent_has_one_winner_and_no_cycle(self) -> None:
        first = self.register("entity:first")
        second = self.register("entity:second")
        expected = self.registry.structural_revision()

        def move(child: str, parent: str) -> str:
            registry = RuntimeRegistry(RuntimeStore(self.path, "project-one", "replica-one"))
            try:
                registry.reparent(child, parent, expected)
            except ValueError as exc:
                return str(exc)
            return "won"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda pair: move(*pair),
                    (
                        (first.runtime.runtime_id, second.runtime.runtime_id),
                        (second.runtime.runtime_id, first.runtime.runtime_id),
                    ),
                )
            )

        self.assertEqual(results.count("won"), 1)
        self.assertTrue(
            any("structural revision" in result or "cycle" in result for result in results)
        )
        first_entity = self.registry.resolve_entity("entity:first")
        second_entity = self.registry.resolve_entity("entity:second")
        assert first_entity is not None and second_entity is not None
        self.assertFalse(
            first_entity.parent_runtime_id == second.runtime.runtime_id
            and second_entity.parent_runtime_id == first.runtime.runtime_id
        )

    def test_former_parent_observes_new_revision_and_child_is_absent(self) -> None:
        former = self.register("entity:former")
        current = self.register("entity:current")
        child = self.register("entity:child", parent_runtime_id=former.runtime.runtime_id)
        observed = self.registry.structural_revision()

        changed = self.registry.reparent(
            child.runtime.runtime_id, current.runtime.runtime_id, observed
        )

        old_page = self.registry.children_page(former.runtime.runtime_id, None, 10)
        new_page = self.registry.children_page(current.runtime.runtime_id, None, 10)
        self.assertEqual(old_page.structural_revision, changed)
        self.assertEqual(old_page.items, ())
        self.assertEqual([item.entity_id for item in new_page.items], ["entity:child"])

    def test_reparented_terminal_runtime_remains_activatable_and_reconcilable(self) -> None:
        former = self.register("entity:historical-parent")
        current = self.register("entity:current-parent")
        child = self.register("entity:reparented", parent_runtime_id=former.runtime.runtime_id)
        self.registry.reparent(
            child.runtime.runtime_id,
            current.runtime.runtime_id,
            self.registry.structural_revision(),
        )

        active = self.registry.require_registered(child.runtime.runtime_id)
        reconciled = self.registry.reconcile_registration(child.retry_key, self.owner)

        self.assertEqual(active.parent_runtime_id, current.runtime.runtime_id)
        self.assertEqual(reconciled.state, RegistrationState.RUNTIME_REGISTERED)


class InjectedCrash(RuntimeError):
    pass


class RegistrationRecoveryTests(RegistryFixture):
    def registration_state(self, retry_key: str) -> str | None:
        with self.store.transaction() as database:
            row = database.execute(
                "SELECT state FROM runtime_registrations WHERE retry_key=?",
                (retry_key,),
            ).fetchone()
        return None if row is None else row["state"]

    def runtime_count(self, entity_id: str) -> int:
        with self.store.transaction() as database:
            return database.execute(
                "SELECT count(*) FROM runtime_entities WHERE entity_id=?",
                (entity_id,),
            ).fetchone()[0]

    def crash_at(self, boundary: str, entity_id: str) -> str:
        retry_key = f"create:{entity_id}"

        def checkpoint(observed: str) -> None:
            if observed == boundary:
                raise InjectedCrash(boundary)

        with patch(
            "counterfoil_session.runtime_registry._registration_checkpoint",
            side_effect=checkpoint,
        ):
            with self.assertRaisesRegex(InjectedCrash, boundary):
                self.register(entity_id, retry_key=retry_key)
        return retry_key

    def test_crash_before_owner_commit_retries_same_deterministic_request(self) -> None:
        entity_id = "entity:before-owner"
        retry_key = self.crash_at("before-owner-commit", entity_id)
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.OWNER_UNCERTAIN.value
        )
        self.assertEqual(self.owner.commit_calls, [])
        runtime_id = runtime_id_for("project-one", entity_id)
        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            self.registry.require_registered(runtime_id)

        recovered = self.registry.reconcile_registration(retry_key, self.owner)

        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)
        self.assertEqual(len(self.owner.commit_calls), 1)
        self.assertEqual(self.owner.commit_calls[0].retry_key, retry_key)
        self.assertEqual(self.owner.commit_calls[0].runtime_id, runtime_id)
        self.assertEqual(self.runtime_count(entity_id), 1)

    def test_crash_after_owner_commit_queries_exact_owner_before_retry(self) -> None:
        entity_id = "entity:after-owner"
        retry_key = self.crash_at("after-owner-commit", entity_id)
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.OWNER_UNCERTAIN.value
        )
        self.assertEqual(len(self.owner.commit_calls), 1)

        recovered = self.registry.reconcile_registration(retry_key, self.owner)

        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)
        self.assertIn(entity_id, self.owner.lookup_calls)
        self.assertEqual(len(self.owner.commit_calls), 1)
        self.assertEqual(self.runtime_count(entity_id), 1)

    def test_crash_after_owner_confirmation_resumes_without_owner_mutation(self) -> None:
        entity_id = "entity:confirmed"
        retry_key = self.crash_at("after-owner-confirmed", entity_id)
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.OWNER_CONFIRMED.value
        )
        self.assertEqual(self.runtime_count(entity_id), 0)

        recovered = self.registry.reconcile_registration(retry_key, self.owner)

        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)
        self.assertEqual(len(self.owner.commit_calls), 1)
        self.assertEqual(self.runtime_count(entity_id), 1)

    def test_crash_after_runtime_insertion_does_not_advance_structure_twice(self) -> None:
        entity_id = "entity:runtime-inserted"
        retry_key = self.crash_at("after-runtime-insertion", entity_id)
        revision = self.registry.structural_revision()
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.OWNER_CONFIRMED.value
        )
        self.assertEqual(self.runtime_count(entity_id), 1)

        recovered = self.registry.reconcile_registration(retry_key, self.owner)

        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)
        self.assertEqual(self.registry.structural_revision(), revision)
        self.assertEqual(self.runtime_count(entity_id), 1)

    def test_crash_after_runtime_registered_is_an_idempotent_success(self) -> None:
        entity_id = "entity:registered"
        retry_key = self.crash_at("after-runtime-registered", entity_id)
        revision = self.registry.structural_revision()
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.RUNTIME_REGISTERED.value
        )

        recovered = self.registry.reconcile_registration(retry_key, self.owner)

        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)
        self.assertEqual(self.registry.structural_revision(), revision)
        self.assertEqual(len(self.owner.commit_calls), 1)
        self.assertEqual(self.runtime_count(entity_id), 1)

    def test_retry_key_and_entity_identity_conflicts_never_duplicate_runtime(self) -> None:
        self.register("entity:one", retry_key="retry:shared")
        with self.assertRaisesRegex(ValueError, "retry key.*different"):
            self.registry.register_entity(
                entity_id="entity:two",
                parent_runtime_id=self.project_runtime_id,
                owner=self.owner,
                retry_key="retry:shared",
            )
        with self.assertRaisesRegex(ValueError, "entity.*registration"):
            self.registry.register_entity(
                entity_id="entity:one",
                parent_runtime_id=self.project_runtime_id,
                owner=self.owner,
                retry_key="retry:different",
            )
        self.assertEqual(self.runtime_count("entity:one"), 1)

    def test_uncertain_owner_identity_conflict_refuses_runtime_publication(self) -> None:
        entity_id = "entity:owner-conflict"
        retry_key = self.crash_at("before-owner-commit", entity_id)
        self.owner.entities[entity_id] = OwnerRecord(
            entity_id=entity_id,
            owner_ref="owner:different",
            version="version:foreign",
        )

        with self.assertRaisesRegex(ValueError, "conflicting entity identity"):
            self.registry.reconcile_registration(retry_key, self.owner)

        self.assertEqual(self.runtime_count(entity_id), 0)
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.OWNER_UNCERTAIN.value
        )

    def test_local_owner_and_confirmation_share_one_transaction(self) -> None:
        owner = LocalOwnerAdapter(self.store, owner_ref="owner:local")
        entity_id = "entity:local"
        retry_key = f"create:{entity_id}"

        def checkpoint(boundary: str) -> None:
            if boundary == "after-owner-confirmed":
                raise InjectedCrash(boundary)

        with patch(
            "counterfoil_session.runtime_registry._registration_checkpoint",
            side_effect=checkpoint,
        ):
            with self.assertRaisesRegex(InjectedCrash, "after-owner-confirmed"):
                self.registry.register_entity(
                    entity_id=entity_id,
                    parent_runtime_id=self.project_runtime_id,
                    owner=owner,
                    retry_key=retry_key,
                )
        with self.store.transaction() as database:
            local = database.execute(
                "SELECT version FROM runtime_local_owner_entities WHERE entity_id=?",
                (entity_id,),
            ).fetchone()
        self.assertIsNotNone(local)
        self.assertEqual(
            self.registration_state(retry_key), RegistrationState.OWNER_CONFIRMED.value
        )
        recovered = self.registry.reconcile_registration(retry_key, owner)
        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)

    def test_discovered_external_owner_is_read_only_without_explicit_operations(self) -> None:
        adapter = ReadOnlyOwnerAdapter(
            owner_ref="owner:discovered",
            lookup=lambda entity_id: None,
        )
        request = OwnerCreateRequest(
            entity_id="entity:read-only",
            runtime_id=runtime_id_for("project-one", "entity:read-only"),
            owner_ref=adapter.owner_ref,
            retry_key="create:read-only",
        )
        self.assertIsNone(adapter.lookup_entity(request.entity_id))
        with self.assertRaisesRegex(ValueError, "does not grant mutation"):
            adapter.commit_create(request)
        with self.assertRaisesRegex(ValueError, "does not grant mutation"):
            adapter.request_edit(
                entity_id=request.entity_id,
                expected_version="version:1",
                change={"title": "changed"},
                retry_key="edit:read-only",
            )

    def test_incomplete_published_runtime_refuses_work_and_structure_until_reconciled(
        self,
    ) -> None:
        entity_id = "entity:incomplete-work"
        retry_key = self.crash_at("after-runtime-insertion", entity_id)
        runtime_id = runtime_id_for("project-one", entity_id)
        revision = self.registry.structural_revision()

        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            self.registry.children_page(runtime_id, None, 10)
        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            self.registry.reparent(runtime_id, self.project_runtime_id, revision)
        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            self.registry.tombstone(runtime_id, expected_structural_revision=revision)
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='tombstoned' WHERE runtime_id=?",
                (runtime_id,),
            )
            database.execute(
                "UPDATE runtime_structure SET tombstoned=1 WHERE child_runtime_id=?",
                (runtime_id,),
            )
        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            self.registry.restore(runtime_id, expected_structural_revision=revision)
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_entities SET state='active' WHERE runtime_id=?",
                (runtime_id,),
            )
            database.execute(
                "UPDATE runtime_structure SET tombstoned=0 WHERE child_runtime_id=?",
                (runtime_id,),
            )

        self.assertEqual(self.registry.structural_revision(), revision)
        recovered = self.registry.reconcile_registration(retry_key, self.owner)
        self.assertEqual(recovered.state, RegistrationState.RUNTIME_REGISTERED)
        self.assertEqual(
            self.registry.require_registered(runtime_id).address.runtime_id,
            runtime_id,
        )

    def test_incomplete_runtime_cannot_be_a_reparent_target(self) -> None:
        child = self.register("entity:terminal-child")
        retry_key = self.crash_at("after-runtime-insertion", "entity:incomplete-parent")
        parent_runtime_id = runtime_id_for("project-one", "entity:incomplete-parent")

        with self.assertRaisesRegex(ValueError, "registration is incomplete"):
            self.registry.reparent(
                child.runtime.runtime_id,
                parent_runtime_id,
                self.registry.structural_revision(),
            )

        self.registry.reconcile_registration(retry_key, self.owner)
        changed = self.registry.reparent(
            child.runtime.runtime_id,
            parent_runtime_id,
            self.registry.structural_revision(),
        )
        self.assertEqual(changed, self.registry.structural_revision())

    def test_active_external_reconciliation_lease_allows_only_one_owner_commit(self) -> None:
        owner = RacingOwner()
        first = RuntimeRegistry(RuntimeStore(self.path, "project-one", "replica-one"))
        second = RuntimeRegistry(RuntimeStore(self.path, "project-one", "replica-one"))

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            winner = executor.submit(
                first.register_entity,
                entity_id="entity:leased",
                parent_runtime_id=self.project_runtime_id,
                owner=owner,
                retry_key="create:leased",
            )
            self.assertTrue(owner.first_commit_started.wait(timeout=2))
            same_registry_loser = executor.submit(
                first.reconcile_registration, "create:leased", owner
            )
            with self.assertRaisesRegex(ValueError, "already claimed"):
                same_registry_loser.result(timeout=2)
            loser = executor.submit(second.reconcile_registration, "create:leased", owner)
            with self.assertRaisesRegex(ValueError, "already claimed"):
                loser.result(timeout=2)
            self.assertEqual(owner.commit_count, 1)
            owner.release_first_commit.set()
            self.assertEqual(
                winner.result(timeout=2).state,
                RegistrationState.RUNTIME_REGISTERED,
            )

    def test_stale_lease_loser_cannot_overwrite_different_confirmed_owner_version(
        self,
    ) -> None:
        owner = RacingOwner()
        first = RuntimeRegistry(RuntimeStore(self.path, "project-one", "replica-one"))
        second = RuntimeRegistry(RuntimeStore(self.path, "project-one", "replica-one"))

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            stale = executor.submit(
                first.register_entity,
                entity_id="entity:stale-lease",
                parent_runtime_id=self.project_runtime_id,
                owner=owner,
                retry_key="create:stale-lease",
            )
            self.assertTrue(owner.first_commit_started.wait(timeout=2))
            with self.store.transaction(write=True) as database:
                database.execute(
                    "UPDATE runtime_registration_claims SET lease_expires_at=0 "
                    "WHERE retry_key='create:stale-lease'"
                )
            recovered = executor.submit(
                second.reconcile_registration, "create:stale-lease", owner
            )
            self.assertEqual(
                recovered.result(timeout=2).state,
                RegistrationState.RUNTIME_REGISTERED,
            )
            owner.release_first_commit.set()
            with self.assertRaisesRegex(ValueError, "confirmed owner identity/version"):
                stale.result(timeout=2)

        resolved = self.registry.require_registered(
            runtime_id_for("project-one", "entity:stale-lease")
        )
        self.assertEqual(resolved.owner_version, "version:2")

    def test_invalid_parent_refuses_before_owner_or_registration_side_effect(self) -> None:
        for parent_runtime_id in ("runtime:missing",):
            with self.subTest(parent=parent_runtime_id):
                with self.assertRaisesRegex(ValueError, "Unknown parent runtime"):
                    self.registry.register_entity(
                        entity_id="entity:unknown-parent",
                        parent_runtime_id=parent_runtime_id,
                        owner=self.owner,
                        retry_key="create:unknown-parent",
                    )
        parent = self.register("entity:tombstoned-parent")
        self.registry.tombstone(
            parent.runtime.runtime_id,
            expected_structural_revision=self.registry.structural_revision(),
        )
        with self.assertRaisesRegex(ValueError, "Parent runtime is tombstoned"):
            self.registry.register_entity(
                entity_id="entity:tombstoned-child",
                parent_runtime_id=parent.runtime.runtime_id,
                owner=self.owner,
                retry_key="create:tombstoned-child",
            )

        self.assertNotIn("entity:unknown-parent", self.owner.entities)
        self.assertNotIn("entity:tombstoned-child", self.owner.entities)
        with self.store.transaction() as database:
            count = database.execute(
                "SELECT count(*) FROM runtime_registrations "
                "WHERE entity_id IN ('entity:unknown-parent','entity:tombstoned-child')"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_parent_tombstone_is_fenced_while_child_registration_is_nonterminal(
        self,
    ) -> None:
        parent = self.register("entity:fenced-parent")
        prepared = threading.Event()
        release = threading.Event()

        def checkpoint(boundary: str) -> None:
            if boundary == "after-prepared":
                prepared.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("test checkpoint timed out")

        with patch(
            "counterfoil_session.runtime_registry._registration_checkpoint",
            side_effect=checkpoint,
        ):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                registration = executor.submit(
                    self.registry.register_entity,
                    entity_id="entity:fenced-child",
                    parent_runtime_id=parent.runtime.runtime_id,
                    owner=self.owner,
                    retry_key="create:fenced-child",
                )
                self.assertTrue(prepared.wait(timeout=2))
                revision = self.registry.structural_revision()
                with self.assertRaisesRegex(ValueError, "nonterminal registration"):
                    self.registry.tombstone(
                        parent.runtime.runtime_id,
                        expected_structural_revision=revision,
                    )
                self.assertEqual(self.registry.structural_revision(), revision)
                release.set()
                self.assertEqual(
                    registration.result(timeout=2).state,
                    RegistrationState.RUNTIME_REGISTERED,
                )

    def test_project_loader_refuses_missing_or_malformed_cutover_before_registry_write(
        self,
    ) -> None:
        for number, mutation in enumerate(("missing", "malformed")):
            with self.subTest(mutation=mutation):
                selected = self.root / f"invalid-cutover-{number}"
                selected.mkdir()
                project.initialize(selected)
                load_or_create_replica(selected)
                sessions = self.root / f"invalid-cutover-sessions-{number}"
                preview = preview_runtime_migration(selected, sessions)
                apply_runtime_migration(selected, preview["expected_digest"], sessions)
                database_path = selected / ".counterfoil/state/runtime-v2.db"
                with closing(sqlite3.connect(database_path)) as database, database:
                    if mutation == "missing":
                        database.execute(
                            "DELETE FROM runtime_meta WHERE key='migration_receipt'"
                        )
                    else:
                        database.execute(
                            "UPDATE runtime_meta SET value='{not-json' "
                            "WHERE key='migration_receipt'"
                        )

                with self.assertRaisesRegex(ValueError, "durable cutover"):
                    project.load_runtime_registry(selected)

                with closing(sqlite3.connect(database_path)) as database:
                    created = database.execute(
                        "SELECT count(*) FROM sqlite_master "
                        "WHERE type='table' AND name='runtime_registry_state'"
                    ).fetchone()[0]
                self.assertEqual(created, 0)


if __name__ == "__main__":
    unittest.main()
