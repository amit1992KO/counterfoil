"""Journal one loadout-bound managed provider spawn without inventing liveness."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import uuid
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from .context_budget import measure_launch_context, render_loadout_input
from .git_workspace import git_lifecycle_lock, inspect_git_identity
from .launch import _identity_observation, _resolved_provider_command, process_probe, prompt_for
from .lifecycle import (
    _revalidate_start_checkout,
    _revalidate_start_source,
    _selected_manifest,
    apply_work_session_start,
    preview_work_session_start,
)
from .loadouts import (
    LoadoutResolution,
    SkillResolution,
    SourceOmission,
    SourceResolution,
    resolve_loadout,
)
from .project import project_context_for
from .project_scope import ProjectRef, main_project_ref, resolve_project
from .providers import build_native_command
from .store import LaunchCorrelation, Store, now, session_root_lock
from .work_session import StartPlan, StartReceipt, WorkSessionState, valid_work_session_id
from .work_session_store import (
    LifecycleConflict,
    WorkSessionStore,
    assert_work_session_writes_enabled,
)


class ManagedLaunchPhase(StrEnum):
    STARTED = "work-session-started"
    LOADOUT_PINNED = "loadout-pinned"
    RESERVED = "launch-reserved"
    RENDERED = "launch-rendered"
    SPAWN_REQUESTED = "spawn-requested"
    SPAWNED = "provider-spawned"
    FAILED = "spawn-failed"


_PHASES = tuple(phase for phase in ManagedLaunchPhase if phase is not ManagedLaunchPhase.FAILED)
_INTENT_SCHEMA = "counterfoil-managed-session-plan-v1"
_SNAPSHOT_SCHEMA = "counterfoil-managed-session-snapshot-v2"


def _checkpoint(phase: ManagedLaunchPhase) -> None:
    """A stable interruption boundary for crash/recovery verification."""


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _resolution_from_dict(value: dict) -> LoadoutResolution:
    return LoadoutResolution(
        value["project_id"],
        value["loadout_id"],
        value["revision"],
        tuple(value["package_ids"]),
        tuple(SourceResolution(**item) for item in value["sources"]),
        tuple(SourceOmission(**item) for item in value["omissions"]),
        tuple(SkillResolution(**item) for item in value["requested_skills"]),
        value["context_fully_supplied"],
        value["digest"],
        tuple(tuple(item) for item in value["package_pins"]),
    )


def _context_ref(ref: ProjectRef) -> ProjectRef:
    """Bind main context reads to its current replica without scanning siblings."""
    return main_project_ref(ref.repository) if ref.kind == "main" else ref


@dataclass(frozen=True)
class ManagedSessionPlan:
    start: StartPlan
    provider: str
    selection: str | dict | None
    extra: tuple[str, ...]
    context_byte_limit: int
    resolution: LoadoutResolution
    digest: str

    @property
    def work_session_id(self) -> str:
        return self.start.work_session_id

    @property
    def retry_key(self) -> str:
        return self.start.retry_key

    @property
    def ready(self) -> bool:
        return self.start.ready

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": _INTENT_SCHEMA,
            "start": self.start.as_dict(),
            "provider": self.provider,
            "selection": self.selection,
            "extra": list(self.extra),
            "context_byte_limit": self.context_byte_limit,
            "resolution": asdict(self.resolution),
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ManagedSessionPlan:
        if value.get("schema") != _INTENT_SCHEMA:
            raise ValueError("Invalid managed session plan schema")
        if _digest({key: item for key, item in value.items() if key != "digest"}) != value.get(
            "digest"
        ):
            raise ValueError("Managed session plan digest differs")
        return cls(
            StartPlan.from_dict(value["start"]),
            value["provider"],
            value["selection"],
            tuple(value["extra"]),
            value["context_byte_limit"],
            _resolution_from_dict(value["resolution"]),
            value["digest"],
        )


@dataclass(frozen=True)
class ManagedSessionReceipt:
    work_session_id: str
    saved_session_id: str
    launch_id: str
    phase: ManagedLaunchPhase
    process_state: str
    provider: str
    project_id: str
    work_ref: str
    prompt_digest: str | None
    skill_states: tuple[SkillResolution, ...]
    context_fully_supplied: bool
    pid: int | None = None
    builtin_skill: dict[str, Any] | None = None

    @property
    def fully_loaded(self) -> bool:
        return self.context_fully_supplied and all(
            item.provider_confirmed is True for item in self.skill_states
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "phase": self.phase.value,
            "skill_states": [
                asdict(item) | {"state": item.state} for item in self.skill_states
            ],
            "fully_loaded": self.fully_loaded,
        }


def preview_managed_session(
    project: Path,
    work_ref: str,
    *,
    state_root: Path,
    provider: str,
    selection: str | dict | None = None,
    extra: tuple[str, ...] | list[str] = (),
    retry_key: str | None = None,
    project_id: str | None = None,
    context_byte_limit: int = 256_000,
) -> ManagedSessionPlan:
    """Preview the source checkout and provider command without a side effect."""
    start = preview_work_session_start(
        project, work_ref, state_root=state_root, project_id=project_id, retry_key=retry_key
    )
    _, ref, _ = _selected_manifest(Path(start.repository.project_path), start.project_id)
    ref = _context_ref(ref)
    resolution = resolve_loadout(
        ref,
        selection,
        byte_limit=context_byte_limit,
        virtual_project_root=Path(start.worktree_path),
    )
    if resolution.project_id != start.project_id:
        raise ValueError("Loadout selected another project")
    supplied_extra = tuple(extra)
    build_native_command(
        provider, project_context_for(ref), "managed-preview", list(supplied_extra), "preview"
    )
    body = {
        "schema": _INTENT_SCHEMA,
        "start": start.as_dict(),
        "provider": provider,
        "selection": selection,
        "extra": list(supplied_extra),
        "context_byte_limit": context_byte_limit,
        "resolution": asdict(resolution),
    }
    return ManagedSessionPlan(
        start,
        provider,
        selection,
        supplied_extra,
        context_byte_limit,
        resolution,
        _digest(body),
    )


def _intent_path(plan: ManagedSessionPlan) -> Path:
    return Path(plan.start.state_root) / "managed-launch" / f"{plan.work_session_id}.json"


def _read_intent_payload(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_mode & 0o077
            or metadata.st_size > 2_000_000
        ):
            raise ValueError("Unsafe managed launch intent")
        with os.fdopen(os.dup(descriptor), "rb") as handle:
            return handle.read(2_000_001)
    finally:
        os.close(descriptor)


def _publish_intent_link(stage: Path, target: Path) -> None:
    os.link(stage, target, follow_symlinks=False)


def _publish_intent(plan: ManagedSessionPlan) -> None:
    path = _intent_path(plan)
    payload = _canonical(plan.as_dict())
    if len(payload) > 2_000_000:
        raise ValueError("Managed launch plan exceeds private journal bound")
    with session_root_lock(Path(plan.start.state_root)):
        root = Path(plan.start.state_root)
        root_created = not root.exists() and not root.is_symlink()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if root.is_symlink() or root.stat().st_mode & 0o077:
            raise ValueError("Unsafe managed launch state root")
        if root_created:
            root_parent_fd = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(root_parent_fd)
            finally:
                os.close(root_parent_fd)
        journal_created = not path.parent.exists() and not path.parent.is_symlink()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.parent.is_symlink():
            raise ValueError("Unsafe managed launch journal")
        if journal_created:
            root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(root_fd)
            finally:
                os.close(root_fd)
        if path.exists() or path.is_symlink():
            if _read_intent_payload(path) != payload:
                raise ValueError("Managed launch retry differs from published intent")
            return
        stage = path.parent / f".stage-{uuid.uuid4().hex}.json"
        descriptor = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                _publish_intent_link(stage, path)
            except FileExistsError:
                if _read_intent_payload(path) != payload:
                    raise ValueError(
                        "Managed launch retry differs from published intent"
                    ) from None
        finally:
            stage.unlink(missing_ok=True)
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)


def _phase(view: object) -> ManagedLaunchPhase | None:
    for event in reversed(view.events):  # type: ignore[attr-defined]
        if event.kind in ManagedLaunchPhase._value2member_map_:
            return ManagedLaunchPhase(event.kind)
    return None


def _event(view: object, phase: ManagedLaunchPhase):
    return next((row for row in view.events if row.kind == phase.value), None)  # type: ignore[attr-defined]


def _append_phase(
    journal: WorkSessionStore,
    plan: ManagedSessionPlan,
    phase: ManagedLaunchPhase,
    payload: dict,
) -> bool:
    while True:
        view = journal.read(plan.work_session_id)
        existing = _event(view, phase)
        if existing is not None:
            if existing.request_digest != plan.digest or dict(existing.payload) != payload:
                raise ValueError("Managed launch phase retry differs")
            return False
        current = _phase(view)
        index = _PHASES.index(phase)
        if (current is None and index != 0) or (
            current is not None and _PHASES.index(current) != index - 1
        ):
            raise ValueError("Managed launch phase sequence changed")
        if view.state is not WorkSessionState.ACTIVE:
            raise ValueError("Managed work session is not active")
        if view.blocker is not None or view.recovery_required:
            raise ValueError("Managed work session has an uncleared blocker or recovery")
        # A contender-specific key makes CAS name the sole publisher. A shared
        # key would replay the winner's event and let a second caller spawn.
        phase_key = "managed-" + uuid.uuid4().hex
        try:
            journal.append(
                plan.work_session_id,
                expected_revision=view.revision,
                kind=phase.value,
                request_digest=plan.digest,
                retry_key=phase_key,
                payload=payload,
            )
            return True
        except LifecycleConflict:
            continue


def _revalidate_source(plan: ManagedSessionPlan) -> None:
    try:
        _, ref, _ = _selected_manifest(
            Path(plan.start.repository.project_path), plan.start.project_id
        )
        ref = _context_ref(ref)
        observed = resolve_loadout(
            ref,
            plan.selection,
            byte_limit=plan.context_byte_limit,
            virtual_project_root=Path(plan.start.worktree_path),
        )
    except (OSError, ValueError) as exc:
        raise ValueError("stale-loadout-resolution") from exc
    if asdict(observed) != asdict(plan.resolution):
        raise ValueError("stale-loadout-resolution")


def _checkout_resolution(plan: ManagedSessionPlan, start: StartReceipt) -> LoadoutResolution:
    checkout = Path(start.worktree_path)
    try:
        _revalidate_start_source(plan.start, allow_owned_worktree=True)
        _revalidate_start_checkout(
            plan.start,
            checkout,
            expected_identity=(start.checkout_device, start.checkout_inode),
            expected_replica_id=start.replica_id,
        )
        _, ref, _ = _selected_manifest(checkout, plan.start.project_id)
        ref = _context_ref(ref)
        if ref.kind != plan.start.project_kind:
            raise ValueError("Selected project kind changed")
        observed = resolve_loadout(
            ref,
            plan.selection,
            byte_limit=plan.context_byte_limit,
            virtual_project_root=checkout,
        )
    except (OSError, ValueError) as exc:
        raise ValueError("stale-loadout-resolution") from exc
    expected = asdict(plan.resolution)
    actual = asdict(observed)
    for row in expected["sources"]:
        for key in ("file_device", "file_inode", "file_ctime_ns"):
            row.pop(key, None)
    for row in actual["sources"]:
        for key in ("file_device", "file_inode", "file_ctime_ns"):
            row.pop(key, None)
    expected.pop("digest")
    actual.pop("digest")
    if expected != actual:
        raise ValueError("stale-loadout-resolution")
    return observed


def _snapshot(
    plan: ManagedSessionPlan, start: StartReceipt, resolution: LoadoutResolution
) -> dict:
    store = Store(Path(plan.start.state_root))
    saved = store.read(start.saved_session_id)
    if (
        saved.get("work_session_id") != plan.work_session_id
        or saved.get("project_id") != plan.start.project_id
        or saved.get("work_ref") != plan.start.work_ref
        or saved.get("project") != start.worktree_path
        or saved.get("replica_id") != start.replica_id
        and plan.start.project_kind == "internal"
    ):
        raise ValueError("Managed launch saved-session identity differs")
    rendered = render_loadout_input(resolution)
    route = (
        ".counterfoil/project.json"
        if plan.start.project_kind == "main"
        else str(
            _selected_manifest(Path(start.worktree_path), plan.start.project_id)[
                1
            ].declaration_path.relative_to(start.worktree_path)
        )
    )
    context = rendered.text
    context = (
        f"Selected Counterfoil project {plan.start.project_id}; declaration {route}.\n"
        f"Selected Work {plan.start.work_ref}.\n" + context
    )
    from .builtin_skill import load as load_builtin_skill

    skill = load_builtin_skill("counterfoil-work-session")
    context += (
        "\nCounterfoil built-in coordination skill (supplied, not provider-confirmed):\n"
        f"name={skill.name} version={skill.version} sha256={skill.sha256}\n" + skill.text
    )
    session_context = {
        "method": saved["method"],
        "method_revision": saved["method_revision"],
        "method_digest": saved.get("method_digest"),
        "method_source": saved.get("method_source"),
        "context": context,
        "project_manifest": route,
    }
    marker = str(uuid.uuid5(uuid.NAMESPACE_URL, "counterfoil-managed:" + plan.work_session_id))
    prompt = prompt_for({**saved, **session_context}, marker)
    command = _resolved_provider_command(
        plan.provider, {**saved, **session_context}, marker, list(plan.extra), prompt
    )
    inventory = {
        "project": saved["project"],
        "project_id": saved["project_id"],
        "method_revision": saved["method_revision"],
        "method_digest": saved.get("method_digest"),
        "manifest": {},
        "sources": [],
    }
    budget = measure_launch_context({**saved, **session_context}, prompt, inventory)
    return {
        "schema": _SNAPSHOT_SCHEMA,
        "work_session_id": plan.work_session_id,
        "saved_session_id": start.saved_session_id,
        "project_id": plan.start.project_id,
        "project_kind": plan.start.project_kind,
        "project_route": route,
        "work_ref": plan.start.work_ref,
        "checkout": start.worktree_path,
        "checkout_device": start.checkout_device,
        "checkout_inode": start.checkout_inode,
        "replica_id": start.replica_id,
        "start_plan_digest": start.plan_digest,
        "managed_plan_digest": plan.digest,
        "loadout_id": resolution.loadout_id,
        "loadout_revision": resolution.revision,
        "loadout_digest": resolution.digest,
        "resolution": asdict(resolution),
        "builtin_skill": {
            **skill.metadata(),
            "state": "supplied",
            "provider_confirmed": None,
            "supplied_text": skill.text,
        },
        "context_fully_supplied": resolution.context_fully_supplied,
        "context_budget": budget,
        "prompt": prompt,
        "prompt_digest": hashlib.sha256(prompt.encode()).hexdigest(),
        "provider": plan.provider,
        "provider_marker": marker,
        "command": command,
        "cwd": start.worktree_path,
        "session_context": session_context,
    }


def _write_snapshot(store: Store, snapshot: dict, launch_id: str) -> Path:
    folder = store.directory(snapshot["saved_session_id"]) / "launch-snapshots"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mode & 0o077:
        raise ValueError("Unsafe launch snapshot directory")
    # A retry also repairs an interrupted first creation's parent fsync.
    parent_fd = os.open(folder.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    path = folder / f"{launch_id}.json"
    value = {
        **snapshot,
        "schema": "counterfoil-launch-instructions-v2",
        "launch_id": launch_id,
        "skill_states": snapshot["resolution"]["requested_skills"],
        "status": "prepared",
    }
    payload = _canonical(value)

    def existing_matches() -> bool:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        try:
            metadata = os.fstat(fd)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_mode & 0o077
                or metadata.st_size != len(payload)
                or os.read(fd, len(payload) + 1) != payload
            ):
                raise ValueError("Existing managed launch snapshot differs")
        finally:
            os.close(fd)
        return True

    if existing_matches():
        folder_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(folder_fd)
        finally:
            os.close(folder_fd)
        return path
    stage = folder / f".stage-{uuid.uuid4().hex}.json"
    fd = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o400)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(stage, path, follow_symlinks=False)
        except FileExistsError:
            if not existing_matches():
                raise ValueError("Existing managed launch snapshot differs") from None
        folder_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(folder_fd)
        finally:
            os.close(folder_fd)
    finally:
        stage.unlink(missing_ok=True)
    return path


def _launch_id(plan: ManagedSessionPlan) -> str:
    return hashlib.sha256((plan.work_session_id + ":" + plan.digest).encode()).hexdigest()[:12]


def _spawn_provider(command: list[str], *, cwd: str, environment: dict[str, str]):
    return subprocess.Popen(command, cwd=cwd, env=environment, close_fds=True)


def _reconcile_failed_spawn(
    plan: ManagedSessionPlan, journal: WorkSessionStore, store: Store, saved_session_id: str
) -> None:
    """Replay proven no-process cancellation of the exact reserved launch only."""
    view = journal.read(plan.work_session_id)
    failed = _event(view, ManagedLaunchPhase.FAILED)
    requested = _event(view, ManagedLaunchPhase.SPAWN_REQUESTED)
    if (
        failed is None
        or requested is None
        or failed.request_digest != plan.digest
        or requested.request_digest != plan.digest
        or failed.payload.get("launch_id") != _launch_id(plan)
        or failed.payload.get("saved_session_id") != saved_session_id
        or failed.payload.get("no_process") is not True
        or failed.payload.get("command_digest") != requested.payload.get("command_digest")
    ):
        raise ValueError("Managed no-process reconciliation identity differs")

    def mark(value: dict) -> None:
        if (
            value.get("work_session_id") != plan.work_session_id
            or value.get("project_id") != plan.start.project_id
            or value.get("work_ref") != plan.start.work_ref
        ):
            raise ValueError("Managed failed launch saved-session binding differs")
        for row in value["launches"]:
            if row.get("id") == _launch_id(plan):
                if (
                    row.get("pid") is not None
                    or row.get("status") not in {"reserved", "launch-failed"}
                    or row.get("provider") != plan.provider
                    or row.get("project_id") != plan.start.project_id
                    or row.get("work_ref") != plan.start.work_ref
                    or row.get("launcher") != "counterfoil"
                ):
                    raise ValueError("Managed failed launch process identity differs")
                row.update(
                    status="launch-failed",
                    ended_at=failed.at,
                    error=failed.payload["error_type"],
                    no_process=True,
                )
                return
        raise ValueError("Managed failed launch association was lost")

    store.update(saved_session_id, mark)


def _receipt(plan: ManagedSessionPlan, journal: WorkSessionStore) -> ManagedSessionReceipt:
    view = journal.read(plan.work_session_id)
    start_event = _event(view, ManagedLaunchPhase.STARTED)
    if start_event is None:
        raise ValueError("Managed launch has not completed work-session start")
    start = StartReceipt.from_dict(dict(start_event.payload["receipt"]))
    store = Store(Path(plan.start.state_root))
    saved = store.read(start.saved_session_id)
    snapshot = saved.get("managed_launch")
    skill_states = (
        tuple(SkillResolution(**row) for row in snapshot["resolution"]["requested_skills"])
        if snapshot
        else plan.resolution.requested_skills
    )
    spawned = _event(view, ManagedLaunchPhase.SPAWNED)
    pid = None if spawned is None else spawned.payload.get("pid")
    if spawned is not None:
        recorded = next(
            (row for row in saved.get("launches", []) if row.get("id") == _launch_id(plan)),
            None,
        )
        if recorded is None:
            raise ValueError("Managed launch association was lost")
        if recorded.get("pid") not in (None, pid):
            raise ValueError("Managed launch process identity changed")
        if recorded.get("pid") is None:

            def reconcile(value: dict) -> None:
                for row in value["launches"]:
                    if row.get("id") == _launch_id(plan):
                        if row.get("pid") not in (None, pid):
                            raise ValueError("Managed launch process identity changed")
                        row.update(
                            status="running",
                            pid=pid,
                            process_fingerprint=spawned.payload.get("process_fingerprint"),
                            instructions_supplied=True,
                        )
                        return
                raise ValueError("Managed launch association was lost")

            store.update(start.saved_session_id, reconcile)
    failed = _event(view, ManagedLaunchPhase.FAILED)
    process_state = "unknown"
    if failed is not None:
        _reconcile_failed_spawn(plan, journal, store, start.saved_session_id)
        process_state = "not-running"
    elif spawned is not None:
        process_state = _identity_observation(pid, spawned.payload.get("process_fingerprint"))[
            "state"
        ]
    return ManagedSessionReceipt(
        plan.work_session_id,
        start.saved_session_id,
        _launch_id(plan),
        _phase(view) or ManagedLaunchPhase.STARTED,
        process_state,
        plan.provider,
        plan.start.project_id,
        plan.start.work_ref,
        None if snapshot is None else snapshot["prompt_digest"],
        skill_states,
        False if snapshot is None else snapshot["context_fully_supplied"],
        pid,
        None
        if snapshot is None
        else {
            key: value
            for key, value in snapshot["builtin_skill"].items()
            if key != "supplied_text"
        },
    )


def apply_managed_session(
    plan: ManagedSessionPlan, *, expected_digest: str, retry_key: str
) -> ManagedSessionReceipt:
    """Advance only the exact plan; a spawn request can never auto-spawn twice."""
    assert_work_session_writes_enabled()
    if (
        type(plan) is not ManagedSessionPlan
        or plan.as_dict()["digest"]
        != _digest({key: item for key, item in plan.as_dict().items() if key != "digest"})
        or expected_digest != plan.digest
        or retry_key != plan.retry_key
    ):
        raise ValueError("Managed launch plan digest or retry key differs")
    if not plan.ready:
        raise ValueError("Managed work-session start is not ready")
    journal = WorkSessionStore(Path(plan.start.state_root))
    if _intent_path(plan).exists():
        _publish_intent(plan)
        try:
            existing = journal.read(plan.work_session_id)
        except (FileNotFoundError, ValueError):
            existing = None
        if existing is not None and _phase(existing) in {
            ManagedLaunchPhase.SPAWN_REQUESTED,
            ManagedLaunchPhase.SPAWNED,
            ManagedLaunchPhase.FAILED,
        }:
            validate_managed_session_retry_target(plan)
            return _receipt(plan, journal)
    _revalidate_source(plan)
    _publish_intent(plan)
    start = apply_work_session_start(
        Path(plan.start.repository.project_path),
        plan.start.work_ref,
        state_root=Path(plan.start.state_root),
        project_id=plan.start.project_id if plan.start.project_kind == "internal" else None,
        expected_digest=plan.start.digest,
        retry_key=plan.start.retry_key,
    )
    _append_phase(journal, plan, ManagedLaunchPhase.STARTED, {"receipt": start.as_dict()})
    _checkpoint(ManagedLaunchPhase.STARTED)
    resolution = _checkout_resolution(plan, start)
    _append_phase(
        journal,
        plan,
        ManagedLaunchPhase.LOADOUT_PINNED,
        {"resolution_digest": resolution.digest},
    )
    _checkpoint(ManagedLaunchPhase.LOADOUT_PINNED)
    launch_id = _launch_id(plan)
    _append_phase(journal, plan, ManagedLaunchPhase.RESERVED, {"launch_id": launch_id})
    _checkpoint(ManagedLaunchPhase.RESERVED)
    snapshot = _snapshot(plan, start, resolution)
    store = Store(Path(plan.start.state_root))
    store.pin_managed_launch(start.saved_session_id, snapshot)
    path = _write_snapshot(store, snapshot, launch_id)
    _append_phase(
        journal,
        plan,
        ManagedLaunchPhase.RENDERED,
        {"launch_id": launch_id, "prompt_digest": snapshot["prompt_digest"]},
    )
    _checkpoint(ManagedLaunchPhase.RENDERED)

    def reserve(value: dict) -> None:
        existing = next((row for row in value["launches"] if row["id"] == launch_id), None)
        if existing is not None:
            if existing.get("prompt_digest") != snapshot["prompt_digest"]:
                raise ValueError("Managed launch reservation differs")
            return
        value["launches"].append(
            {
                "id": launch_id,
                "provider": plan.provider,
                "provider_session_id": (
                    snapshot["provider_marker"] if plan.provider == "claude" else None
                ),
                "started_at": now(),
                "ended_at": None,
                "status": "reserved",
                "exit_code": None,
                "project_id": plan.start.project_id,
                "work_ref": plan.start.work_ref,
                "lane_ref": None,
                "worker_ref": None,
                "launcher": "counterfoil",
                "instruction_snapshot": str(path),
                "prompt_digest": snapshot["prompt_digest"],
                "instructions_supplied": False,
                "pid": None,
                "process_fingerprint": None,
            }
        )

    store.update(start.saved_session_id, reserve)
    view = journal.read(plan.work_session_id)
    if _phase(view) in {ManagedLaunchPhase.SPAWN_REQUESTED, ManagedLaunchPhase.SPAWNED}:
        return _receipt(plan, journal)
    _revalidate_source(plan)
    if _checkout_resolution(plan, start).digest != resolution.digest:
        raise ValueError("stale-loadout-resolution")
    if _canonical(
        Store(Path(plan.start.state_root)).read(start.saved_session_id).get("managed_launch")
    ) != _canonical(snapshot):
        raise ValueError("Managed launch snapshot changed before spawn")
    command = _resolved_provider_command(
        plan.provider,
        {**store.read(start.saved_session_id), **snapshot["session_context"]},
        snapshot["provider_marker"],
        list(plan.extra),
        snapshot["prompt"],
    )
    if command != snapshot["command"] or Path(snapshot["cwd"]) != Path(start.worktree_path):
        raise ValueError("Managed provider command changed before spawn")
    won_spawn = _append_phase(
        journal,
        plan,
        ManagedLaunchPhase.SPAWN_REQUESTED,
        {"launch_id": launch_id, "command_digest": _digest(command)},
    )
    if not won_spawn:
        return _receipt(plan, journal)
    _checkpoint(ManagedLaunchPhase.SPAWN_REQUESTED)
    # The durable request is the single-winner point. Any crash past it needs
    # explicit observation; no retry ever issues another Popen.
    # Finish reserves quiescence under this same repository lock. Hold it from
    # final validation through durable PID registration so a finish preview
    # cannot quiesce between the ACTIVE check and provider association.
    with git_lifecycle_lock(plan.start.repository):
        _revalidate_source(plan)
        if _checkout_resolution(plan, start).digest != resolution.digest:
            raise ValueError("stale-loadout-resolution")
        view = journal.read(plan.work_session_id)
        requested = _event(view, ManagedLaunchPhase.SPAWN_REQUESTED)
        if (
            view.state is not WorkSessionState.ACTIVE
            or view.blocker is not None
            or view.recovery_required
            or requested is None
            or requested.request_digest != plan.digest
            or dict(requested.payload)
            != {"launch_id": launch_id, "command_digest": _digest(command)}
        ):
            raise ValueError("Managed work session is not active for provider spawn")
        current_command = _resolved_provider_command(
            plan.provider,
            {**store.read(start.saved_session_id), **snapshot["session_context"]},
            snapshot["provider_marker"],
            list(plan.extra),
            snapshot["prompt"],
        )
        if current_command != command or current_command != snapshot["command"]:
            raise ValueError("Managed provider command changed before spawn")
        environment = LaunchCorrelation(
            start.saved_session_id,
            launch_id,
            snapshot["project_id"],
            snapshot["work_ref"],
            snapshot["session_context"]["method_revision"],
        ).environment(dict(os.environ))
        try:
            process = _spawn_provider(command, cwd=start.worktree_path, environment=environment)
        except OSError as exc:
            # Popen's synchronous OS failure guarantees no provider process was
            # returned. Other interruptions remain uncertain and never respawn.
            failure = {
                "launch_id": launch_id,
                "saved_session_id": start.saved_session_id,
                "command_digest": _digest(command),
                "no_process": True,
                "error_type": type(exc).__name__,
                "errno": exc.errno,
            }
            while True:
                latest = journal.read(plan.work_session_id)
                try:
                    journal.append(
                        plan.work_session_id,
                        expected_revision=latest.revision,
                        kind=ManagedLaunchPhase.FAILED.value,
                        request_digest=plan.digest,
                        retry_key="managed-spawn-failed-" + launch_id,
                        payload=failure,
                    )
                    break
                except LifecycleConflict:
                    continue
            _checkpoint(ManagedLaunchPhase.FAILED)
            _reconcile_failed_spawn(plan, journal, store, start.saved_session_id)
            raise
        probe = process_probe(process.pid)
        _append_phase(
            journal,
            plan,
            ManagedLaunchPhase.SPAWNED,
            {
                "launch_id": launch_id,
                "pid": process.pid,
                "process_fingerprint": probe.fingerprint,
                "observation": probe.state,
            },
        )
        _checkpoint(ManagedLaunchPhase.SPAWNED)

        def mark(value: dict) -> None:
            for row in value["launches"]:
                if row["id"] == launch_id:
                    row.update(
                        status="running",
                        pid=process.pid,
                        process_fingerprint=probe.fingerprint,
                        instructions_supplied=True,
                    )
                    return
            raise ValueError("Managed launch association was lost")

        store.update(start.saved_session_id, mark)
    return _receipt(plan, journal)


def read_managed_session_plan(
    work_session_id: str, *, state_root: Path
) -> ManagedSessionPlan | None:
    """Read one exact immutable intent without refreshing source context or writing."""
    if not valid_work_session_id(work_session_id):
        raise ValueError("Invalid managed work-session ID")
    root = state_root.expanduser().resolve()
    path = root / "managed-launch" / f"{work_session_id}.json"
    try:
        payload = json.loads(_read_intent_payload(path))
        if type(payload) is not dict:
            raise ValueError("Managed launch intent must be an object")
        plan = ManagedSessionPlan.from_dict(payload)
        if plan.work_session_id != work_session_id or Path(plan.start.state_root) != root:
            raise ValueError("Managed launch intent belongs to another state root")
    except FileNotFoundError:
        return None
    except (
        AttributeError,
        KeyError,
        OSError,
        RecursionError,
        TypeError,
        ValueError,
    ) as exc:
        raise ValueError("Managed launch intent is unavailable") from exc
    return plan


def validate_managed_session_retry_target(plan: ManagedSessionPlan) -> None:
    """Rebind an exact replay to its pinned Git source and started replica only."""
    source = plan.start.repository
    try:
        current = inspect_git_identity(Path(source.project_path))
        if (
            str(current.path) != source.project_path
            or current.device != source.project_device
            or current.inode != source.project_inode
            or str(current.common_dir) != source.common_dir
            or current.common_device != source.common_device
            or current.common_inode != source.common_inode
        ):
            raise ValueError("Source checkout identity changed")
        if plan.start.project_kind == "internal":
            selected = resolve_project(current.path, plan.start.project_id)
            if selected.kind != "internal" or selected.replica_id != plan.start.replica_id:
                raise ValueError("Source project replica changed")

        try:
            view = WorkSessionStore(Path(plan.start.state_root)).read(plan.work_session_id)
        except FileNotFoundError:
            return
        started = _event(view, ManagedLaunchPhase.STARTED)
        if started is None:
            return
        receipt = StartReceipt.from_dict(dict(started.payload["receipt"]))
        if (
            receipt.work_session_id != plan.work_session_id
            or receipt.plan_digest != plan.start.digest
            or receipt.project_id != plan.start.project_id
            or receipt.work_ref != plan.start.work_ref
            or receipt.worktree_path != plan.start.worktree_path
            or receipt.common_dir != source.common_dir
        ):
            raise ValueError("Started checkout belongs to another request")
        target = inspect_git_identity(Path(receipt.worktree_path))
        if (
            str(target.path) != receipt.worktree_path
            or target.device != receipt.checkout_device
            or target.inode != receipt.checkout_inode
            or str(target.common_dir) != receipt.common_dir
            or target.common_device != receipt.common_device
            or target.common_inode != receipt.common_inode
        ):
            raise ValueError("Started checkout identity changed")
        ref = (
            main_project_ref(target.path)
            if receipt.project_kind == "main"
            else resolve_project(target.path, receipt.project_id)
        )
        if (
            ref.kind != receipt.project_kind
            or ref.project_id != receipt.project_id
            or ref.replica_id != receipt.replica_id
        ):
            raise ValueError("Started project replica changed")
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise ValueError("stale managed retry target") from exc


def recover_managed_session(work_session_id: str, *, state_root: Path) -> ManagedSessionReceipt:
    """Resume only pre-spawn phases from the immutable private intent."""
    assert_work_session_writes_enabled()
    plan = read_managed_session_plan(work_session_id, state_root=state_root)
    if plan is None:
        raise ValueError("Managed launch intent is unavailable")
    journal = WorkSessionStore(state_root)
    try:
        phase = _phase(journal.read(work_session_id))
    except (FileNotFoundError, ValueError):
        phase = None
    if phase in {
        ManagedLaunchPhase.SPAWN_REQUESTED,
        ManagedLaunchPhase.SPAWNED,
        ManagedLaunchPhase.FAILED,
    }:
        validate_managed_session_retry_target(plan)
        return _receipt(plan, journal)
    return apply_managed_session(plan, expected_digest=plan.digest, retry_key=plan.retry_key)


def acknowledge_external_worker_quiescence(
    store: Store,
    session_id: str,
    launch_id: str,
    *,
    observed_state: str,
    expected_revision: int,
    retry_key: str,
) -> dict:
    """Record operator-declared quiescence without claiming a process probe."""
    assert_work_session_writes_enabled()
    from .git_workspace import git_lifecycle_lock

    if observed_state != "not-running":
        raise ValueError("worker-not-quiescent: running or unknown external worker")
    saved = store.read(session_id)
    managed_id = saved.get("work_session_id")
    if not isinstance(managed_id, str):
        raise ValueError("External quiescence requires a managed work session")
    worker = next(
        (row for row in saved.get("launches", []) if row.get("id") == launch_id), None
    )
    if worker is None or worker.get("launcher") != "external":
        raise ValueError("External quiescence requires an exact external launch")
    journal = WorkSessionStore(store.root)
    view = journal.read(managed_id)
    intent = next((row for row in view.events if row.kind == "provision-intent"), None)
    if intent is None:
        raise ValueError("Managed work session has no source-bound start intent")
    start_plan = StartPlan.from_dict(dict(intent.payload["plan"]))
    payload = {
        "launch_id": launch_id,
        "saved_session_id": session_id,
        "provider_session_id": worker["provider_session_id"],
        "work_ref": worker["work_ref"],
        "observed_state": observed_state,
        "declared_quiescent": True,
        "process_evidence": "provider-owned-unavailable",
    }
    with git_lifecycle_lock(start_plan.repository):
        view = journal.read(managed_id)
        if (
            view.identity.work_ref != worker["work_ref"]
            or view.identity.project_id != saved["project_id"]
        ):
            raise ValueError("External quiescence belongs to another Work or project")
        if view.state not in {WorkSessionState.ACTIVE, WorkSessionState.QUIESCING}:
            raise ValueError("External quiescence requires an active work session")
        event = journal.append(
            managed_id,
            expected_revision=expected_revision,
            kind="quiescence",
            request_digest=_digest(payload),
            retry_key=retry_key,
            payload=payload,
        )
    return {
        **payload,
        "work_session_id": managed_id,
        "lifecycle_revision": event.revision,
        "retry_key": retry_key,
        "event_digest": event.digest,
    }
