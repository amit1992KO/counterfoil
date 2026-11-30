"""Private append-only journal for managed work-session lifecycle evidence."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import threading
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .work_session import (
    GENESIS_DIGEST,
    LifecycleEvent,
    WorkSessionIdentity,
    WorkSessionState,
    WorkSessionView,
    derive_view,
    valid_work_session_id,
)

_LOCAL_LOCK_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[str, threading.RLock] = {}
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_EVENT_NAME = re.compile(r"[0-9]{8}\.json\Z")
_MAX_EVENT_BYTES = 70_000
_MAX_EVENTS = 100_000


class LifecycleConflict(ValueError):
    """The expected revision or exclusive work-session ID is no longer current."""


class RetryConflict(ValueError):
    """A retry key was already committed for different request bytes."""


class LifecycleIntegrityError(ValueError):
    """The authoritative event files are missing, malformed, or unsafe."""


def assert_work_session_writes_enabled() -> None:
    """Fail closed before managed lifecycle, Git, or launch side effects."""
    if os.environ.get("COUNTERFOIL_WORK_SESSION_WRITES") == "disabled":
        raise ValueError("managed-work-session-writes-disabled")


def _private_dir(fd: int, label: str) -> None:
    metadata = os.fstat(fd)
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o077:
        raise LifecycleIntegrityError(f"{label} must be a private directory")


def _open_existing_child_dir(parent_fd: int, name: str) -> int:
    """Open a child on the read path; a missing one is an unknown session."""
    try:
        return _open_child_dir(parent_fd, name)
    except LifecycleIntegrityError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise FileNotFoundError("Session does not exist") from exc
        raise


def _open_child_dir(parent_fd: int, name: str, *, create: bool = False) -> int:
    created = False
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
            created = True
        except FileExistsError:
            pass
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise LifecycleIntegrityError(f"Unsafe lifecycle directory: {name}") from exc
    try:
        _private_dir(fd, name)
    except BaseException:
        os.close(fd)
        raise
    if created:
        try:
            os.fsync(parent_fd)
        except BaseException:
            os.close(fd)
            raise
    return fd


def _read_regular(parent_fd: int, name: str, limit: int) -> bytes:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        raise LifecycleIntegrityError(f"Unsafe lifecycle file: {name}") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_mode & 0o077 or before.st_size > limit:
            raise LifecycleIntegrityError(f"Unsafe lifecycle file: {name}")
        data = os.read(fd, limit + 1)
        after = os.fstat(fd)
        if len(data) > limit or (before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            raise LifecycleIntegrityError(f"Lifecycle file changed while reading: {name}")
        return data
    finally:
        os.close(fd)


class WorkSessionStore:
    """One journal lock serializes CAS and publication across processes.

    Callers that also hold Git/project/checkout locks acquire them before this
    lock. This store never obtains a saved-session record or root lock itself.
    """

    def __init__(self, root: Path):
        self.root = root.expanduser().absolute()

    def _open_root(self, *, create: bool) -> int:
        created = False
        if create:
            created = not self.root.exists() and not self.root.is_symlink()
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(self.root, _DIR_FLAGS)
        except OSError as exc:
            raise LifecycleIntegrityError("Unsafe lifecycle state root") from exc
        try:
            _private_dir(fd, "Lifecycle state root")
        except BaseException:
            os.close(fd)
            raise
        if created:
            try:
                parent_fd = os.open(self.root.parent, _DIR_FLAGS)
                try:
                    os.fsync(parent_fd)
                finally:
                    os.close(parent_fd)
            except BaseException:
                os.close(fd)
                raise
        return fd

    @contextmanager
    def _journal(self, *, create: bool, write: bool) -> Iterator[int]:
        key = str(self.root)
        with _LOCAL_LOCK_GUARD:
            local = _LOCAL_LOCKS.setdefault(key, threading.RLock())
        with local:
            root_fd = self._open_root(create=create)
            try:
                journal_fd = (
                    _open_child_dir(root_fd, "work-sessions", create=True)
                    if create
                    else _open_existing_child_dir(root_fd, "work-sessions")
                )
                try:
                    fcntl.flock(journal_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
                    yield journal_fd
                finally:
                    os.close(journal_fd)
            finally:
                os.close(root_fd)

    @contextmanager
    def _events(
        self, journal_fd: int, work_session_id: str, *, create: bool = False
    ) -> Iterator[int]:
        if not valid_work_session_id(work_session_id):
            raise ValueError("Invalid work-session ID")
        session_fd = (
            _open_child_dir(journal_fd, work_session_id, create=True)
            if create
            else _open_existing_child_dir(journal_fd, work_session_id)
        )
        try:
            events_fd = _open_child_dir(session_fd, "events", create=create)
            try:
                yield events_fd
            finally:
                os.close(events_fd)
        finally:
            os.close(session_fd)

    @contextmanager
    def _optional_events(self, journal_fd: int, work_session_id: str) -> Iterator[int | None]:
        """An ID with no events directory has never committed an identity."""
        if not valid_work_session_id(work_session_id):
            raise ValueError("Invalid work-session ID")
        session_fd = _open_child_dir(journal_fd, work_session_id)
        try:
            try:
                events_fd = os.open("events", _DIR_FLAGS, dir_fd=session_fd)
            except FileNotFoundError:
                yield None
                return
            except OSError as exc:
                raise LifecycleIntegrityError("Unsafe lifecycle events directory") from exc
            try:
                _private_dir(events_fd, "Lifecycle events")
                yield events_fd
            finally:
                os.close(events_fd)
        finally:
            os.close(session_fd)

    @staticmethod
    def _numbered_names(events_fd: int) -> list[str]:
        return sorted(name for name in os.listdir(events_fd) if _EVENT_NAME.fullmatch(name))

    @staticmethod
    def _read_events(events_fd: int, work_session_id: str) -> tuple[LifecycleEvent, ...]:
        names = WorkSessionStore._numbered_names(events_fd)
        if not names or len(names) > _MAX_EVENTS:
            raise LifecycleIntegrityError("Work-session journal has no bounded event chain")
        events: list[LifecycleEvent] = []
        for sequence, name in enumerate(names, 1):
            if name != f"{sequence:08d}.json":
                raise LifecycleIntegrityError("Work-session event sequence has a gap")
            try:
                raw = _read_regular(events_fd, name, _MAX_EVENT_BYTES)
                event = LifecycleEvent.from_json(raw.decode("utf-8"))
            except (UnicodeError, ValueError) as exc:
                raise LifecycleIntegrityError(f"Invalid lifecycle event: {name}") from exc
            if event.sequence != sequence or event.work_session_id != work_session_id:
                raise LifecycleIntegrityError("Work-session event identity or order changed")
            events.append(event)
        try:
            derive_view(events)
        except ValueError as exc:
            raise LifecycleIntegrityError("Invalid lifecycle event chain") from exc
        return tuple(events)

    @staticmethod
    def _staged_first_event(
        events_fd: int, candidate: LifecycleEvent
    ) -> tuple[str, LifecycleEvent] | None:
        """Use a complete matching first stage; incomplete bytes have no authority."""
        names = sorted(
            name
            for name in os.listdir(events_fd)
            if name.startswith(".stage-") and name.endswith(".json")
        )
        if len(names) > 256:
            raise LifecycleIntegrityError("Too many uncommitted lifecycle stages")
        complete: list[tuple[str, LifecycleEvent]] = []
        for name in names:
            raw = _read_regular(events_fd, name, _MAX_EVENT_BYTES)
            try:
                staged = LifecycleEvent.from_json(raw.decode("utf-8"))
            except (UnicodeError, ValueError):
                continue  # A partial stage never acquires identity or retry authority.
            if staged.sequence != 1 or staged.kind != "planned":
                raise LifecycleIntegrityError("Uncommitted ID contains a noninitial event")
            if staged.work_session_id != candidate.work_session_id:
                raise LifecycleConflict(
                    "Uncommitted work-session ID belongs to another attempt"
                )
            if staged.retry_key != candidate.retry_key:
                raise LifecycleConflict("Uncommitted work-session ID has another retry key")
            replay = LifecycleEvent.new(
                work_session_id=candidate.work_session_id,
                sequence=1,
                previous_digest=GENESIS_DIGEST,
                kind="planned",
                request_digest=candidate.request_digest,
                retry_key=candidate.retry_key,
                payload=candidate.payload,
                at=staged.at,
            )
            if staged.digest != replay.digest:
                raise RetryConflict("Uncommitted work-session creation retry changed")
            complete.append((name, staged))
        if not complete:
            return None
        return min(complete, key=lambda row: (row[1].at, row[1].digest, row[0]))

    @staticmethod
    def _sync_recovered_stage(events_fd: int, stage_name: str, event: LifecycleEvent) -> None:
        """Sync the same validated regular stage before its publication link."""
        try:
            fd = os.open(stage_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=events_fd)
        except OSError as exc:
            raise LifecycleIntegrityError("Recovered lifecycle stage is unsafe") from exc
        try:
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_mode & 0o077
                or before.st_size > _MAX_EVENT_BYTES
            ):
                raise LifecycleIntegrityError("Recovered lifecycle stage is unsafe")
            if os.read(fd, _MAX_EVENT_BYTES + 1) != event.to_json().encode("utf-8"):
                raise LifecycleIntegrityError("Recovered lifecycle stage changed")
            os.fsync(fd)
            after = os.fstat(fd)
            named = os.stat(stage_name, dir_fd=events_fd, follow_symlinks=False)

            def pins(item: os.stat_result) -> tuple[int, int, int, int, int]:
                return (
                    item.st_dev,
                    item.st_ino,
                    item.st_mode,
                    item.st_size,
                    item.st_mtime_ns,
                )

            if pins(before) != pins(after) or pins(before) != pins(named):
                raise LifecycleIntegrityError("Recovered lifecycle stage changed")
        finally:
            os.close(fd)

    @staticmethod
    def _publish_staged(events_fd: int, stage_name: str, target_name: str) -> None:
        """Hard-link publication provides atomic no-replace semantics."""
        try:
            os.link(
                stage_name,
                target_name,
                src_dir_fd=events_fd,
                dst_dir_fd=events_fd,
                follow_symlinks=False,
            )
        except OSError as exc:
            raise LifecycleConflict(
                "Lifecycle event target already exists or is unavailable"
            ) from exc
        os.unlink(stage_name, dir_fd=events_fd)
        os.fsync(events_fd)

    def _publish_event(self, events_fd: int, event: LifecycleEvent) -> None:
        stage_name = f".stage-{uuid.uuid4().hex}.json"
        target_name = f"{event.sequence:08d}.json"
        try:
            os.stat(target_name, dir_fd=events_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise LifecycleConflict("Lifecycle event target already exists")
        fd = os.open(
            stage_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=events_fd,
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write(event.to_json().encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        # An interruption leaves an inert stage file. Readers use numbered files only.
        self._publish_staged(events_fd, stage_name, target_name)

    def generation(self) -> int:
        """Return the disposable change index; event files remain authoritative."""
        try:
            root_fd = self._open_root(create=False)
        except LifecycleIntegrityError:
            if not self.root.exists() and not self.root.is_symlink():
                return 0
            raise
        try:
            try:
                journal_fd = _open_child_dir(root_fd, "work-sessions")
            except LifecycleIntegrityError:
                journal = self.root / "work-sessions"
                if not journal.exists() and not journal.is_symlink():
                    return 0
                raise
            try:
                try:
                    raw = _read_regular(journal_fd, ".generation", 128)
                except LifecycleIntegrityError as exc:
                    if isinstance(exc.__cause__, FileNotFoundError):
                        return 0
                    raise
                try:
                    value = json.loads(raw)
                except (UnicodeError, ValueError) as exc:
                    raise LifecycleIntegrityError("Invalid lifecycle generation") from exc
                if type(value) is not int or value < 0:
                    raise LifecycleIntegrityError("Invalid lifecycle generation")
                return value
            finally:
                os.close(journal_fd)
        finally:
            os.close(root_fd)

    @staticmethod
    def _write_index(journal_fd: int, name: str, value: object) -> None:
        stage = f".generation-{uuid.uuid4().hex}"
        fd = os.open(
            stage,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=journal_fd,
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps(value).encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(stage, name, src_dir_fd=journal_fd, dst_dir_fd=journal_fd)
        os.fsync(journal_fd)

    @staticmethod
    def _generation_value(journal_fd: int) -> int | None:
        try:
            raw = _read_regular(journal_fd, ".generation", 128)
        except LifecycleIntegrityError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                return None
            raise
        try:
            value = json.loads(raw)
        except (UnicodeError, ValueError):
            return None
        return value if type(value) is int and value >= 0 else None

    def _rebuild_generation(self, journal_fd: int) -> int:
        """Explicitly recover a missing/damaged disposable index from truth."""
        published = 0
        for name in os.listdir(journal_fd):
            if not valid_work_session_id(name):
                continue
            with self._optional_events(journal_fd, name) as events_fd:
                if events_fd is not None and self._numbered_names(events_fd):
                    published += len(self._read_events(events_fd, name))
        self._write_index(journal_fd, ".generation", published)
        return published

    def _prepare_generation(self, journal_fd: int, event: LifecycleEvent) -> None:
        # Reconcile any prior crash before reserving this increment. The marker
        # is disposable, private and synced before numbered-file publication.
        try:
            os.stat(".generation-pending", dir_fd=journal_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            self._advance_generation()
        prior = self._generation_value(journal_fd)
        if prior is None:
            prior = self._rebuild_generation(journal_fd)
        self._write_index(
            journal_fd,
            ".generation-pending",
            {
                "before": prior,
                "work_session_id": event.work_session_id,
                "sequence": event.sequence,
            },
        )

    def _advance_generation(self) -> None:
        """Commit one pending increment; healthy exact retries perform no scan."""
        root_fd = self._open_root(create=False)
        try:
            journal_fd = _open_child_dir(root_fd, "work-sessions")
            try:
                generation = self._generation_value(journal_fd)
                try:
                    raw = _read_regular(journal_fd, ".generation-pending", 1024)
                except LifecycleIntegrityError as exc:
                    if not isinstance(exc.__cause__, FileNotFoundError):
                        raise
                    if generation is None:
                        self._rebuild_generation(journal_fd)
                    return
                try:
                    pending = json.loads(raw)
                    valid = (
                        type(pending) is dict
                        and set(pending) == {"before", "work_session_id", "sequence"}
                        and type(pending["before"]) is int
                        and pending["before"] >= 0
                        and valid_work_session_id(pending["work_session_id"])
                        and type(pending["sequence"]) is int
                        and 1 <= pending["sequence"] <= _MAX_EVENTS
                        and generation in (pending["before"], pending["before"] + 1)
                    )
                except (UnicodeError, ValueError, TypeError, KeyError):
                    valid = False
                if valid:
                    with self._optional_events(
                        journal_fd, pending["work_session_id"]
                    ) as events_fd:
                        committed = False
                        if events_fd is not None:
                            try:
                                _read_regular(
                                    events_fd,
                                    f"{pending['sequence']:08d}.json",
                                    _MAX_EVENT_BYTES,
                                )
                                committed = True
                            except LifecycleIntegrityError as exc:
                                if not isinstance(exc.__cause__, FileNotFoundError):
                                    raise
                        expected = pending["before"] + int(committed)
                        if generation != expected:
                            self._write_index(journal_fd, ".generation", expected)
                else:
                    self._rebuild_generation(journal_fd)
                os.unlink(".generation-pending", dir_fd=journal_fd)
                os.fsync(journal_fd)
            finally:
                os.close(journal_fd)
        finally:
            os.close(root_fd)

    def _repair_generation_after_commit(self) -> None:
        """Index failure cannot revoke an already fsynced numbered receipt."""
        try:
            self._advance_generation()
        except (OSError, LifecycleIntegrityError):
            pass

    def create(
        self,
        identity: WorkSessionIdentity,
        *,
        request_digest: str,
        retry_key: str,
        at: str | None = None,
    ) -> LifecycleEvent:
        """Create one planned receipt, or replay its exact committed request."""
        if not isinstance(identity, WorkSessionIdentity):
            raise ValueError("A work-session identity is required")
        if self.root.is_relative_to(Path(identity.project_path)):
            raise ValueError("Lifecycle state must be external to the project")
        event = LifecycleEvent.new(
            work_session_id=identity.work_session_id,
            sequence=1,
            previous_digest=GENESIS_DIGEST,
            kind="planned",
            request_digest=request_digest,
            retry_key=retry_key,
            payload={"identity": identity.as_dict()},
            at=at,
        )
        with self._journal(create=True, write=True) as journal_fd:
            try:
                os.mkdir(identity.work_session_id, 0o700, dir_fd=journal_fd)
                os.fsync(journal_fd)
            except FileExistsError:
                # A prior process may have died before syncing this ID entry.
                os.fsync(journal_fd)
            with self._events(journal_fd, identity.work_session_id, create=True) as events_fd:
                if self._numbered_names(events_fd):
                    existing = self._read_events(events_fd, identity.work_session_id)[0]
                    if existing.retry_key != retry_key:
                        raise LifecycleConflict("Work-session ID already exists")
                    if (
                        existing.request_digest != request_digest
                        or existing.payload["identity"] != identity.as_dict()
                    ):
                        raise RetryConflict("Work-session creation retry changed")
                    os.fsync(events_fd)
                    self._repair_generation_after_commit()
                    return existing
                staged = self._staged_first_event(events_fd, event)
                self._prepare_generation(journal_fd, event)
                if staged is None:
                    self._publish_event(events_fd, event)
                else:
                    stage_name, event = staged
                    self._sync_recovered_stage(events_fd, stage_name, event)
                    self._publish_staged(events_fd, stage_name, "00000001.json")
            self._repair_generation_after_commit()
            return event

    def append(
        self,
        work_session_id: str,
        *,
        expected_revision: int,
        kind: str,
        request_digest: str,
        retry_key: str,
        payload: Mapping[str, Any] | None = None,
        at: str | None = None,
    ) -> LifecycleEvent:
        """Append one revision after exact CAS, or replay a matching retry."""
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("Invalid expected lifecycle revision")
        supplied_payload = {} if payload is None else payload
        with self._journal(create=False, write=True) as journal_fd:
            with self._events(journal_fd, work_session_id) as events_fd:
                events = self._read_events(events_fd, work_session_id)
                for prior in events:
                    if prior.retry_key != retry_key:
                        continue
                    replay = LifecycleEvent.new(
                        work_session_id=work_session_id,
                        sequence=prior.sequence,
                        previous_digest=prior.previous_digest,
                        kind=kind,
                        request_digest=request_digest,
                        retry_key=retry_key,
                        payload=supplied_payload,
                        at=prior.at,
                    )
                    if (
                        prior.revision - 1 == expected_revision
                        and prior.digest == replay.digest
                    ):
                        os.fsync(events_fd)
                        self._repair_generation_after_commit()
                        return prior
                    raise RetryConflict("Lifecycle retry key was used for a changed request")
                if len(events) != expected_revision:
                    raise LifecycleConflict("Lifecycle revision changed")
                event = LifecycleEvent.new(
                    work_session_id=work_session_id,
                    sequence=expected_revision + 1,
                    previous_digest=events[-1].digest,
                    kind=kind,
                    request_digest=request_digest,
                    retry_key=retry_key,
                    payload=supplied_payload,
                    at=at,
                )
                derive_view((*events, event))
                self._prepare_generation(journal_fd, event)
                self._publish_event(events_fd, event)
            self._repair_generation_after_commit()
        return event

    def read(self, work_session_id: str) -> WorkSessionView:
        with self._journal(create=False, write=False) as journal_fd:
            with self._events(journal_fd, work_session_id) as events_fd:
                return derive_view(self._read_events(events_fd, work_session_id))

    def list(self) -> list[WorkSessionView]:
        if self.root.is_symlink():
            raise LifecycleIntegrityError("Unsafe lifecycle state root")
        if not self.root.exists():
            return []
        journal = self.root / "work-sessions"
        if journal.is_symlink():
            raise LifecycleIntegrityError("Unsafe lifecycle journal directory")
        if not journal.exists():
            return []
        with self._journal(create=False, write=False) as journal_fd:
            views = []
            for name in sorted(os.listdir(journal_fd)):
                if not valid_work_session_id(name):
                    continue
                with self._optional_events(journal_fd, name) as events_fd:
                    if events_fd is not None and self._numbered_names(events_fd):
                        views.append(derive_view(self._read_events(events_fd, name)))
            return views

    def recoverable(self) -> list[WorkSessionView]:
        """Return unfinished attempts for explicit inspection and recovery."""
        return [
            view
            for view in self.list()
            if view.state not in {WorkSessionState.FINISHED, WorkSessionState.ABANDONED}
        ]
