"""Managed work-session lifecycle and private journal boundary checks."""

from __future__ import annotations

import concurrent.futures
import json
import multiprocessing
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import counterfoil_session.work_session_store as journal_module
from counterfoil_session.work_session import (
    LifecycleEvent,
    WorkSessionIdentity,
    WorkSessionState,
)
from counterfoil_session.work_session_store import (
    LifecycleConflict,
    LifecycleIntegrityError,
    RetryConflict,
    WorkSessionStore,
)

REQUEST_DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64


def _append_in_process(root: str, work_session_id: str, expected: int, key: str) -> str:
    store = WorkSessionStore(Path(root))
    try:
        store.append(
            work_session_id,
            expected_revision=expected,
            kind="provisioning",
            request_digest=REQUEST_DIGEST,
            retry_key=key,
        )
    except LifecycleConflict:
        return "conflict"
    return "saved"


class WorkSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.project = self.root / "project"
        self.project.mkdir()
        self.identity = WorkSessionIdentity(
            work_session_id="work-123",
            project_id="2d2c9b91-5133-47f3-b21a-3043635a7387",
            project_path=str(self.project),
            work_ref="file:work/example.json",
            integration_ref="refs/heads/main",
            publication="local-only",
            remote=None,
        )
        self.store = WorkSessionStore(self.state)

    def _create(self) -> LifecycleEvent:
        return self.store.create(
            self.identity, request_digest=REQUEST_DIGEST, retry_key="create-1"
        )

    def _append(self, kind: str, expected: int, **kwargs: object) -> LifecycleEvent:
        return self.store.append(
            self.identity.work_session_id,
            expected_revision=expected,
            kind=kind,
            request_digest=OTHER_DIGEST,
            retry_key=f"{kind}-{expected}",
            **kwargs,
        )

    def test_every_local_only_transition_has_one_exact_state(self) -> None:
        first = self._create()
        self.assertEqual(first.kind, "planned")
        self.assertEqual(
            self.store.read(self.identity.work_session_id).state, WorkSessionState.PLANNED
        )
        for revision, (kind, state) in enumerate(
            (
                ("provisioning", WorkSessionState.PROVISIONING),
                ("active", WorkSessionState.ACTIVE),
                ("quiescing", WorkSessionState.QUIESCING),
                ("ready", WorkSessionState.READY),
                ("integrating", WorkSessionState.INTEGRATING),
                ("candidate-ready", WorkSessionState.CANDIDATE_READY),
                ("integrated-local", WorkSessionState.INTEGRATED_LOCAL),
                ("finished", WorkSessionState.FINISHED),
            ),
            start=1,
        ):
            event = self._append(kind, revision)
            view = self.store.read(self.identity.work_session_id)
            self.assertEqual(
                (event.revision, view.revision, view.state), (revision + 1, revision + 1, state)
            )
        self.assertEqual(len(self.store.read(self.identity.work_session_id).events), 9)

    def test_managed_launch_phases_require_ordered_active_lifecycle(self) -> None:
        self._create()
        with self.assertRaises(ValueError):
            self._append("work-session-started", 1)
        self._append("provisioning", 1)
        self._append("active", 2)
        with self.assertRaises(ValueError):
            self._append("loadout-pinned", 3)
        self._append("work-session-started", 3)
        with self.assertRaises(ValueError):
            self._append("launch-reserved", 4)
        self._append("loadout-pinned", 4)
        self._append("launch-reserved", 5)
        self._append("launch-rendered", 6)
        self._append("spawn-requested", 7)
        self._append("provider-spawned", 8)
        with self.assertRaises(ValueError):
            self._append("provider-spawned", 9)

    def test_no_process_failure_is_bound_and_terminal_for_the_launch_only(self) -> None:
        self._create()
        self._append("provisioning", 1)
        self._append("active", 2)
        phases = (
            "work-session-started",
            "loadout-pinned",
            "launch-reserved",
            "launch-rendered",
            "spawn-requested",
        )
        for revision, phase in enumerate(phases, 3):
            self._append(
                phase,
                revision,
                payload={"launch_id": "launch", "command_digest": REQUEST_DIGEST},
            )
        failure = {
            "launch_id": "launch",
            "saved_session_id": "saved",
            "command_digest": REQUEST_DIGEST,
            "no_process": True,
            "error_type": "FileNotFoundError",
            "errno": 2,
        }
        with self.assertRaises(ValueError):
            self._append("spawn-failed", 8, payload=failure | {"command_digest": OTHER_DIGEST})
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 8)
        self._append("spawn-failed", 8, payload=failure)
        for phase in ("provider-spawned", "spawn-failed"):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                self._append(phase, 9, payload=failure)
        self._append("quiescing", 9)
        self.assertEqual(
            self.store.read(self.identity.work_session_id).state, WorkSessionState.QUIESCING
        )

    def test_remote_required_requires_publishing_edge(self) -> None:
        identity = WorkSessionIdentity.from_dict(
            self.identity.as_dict() | {"publication": "remote-required", "remote": "origin"}
        )
        self.store.create(identity, request_digest=REQUEST_DIGEST, retry_key="create-1")
        for revision, kind in enumerate(
            ("provisioning", "active", "quiescing", "ready", "integrating", "candidate-ready"),
            1,
        ):
            self._append(kind, revision)
        with self.assertRaises(ValueError):
            self._append("integrated-local", 7)
        self._append("publishing", 7)
        self._append("integrated-local", 8)
        self._append("finished", 9)
        self.assertEqual(
            self.store.read(identity.work_session_id).state, WorkSessionState.FINISHED
        )

    def test_skipped_reversed_and_terminal_transitions_are_refused(self) -> None:
        self._create()
        for kind in ("active", "ready", "finished", "publishing"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self._append(kind, 1)
        self._append("provisioning", 1)
        with self.assertRaises(ValueError):
            self._append("planned", 2)
        self._append("abandoned", 2)
        with self.assertRaises(ValueError):
            self._append("finished", 3)
        self.assertEqual(
            self.store.read(self.identity.work_session_id).state, WorkSessionState.ABANDONED
        )

    def test_blocker_and_recovery_events_never_advance_success(self) -> None:
        self._create()
        self._append("provisioning", 1)
        self._append("active", 2)
        self._append("blocked-active", 3)
        self.assertEqual(
            self.store.read(self.identity.work_session_id).blocker, "blocked-active"
        )
        with self.assertRaises(ValueError):
            self._append("quiescing", 4)
        self._append("blocker-cleared", 4)
        self._append("recovery-required", 5)
        view = self.store.read(self.identity.work_session_id)
        self.assertEqual(view.state, WorkSessionState.ACTIVE)
        self.assertTrue(view.recovery_required)
        self.assertEqual(
            [item.identity.work_session_id for item in self.store.recoverable()], ["work-123"]
        )
        with self.assertRaises(ValueError):
            self._append("quiescing", 6)
        self._append("recovered", 6)
        self._append("quiescing", 7)
        self.assertEqual(
            self.store.read(self.identity.work_session_id).state, WorkSessionState.QUIESCING
        )

    def test_blocked_attempt_can_be_explicitly_abandoned(self) -> None:
        self._create()
        self._append("blocked-active", 1)
        self._append("abandoned", 2)
        view = self.store.read(self.identity.work_session_id)
        self.assertEqual(view.state, WorkSessionState.ABANDONED)
        self.assertNotIn(view, self.store.recoverable())

    def test_abandoned_attempt_rejects_blocker_clear(self) -> None:
        self._create()
        self._append("blocked-active", 1)
        self._append("abandoned", 2)
        with self.assertRaises(ValueError):
            self._append("blocker-cleared", 3)
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 3)

    def test_abandoned_attempt_rejects_recovery_clear(self) -> None:
        self._create()
        self._append("recovery-required", 1)
        self._append("abandoned", 2)
        with self.assertRaises(ValueError):
            self._append("recovered", 3)
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 3)

    def test_identity_and_event_json_are_exact_and_digest_checked(self) -> None:
        first = self._create()
        self.assertEqual(WorkSessionIdentity.from_dict(self.identity.as_dict()), self.identity)
        self.assertEqual(LifecycleEvent.from_json(first.to_json()), first)
        self.assertEqual(first.sequence, 1)
        self.assertEqual(first.previous_digest, "0" * 64)
        self.assertRegex(first.digest, r"^[0-9a-f]{64}$")
        self.assertTrue(first.at.endswith("+00:00"))
        self.assertEqual(
            set(first.as_dict()),
            {
                "schema",
                "work_session_id",
                "sequence",
                "previous_digest",
                "revision",
                "kind",
                "request_digest",
                "retry_key",
                "at",
                "payload",
                "digest",
            },
        )
        with self.assertRaises(ValueError):
            LifecycleEvent.from_dict(first.as_dict() | {"invented": 1})
        with self.assertRaises(ValueError):
            LifecycleEvent.from_dict(first.as_dict() | {"digest": "F" * 64})
        with self.assertRaises(ValueError):
            WorkSessionIdentity.from_dict(self.identity.as_dict() | {"invented": 1})

    def test_invalid_timestamp_payload_id_and_path_are_refused(self) -> None:
        first = self._create()
        for timestamp in ("2026-09-23T00:00:00+03:00", "2026-09-23", "bad"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                LifecycleEvent.from_dict(first.as_dict() | {"at": timestamp})
        for replacement in ("../escape", "x" * 81):
            with self.subTest(id=replacement), self.assertRaises(ValueError):
                WorkSessionIdentity.from_dict(
                    self.identity.as_dict() | {"work_session_id": replacement}
                )
        for replacement in ("relative/path", "/tmp/../escape", "/" + "x" * 4097):
            with self.subTest(path=replacement[:20]), self.assertRaises(ValueError):
                WorkSessionIdentity.from_dict(
                    self.identity.as_dict() | {"project_path": replacement}
                )
        with self.assertRaises(ValueError):
            self._append("launch-association", 1, payload={"large": "x" * 70_000})
        for changed in ({"publication": []}, {"remote": ["origin"]}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                WorkSessionIdentity.from_dict(self.identity.as_dict() | changed)
        with self.assertRaises(ValueError):
            LifecycleEvent.from_dict(first.as_dict() | {"kind": []})

    def test_identity_accepts_policy_valid_git_names_and_rejects_unsafe_names(self) -> None:
        valid = WorkSessionIdentity.from_dict(
            self.identity.as_dict() | {"integration_ref": "refs/heads/release/a+b"}
        )
        self.assertEqual(valid.integration_ref, "refs/heads/release/a+b")
        for integration_ref in (
            "refs/heads/.hidden",
            "refs/heads/a//b",
            "refs/heads/a.lock",
            "refs/heads/a/b.lock",
            "refs/heads/" + "a" * 245,
        ):
            with self.subTest(ref=integration_ref), self.assertRaises(ValueError):
                WorkSessionIdentity.from_dict(
                    self.identity.as_dict() | {"integration_ref": integration_ref}
                )
        for remote in ("name..name", "name.lock", "x" * 65):
            with self.subTest(remote=remote), self.assertRaises(ValueError):
                WorkSessionIdentity.from_dict(
                    self.identity.as_dict()
                    | {"publication": "remote-required", "remote": remote}
                )

    def test_create_is_exclusive_but_exact_retry_replays_original(self) -> None:
        first = self._create()
        self.assertEqual(self._create(), first)
        with self.assertRaises(RetryConflict):
            self.store.create(self.identity, request_digest=OTHER_DIGEST, retry_key="create-1")
        with self.assertRaises(LifecycleConflict):
            self.store.create(
                self.identity, request_digest=REQUEST_DIGEST, retry_key="other-create"
            )

    def test_one_expected_revision_wins_and_retry_content_is_exact(self) -> None:
        self._create()

        def append(key: str) -> str:
            try:
                self.store.append(
                    self.identity.work_session_id,
                    expected_revision=1,
                    kind="provisioning",
                    request_digest=OTHER_DIGEST,
                    retry_key=key,
                )
            except LifecycleConflict:
                return "conflict"
            return "saved"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(append, ("one", "two"))), ["saved", "conflict"])
        winner = self.store.read(self.identity.work_session_id).events[-1]
        self.assertEqual(
            self.store.append(
                self.identity.work_session_id,
                expected_revision=1,
                kind="provisioning",
                request_digest=OTHER_DIGEST,
                retry_key=winner.retry_key,
            ),
            winner,
        )
        with self.assertRaises(RetryConflict):
            self.store.append(
                self.identity.work_session_id,
                expected_revision=1,
                kind="active",
                request_digest=OTHER_DIGEST,
                retry_key=winner.retry_key,
            )
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 2)

    def test_exact_retry_replays_nested_json_payload(self) -> None:
        self._create()
        payload = {"workers": [{"id": "one", "args": ["a", "b"]}]}
        receipt = self._append("launch-association", 1, payload=payload)
        replay = self.store.append(
            self.identity.work_session_id,
            expected_revision=1,
            kind="launch-association",
            request_digest=OTHER_DIGEST,
            retry_key="launch-association-1",
            payload=payload,
        )
        self.assertEqual(replay, receipt)
        with self.assertRaises(RetryConflict):
            self.store.append(
                self.identity.work_session_id,
                expected_revision=1,
                kind="launch-association",
                request_digest=OTHER_DIGEST,
                retry_key="launch-association-1",
                payload={"workers": [{"id": "two", "args": ["a", "b"]}]},
            )

    def test_process_race_has_one_winner(self) -> None:
        self._create()
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=2, mp_context=multiprocessing.get_context("spawn")
        ) as pool:
            results = list(
                pool.map(
                    _append_in_process,
                    (str(self.state),) * 2,
                    (self.identity.work_session_id,) * 2,
                    (1, 1),
                    ("process-one", "process-two"),
                )
            )
        self.assertCountEqual(results, ["saved", "conflict"])

    def test_files_are_private_ordered_and_generation_advances_after_publish(self) -> None:
        first = self._create()
        events = self.state / "work-sessions" / self.identity.work_session_id / "events"
        self.assertEqual(sorted(p.name for p in events.iterdir()), ["00000001.json"])
        self.assertEqual(stat.S_IMODE(events.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((events / "00000001.json").stat().st_mode), 0o600)
        self.assertEqual(self.store.generation(), 1)
        second = self._append("provisioning", 1)
        self.assertEqual(second.previous_digest, first.digest)
        self.assertEqual(self.store.generation(), 2)
        self.assertEqual(
            [view.identity.work_session_id for view in self.store.list()], ["work-123"]
        )

    def test_list_and_recoverable_are_empty_before_first_creation(self) -> None:
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.recoverable(), [])
        self.assertFalse(self.state.exists())

    def test_symlinked_journal_cannot_hide_as_absent_generation(self) -> None:
        self.state.mkdir(mode=0o700)
        (self.state / "work-sessions").symlink_to(
            self.root / "missing-target", target_is_directory=True
        )
        with self.assertRaises(LifecycleIntegrityError):
            self.store.generation()

    def test_directory_is_fsynced_before_generation_advances(self) -> None:
        self._create()
        import counterfoil_session.work_session_store as module

        actual_fsync = os.fsync
        observed: list[str] = []
        actual_advance = module.WorkSessionStore._advance_generation

        def track_fsync(fd: int) -> None:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                observed.append("dir-sync")
            actual_fsync(fd)

        def track_advance(store: WorkSessionStore) -> None:
            observed.append("generation")
            actual_advance(store)

        with (
            patch.object(module.os, "fsync", side_effect=track_fsync),
            patch.object(module.WorkSessionStore, "_advance_generation", track_advance),
        ):
            self._append("provisioning", 1)
        self.assertIn("dir-sync", observed)
        self.assertLess(observed.index("dir-sync"), observed.index("generation"))

    def test_new_journal_directories_are_synced_before_first_receipt_returns(self) -> None:
        import counterfoil_session.work_session_store as module

        actual_fsync = os.fsync
        synced_directories: list[int] = []

        def track_fsync(fd: int) -> None:
            metadata = os.fstat(fd)
            if stat.S_ISDIR(metadata.st_mode):
                synced_directories.append(metadata.st_ino)
            actual_fsync(fd)

        with patch.object(module.os, "fsync", side_effect=track_fsync):
            self._create()
        self.assertGreaterEqual(len(set(synced_directories)), 4)

    def test_orphan_partial_stage_and_crash_before_publish_do_not_advance(self) -> None:
        self._create()
        events = self.state / "work-sessions" / self.identity.work_session_id / "events"
        (events / ".stage-orphan.json").write_text('{"partial":')
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 1)
        with patch.object(self.store, "_publish_staged", side_effect=OSError("crash")):
            with self.assertRaisesRegex(OSError, "crash"):
                self._append("provisioning", 1)
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 1)
        self.assertEqual(self.store.generation(), 1)
        self.assertEqual(
            [view.identity.work_session_id for view in self.store.recoverable()], ["work-123"]
        )
        self._append("provisioning", 1)
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 2)

    def test_interrupted_first_event_is_inert_and_exact_retry_creates_it(self) -> None:
        with patch.object(self.store, "_publish_staged", side_effect=OSError("crash")):
            with self.assertRaisesRegex(OSError, "crash"):
                self._create()
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.recoverable(), [])
        self.assertEqual(self.store.generation(), 0)
        first = self._create()
        self.assertEqual(first.sequence, 1)
        self.assertEqual(
            self.store.read(self.identity.work_session_id).state, WorkSessionState.PLANNED
        )
        self.assertEqual(self.store.generation(), 1)

    def test_interrupted_first_event_rejects_changed_retry(self) -> None:
        with patch.object(self.store, "_publish_staged", side_effect=OSError("crash")):
            with self.assertRaisesRegex(OSError, "crash"):
                self._create()
        with self.assertRaises(RetryConflict):
            self.store.create(self.identity, request_digest=OTHER_DIGEST, retry_key="create-1")
        self.assertEqual(self.store.list(), [])

    def test_retry_fsyncs_complete_unsynced_stage_before_linking_first_event(self) -> None:
        actual_fsync = os.fsync
        interrupted = False

        def fail_stage_sync(fd: int) -> None:
            nonlocal interrupted
            metadata = os.fstat(fd)
            stages = self.state.glob("work-sessions/*/events/.stage-*.json")
            event_stage = any(stage.stat().st_ino == metadata.st_ino for stage in stages)
            if stat.S_ISREG(metadata.st_mode) and event_stage and not interrupted:
                interrupted = True
                raise OSError("crash-before-stage-fsync")
            actual_fsync(fd)

        with patch(
            "counterfoil_session.work_session_store.os.fsync", side_effect=fail_stage_sync
        ):
            with self.assertRaisesRegex(OSError, "crash-before-stage-fsync"):
                self._create()
        events_dir = self.state / "work-sessions" / self.identity.work_session_id / "events"
        stage = next(events_dir.glob(".stage-*.json"))
        stage_inode = stage.stat().st_ino
        self.assertEqual(self.store.list(), [])

        actual_link = os.link
        order: list[str] = []

        def track_fsync(fd: int) -> None:
            if os.fstat(fd).st_ino == stage_inode:
                order.append("stage-fsync")
            actual_fsync(fd)

        def track_link(source: str, target: str, **kwargs: object) -> None:
            if target == "00000001.json":
                order.append("publish-link")
            actual_link(source, target, **kwargs)

        with (
            patch("counterfoil_session.work_session_store.os.fsync", side_effect=track_fsync),
            patch("counterfoil_session.work_session_store.os.link", side_effect=track_link),
        ):
            recovered = self._create()
        self.assertEqual(recovered.sequence, 1)
        self.assertIn("stage-fsync", order)
        self.assertLess(order.index("stage-fsync"), order.index("publish-link"))
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 1)

    def test_failed_recovered_stage_fsync_keeps_first_event_unpublished(self) -> None:
        with patch.object(self.store, "_publish_staged", side_effect=OSError("crash")):
            with self.assertRaisesRegex(OSError, "crash"):
                self._create()
        events_dir = self.state / "work-sessions" / self.identity.work_session_id / "events"
        stage_inode = next(events_dir.glob(".stage-*.json")).stat().st_ino
        actual_fsync = os.fsync

        def fail_recovered_sync(fd: int) -> None:
            if os.fstat(fd).st_ino == stage_inode:
                raise OSError("stage-sync-failed")
            actual_fsync(fd)

        with patch(
            "counterfoil_session.work_session_store.os.fsync", side_effect=fail_recovered_sync
        ):
            with self.assertRaisesRegex(OSError, "stage-sync-failed"):
                self._create()
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self._create().sequence, 1)

    def test_empty_uncommitted_id_directory_is_inert_and_retryable(self) -> None:
        with patch.object(self.store, "_events", side_effect=OSError("early crash")):
            with self.assertRaisesRegex(OSError, "early crash"):
                self._create()
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.generation(), 0)
        self.assertEqual(self._create().sequence, 1)

    def test_retry_syncs_existing_uncommitted_id_before_publication(self) -> None:
        self.state.mkdir(mode=0o700)
        journal = self.state / "work-sessions"
        journal.mkdir(mode=0o700)
        (journal / self.identity.work_session_id).mkdir(mode=0o700)
        journal_inode = journal.stat().st_ino
        synced: list[int] = []
        actual_fsync = os.fsync

        def track_fsync(fd: int) -> None:
            synced.append(os.fstat(fd).st_ino)
            actual_fsync(fd)

        with patch("counterfoil_session.work_session_store.os.fsync", side_effect=track_fsync):
            with patch.object(self.store, "_advance_generation", side_effect=OSError("index")):
                self._create()
        self.assertIn(journal_inode, synced)

    def test_committed_event_survives_index_failure(self) -> None:
        self._create()
        with patch.object(
            self.store, "_advance_generation", side_effect=OSError("index crash")
        ):
            receipt = self._append("provisioning", 1)
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 2)
        self.assertEqual(self.store.generation(), 1)
        replay = self.store.append(
            self.identity.work_session_id,
            expected_revision=1,
            kind="provisioning",
            request_digest=OTHER_DIGEST,
            retry_key="provisioning-1",
        )
        self.assertEqual(replay, receipt)
        self.assertEqual(self.store.generation(), 2)

    def test_generation_increment_crash_does_not_double_count_on_exact_retry(self) -> None:
        self._create()
        actual_unlink = os.unlink

        def crash_before_marker_removal(name: str, **kwargs: object) -> None:
            if name == ".generation-pending":
                raise OSError("index committed before marker cleanup")
            actual_unlink(name, **kwargs)

        with patch.object(journal_module.os, "unlink", side_effect=crash_before_marker_removal):
            receipt = self._append("provisioning", 1)
        self.assertEqual(self.store.generation(), 2)
        self.assertTrue((self.state / "work-sessions/.generation-pending").exists())
        self.assertEqual(self._append("provisioning", 1), receipt)
        self.assertEqual(self.store.generation(), 2)
        self.assertFalse((self.state / "work-sessions/.generation-pending").exists())

    def test_corrupt_disposable_generation_is_rebuilt_after_commit(self) -> None:
        self._create()
        index = self.state / "work-sessions" / ".generation"
        index.write_text("not-json")
        receipt = self._append("provisioning", 1)
        self.assertEqual(receipt.revision, 2)
        self.assertEqual(self.store.generation(), 2)
        self.assertEqual(
            self.store.read(self.identity.work_session_id).state, WorkSessionState.PROVISIONING
        )

    def test_append_and_retry_read_only_the_selected_chain(self) -> None:
        self._create()
        for number in range(30):
            self.store.create(
                replace(self.identity, work_session_id=f"other-{number}"),
                request_digest=REQUEST_DIGEST,
                retry_key=f"create-other-{number}",
            )
        with patch.object(self.store, "_read_events", wraps=self.store._read_events) as reads:
            receipt = self._append("provisioning", 1)
        self.assertEqual(
            [call.args[1] for call in reads.call_args_list], [self.identity.work_session_id]
        )
        with patch.object(self.store, "_read_events", wraps=self.store._read_events) as reads:
            replay = self._append("provisioning", 1)
        self.assertEqual(replay, receipt)
        self.assertEqual(
            [call.args[1] for call in reads.call_args_list], [self.identity.work_session_id]
        )
        self.assertEqual(self.store.generation(), 32)

    def test_event_read_count_stays_bounded_across_retained_session_counts(self) -> None:
        for retained in (1, 20, 100):
            with self.subTest(retained=retained):
                store = WorkSessionStore(self.root / f"retained-{retained}")
                for number in range(retained):
                    identifier = f"session-{number}"
                    store.create(
                        replace(self.identity, work_session_id=identifier),
                        request_digest=REQUEST_DIGEST,
                        retry_key="create",
                    )
                    for revision in range(1, 10):
                        store.append(
                            identifier,
                            expected_revision=revision,
                            kind="start-plan",
                            request_digest=REQUEST_DIGEST,
                            retry_key=f"seed-{revision}",
                        )
                for retry in (False, True):
                    with patch.object(
                        journal_module, "_read_regular", wraps=journal_module._read_regular
                    ) as reads:
                        store.append(
                            "session-0",
                            expected_revision=10,
                            kind="start-plan",
                            request_digest=REQUEST_DIGEST,
                            retry_key="measured",
                        )
                    event_reads = [
                        call
                        for call in reads.call_args_list
                        if call.args[1][0].isdigit() and call.args[1].endswith(".json")
                    ]
                    self.assertEqual(len(event_reads), 11, (retained, retry))
                self.assertEqual(store.generation(), retained * 10 + 1)

    def test_damaged_generation_recovery_still_validates_unrelated_chains(self) -> None:
        self._create()
        unrelated = replace(self.identity, work_session_id="unrelated")
        self.store.create(unrelated, request_digest=REQUEST_DIGEST, retry_key="unrelated")
        (self.state / "work-sessions/unrelated/events/00000001.json").write_text("broken")
        (self.state / "work-sessions/.generation").write_text("damaged")
        with self.assertRaises(LifecycleIntegrityError):
            self._append("provisioning", 1)
        self.assertEqual(self.store.read(self.identity.work_session_id).revision, 1)

    def test_symlink_and_regular_file_substitution_are_refused(self) -> None:
        self._create()
        events = self.state / "work-sessions" / self.identity.work_session_id / "events"
        event = events / "00000001.json"
        original = event.read_bytes()
        event.unlink()
        (self.root / "outside").write_bytes(original)
        event.symlink_to(self.root / "outside")
        with self.assertRaises((ValueError, LifecycleIntegrityError)):
            self.store.read(self.identity.work_session_id)
        event.unlink()
        event.write_bytes(original)
        events.rename(events.with_name("events-old"))
        events.symlink_to(events.with_name("events-old"), target_is_directory=True)
        with self.assertRaises((ValueError, LifecycleIntegrityError)):
            self.store.append(
                self.identity.work_session_id,
                expected_revision=1,
                kind="provisioning",
                request_digest=OTHER_DIGEST,
                retry_key="unsafe",
            )

    def test_missing_or_corrupt_event_rejects_ordered_read(self) -> None:
        self._create()
        self._append("provisioning", 1)
        self._append("active", 2)
        events = self.state / "work-sessions" / self.identity.work_session_id / "events"
        second = events / "00000002.json"
        second.unlink()
        with self.assertRaises(LifecycleIntegrityError):
            self.store.read(self.identity.work_session_id)
        second.write_text("{}")
        with self.assertRaises(LifecycleIntegrityError):
            self.store.read(self.identity.work_session_id)

    def test_last_event_tamper_is_detected_without_a_successor(self) -> None:
        self._create()
        self._append("provisioning", 1)
        path = (
            self.state
            / "work-sessions"
            / self.identity.work_session_id
            / "events"
            / "00000002.json"
        )
        row = json.loads(path.read_text())
        row["kind"] = "finished"
        path.write_text(json.dumps(row))
        with self.assertRaises(LifecycleIntegrityError):
            self.store.read(self.identity.work_session_id)

    def test_missing_journal_is_unknown_session_but_symlink_stays_unsafe(self) -> None:
        self.state.mkdir(mode=0o700)
        with self.assertRaisesRegex(FileNotFoundError, "Session does not exist"):
            self.store.read(self.identity.work_session_id)
        (self.root / "elsewhere").mkdir(mode=0o700)
        (self.state / "work-sessions").symlink_to(self.root / "elsewhere")
        with self.assertRaisesRegex(
            LifecycleIntegrityError, "Unsafe lifecycle directory: work-sessions"
        ):
            self.store.read(self.identity.work_session_id)


if __name__ == "__main__":
    unittest.main()
