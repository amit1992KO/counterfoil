"""Shared project lifecycle and read-only context inventory services."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from .context_budget import source_transport
from .git_workspace import (
    RepositorySnapshot,
    committed_file_pin,
    git_bytes,
    git_command,
    git_lifecycle_lock,
    inspect_repository,
)
from .owner_config import work_entries
from .project import (
    ENTRY_FILES,
    MANIFEST,
    MAX_MANIFEST_BYTES,
    directory_identity,
    initialize,
    load_project,
    project_context,
    project_context_for,
    project_lock,
    require_work_session_policy,
    safe_path,
    state_directory_lock,
)
from .project_scope import ProjectRef, load_project_ref, resolve_project
from .replica import initialize_project_replica, load_or_create_replica, load_replica
from .session_binding import BindingRequest, Intent, require_bound
from .work_session import StartPlan, StartReceipt, WorkSessionIdentity, WorkSessionView
from .work_session_finish import (
    apply_work_session_finish as apply_work_session_finish,
)
from .work_session_finish import (
    cleanup_work_session as cleanup_work_session,
)
from .work_session_finish import (
    preview_work_session_cleanup as preview_work_session_cleanup,
)
from .work_session_finish import (
    preview_work_session_finish as preview_work_session_finish,
)
from .work_session_finish import (
    recover_work_session as recover_work_session,
)
from .work_session_store import WorkSessionStore, assert_work_session_writes_enabled

if TYPE_CHECKING:
    from .store import Store


_START_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


def _start_checkpoint(phase: str) -> None:
    """A no-op boundary used by crash tests after each durable side effect."""


def _canonical_digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _plain_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain_json(item) for item in value]
    return value


def _work_file(
    project: Path, manifest: dict, work_ref: str, *, ref: ProjectRef | None = None
) -> tuple[str, str]:
    binding = manifest["bindings"].get("work")
    if (
        not isinstance(binding, dict)
        or binding.get("kind") != "files"
        or not work_ref.startswith("file:")
    ):
        raise ValueError("private-owner-not-portable: Work must have a tracked file owner")
    relative, separator, fragment = work_ref.removeprefix("file:").partition("#")
    if not relative.endswith(".json") or len(work_ref) > 700:
        raise ValueError("Work reference must select a bounded JSON file owner")
    if relative == ".counterfoil/state" or relative.startswith(".counterfoil/state/"):
        raise ValueError("private-owner-not-portable: checkout-local state is not Work")
    owner = safe_path(project, binding["path"])
    path = safe_path(project, relative)
    if not path.is_relative_to(owner) and path != owner:
        raise ValueError("private-owner-not-portable: Work is outside its declared owner")
    if (
        ref is not None
        and ref.kind == "internal"
        and not any(
            path.is_relative_to(safe_path(project, scope)) for scope in ref.content_scope
        )
    ):
        raise ValueError("private-owner-not-portable: Work is outside internal content scope")
    if not path.is_file():
        raise ValueError("Work owner file is missing")
    data = path.read_bytes()
    if len(data) > 256_000:
        raise ValueError("Work owner file exceeds start bound")
    try:
        entries = dict(work_entries(json.loads(data)))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Work owner is not valid UTF-8 JSON") from exc
    if ("#" + fragment if separator else "") not in entries:
        raise ValueError("Work reference does not resolve in its file owner")
    tracked = git_command(
        project, "ls-files", "--error-unmatch", "--", relative, allow_failure=True
    )
    if not tracked or tracked != relative:
        raise ValueError("private-owner-not-portable: Work owner is not Git-tracked")
    return relative, hashlib.sha256(data).hexdigest()


def _start_id(
    project_id: str,
    retry_key: str,
    work_ref: str,
    work_sha256: str,
    policy_digest: str,
    state_root: Path,
    repository: RepositorySnapshot,
    source_pins: dict | None = None,
) -> str:
    pins = {
        "project_id": project_id,
        "retry_key": retry_key,
        "work_ref": work_ref,
        "work_sha256": work_sha256,
        "policy_digest": policy_digest,
        "state_root": str(state_root),
        "project_path": repository.project_path,
        "project_device": repository.project_device,
        "project_inode": repository.project_inode,
        "common_dir": repository.common_dir,
        "common_device": repository.common_device,
        "common_inode": repository.common_inode,
    }
    if source_pins is not None:
        pins["source_pins"] = source_pins
    return "ws-" + _canonical_digest(pins)[:32]


def _internal_pins(project: Path, ref: ProjectRef, work_relative: str) -> dict:
    """Require all selected source bytes at HEAD, including hidden index changes."""
    return {
        "root_manifest": committed_file_pin(project, MANIFEST, limit=MAX_MANIFEST_BYTES),
        "declaration": committed_file_pin(
            project,
            str(ref.declaration_path.relative_to(project)),
            limit=MAX_MANIFEST_BYTES,
        ),
        "work": committed_file_pin(project, work_relative, limit=256_000),
    }


def _require_internal_declaration_committed(project: Path, ref: ProjectRef) -> None:
    if ref.kind == "internal":
        committed_file_pin(
            project,
            str(ref.declaration_path.relative_to(project)),
            limit=MAX_MANIFEST_BYTES,
        )


def _require_internal_declarations_committed(project: Path) -> None:
    """Reject edited, deleted, or newly added declarations before parsing them."""
    candidates: set[str] = set()
    committed = git_command(
        project, "ls-tree", "-r", "--name-only", "HEAD", "--", ".counterfoil/projects"
    )
    for relative in committed.splitlines():
        parts = Path(relative).parts
        if (
            len(parts) == 4
            and parts[:2] == (".counterfoil", "projects")
            and parts[3] == "project.json"
        ):
            candidates.add(relative)
    declarations = safe_path(project, ".counterfoil/projects")
    if declarations.exists():
        if not declarations.is_dir():
            raise ValueError("Internal projects path must be a directory")
        for child in declarations.iterdir():
            if child.is_symlink():
                raise ValueError("Symlink internal project directory refused")
            if child.is_dir() and (child / "project.json").exists():
                candidates.add(str((child / "project.json").relative_to(project)))
    for relative in sorted(candidates):
        try:
            committed_file_pin(project, relative, limit=MAX_MANIFEST_BYTES)
        except FileNotFoundError as exc:
            raise ValueError("project-not-integrated: internal declaration is absent") from exc


def _main_ref(project: Path, manifest: dict) -> ProjectRef:
    """Construct the main reference without inspecting internal declarations."""
    return ProjectRef(
        repository=project,
        project_id=manifest["project_id"],
        kind="main",
        slug=None,
        declaration_path=safe_path(project, MANIFEST),
        method_path=safe_path(project, manifest["guide_file"]),
        content_scope=(),
        replica_id=None,
        private_state_root=safe_path(project, ".counterfoil/state"),
    )


def _selected_manifest(project: Path, project_id: str | None) -> tuple[dict, ProjectRef, dict]:
    root_manifest = load_project(project)
    if "runtime_contract" in root_manifest:
        raise ValueError("runtime-v2-worktree-unsupported: explicit handoff is required")
    if project_id is None or project_id == root_manifest["project_id"]:
        return root_manifest, _main_ref(project, root_manifest), root_manifest
    _require_internal_declarations_committed(project)
    ref = resolve_project(project, project_id)
    selected = root_manifest if ref.kind == "main" else load_project_ref(ref)
    return root_manifest, ref, selected


def _assert_selected_private_namespace(
    target: Path, project_id: str, *, require_replica: bool
) -> None:
    """A new internal checkout may contain only its selected private replica."""
    state = safe_path(target, ".counterfoil/state")
    if not state.exists():
        if require_replica:
            raise ValueError("Managed checkout private namespace is missing")
        return
    directory_identity(state)
    projects = state / "projects"
    state_children = {entry.name for entry in state.iterdir()}
    if state_children - {"projects"}:
        raise ValueError("Managed checkout has unexpected private state")
    if "projects" not in state_children:
        if require_replica:
            raise ValueError("Managed checkout private namespace is missing")
        return
    directory_identity(projects)
    selected = projects / project_id
    project_children = {entry.name for entry in projects.iterdir()}
    if project_children - {project_id}:
        raise ValueError("Managed checkout has another private project namespace")
    if project_id not in project_children:
        if require_replica:
            raise ValueError("Managed checkout selected private namespace is missing")
        return
    directory_identity(selected)
    children = {entry.name for entry in selected.iterdir()}
    if children - {"replica.json"} or (require_replica and children != {"replica.json"}):
        raise ValueError("Managed checkout has unexpected selected private state")
    if "replica.json" in children:
        identity = selected / "replica.json"
        if identity.is_symlink() or not identity.is_file():
            raise ValueError("Managed checkout private replica is unsafe")


def _committed_manifest_matches(project: Path, manifest: dict) -> bool:
    """Require working manifest bytes to be exactly the committed HEAD bytes."""
    path = safe_path(project, MANIFEST)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_MANIFEST_BYTES:
            raise ValueError("Unsafe Counterfoil project manifest")
        data = os.read(fd, MAX_MANIFEST_BYTES + 1)
        after = os.fstat(fd)
        if len(data) > MAX_MANIFEST_BYTES or (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ValueError("Counterfoil project manifest changed during start")
    finally:
        os.close(fd)
    if json.loads(data) != manifest:
        raise ValueError("Counterfoil project manifest changed during start")
    committed = git_bytes(
        project,
        "show",
        "HEAD:.counterfoil/project.json",
        allow_failure=True,
        max_output=MAX_MANIFEST_BYTES + 1,
    )
    return committed == data


def _work_matches_base(project: Path, relative: str, digest: str, base_oid: str) -> bool:
    """Compare Work with the immutable commit that provisioning will check out."""
    committed = git_bytes(
        project, "show", f"{base_oid}:{relative}", allow_failure=True, max_output=256_001
    )
    return hashlib.sha256(committed).hexdigest() == digest


def _start_path(state_root: Path, project_id: str, work_session_id: str) -> Path:
    return state_root / "worktrees" / project_id / work_session_id


def preview_work_session_start(
    project: Path,
    work_ref: str,
    *,
    state_root: Path,
    project_id: str | None = None,
    retry_key: str | None = None,
    integration_ref: str | None = None,
    publication: str | None = None,
    remote: str | None = None,
) -> StartPlan:
    """Pin one read-only start proposal; a displayed retry key reproduces it."""
    supplied = project.expanduser().absolute()
    directory_identity(supplied)
    project = supplied.resolve(strict=True)
    if project != supplied:
        raise ValueError("Symlinked project checkout refused")
    if not (project / ".counterfoil/project.json").is_file():
        raise ValueError("An adopted Counterfoil project is required")
    manifest, ref, selected = _selected_manifest(project, project_id)
    _require_internal_declaration_committed(project, ref)
    manifest_committed = _committed_manifest_matches(project, manifest)
    policy = require_work_session_policy(manifest)
    if integration_ref is not None and integration_ref != policy.integration_ref:
        raise ValueError("CLI integration ref cannot retarget committed work_session policy")
    if publication is not None and publication != policy.publication:
        raise ValueError("CLI publication cannot downgrade committed work_session policy")
    if remote is not None and remote != policy.remote:
        raise ValueError("CLI remote cannot retarget committed work_session policy")
    if retry_key is None:
        retry_key = uuid.uuid4().hex
    if not isinstance(retry_key, str) or not _START_KEY.fullmatch(retry_key):
        raise ValueError("A bounded stable start retry key is required")
    state_root = state_root.expanduser().absolute()
    if state_root.is_relative_to(project) or state_root.is_symlink():
        raise ValueError("Managed session state must be external and exact")
    relative, work_sha256 = _work_file(project, selected, work_ref, ref=ref)
    work_committed = True
    try:
        pin = committed_file_pin(project, relative, limit=256_000)
        work_committed = pin["sha256"] == work_sha256
    except ValueError as exc:
        if str(exc) != "project-not-integrated: selected source differs from committed HEAD":
            raise
        work_committed = False
    source_pins = _internal_pins(project, ref, relative) if ref.kind == "internal" else None
    repository = inspect_repository(project, policy, observe_remote=manifest_committed)
    work_committed = work_committed and _work_matches_base(
        project, relative, work_sha256, repository.integration_oid or repository.head_oid
    )
    policy_digest = _canonical_digest(manifest["work_session"])
    work_session_id = _start_id(
        ref.project_id,
        retry_key,
        work_ref,
        work_sha256,
        policy_digest,
        state_root,
        repository,
        source_pins,
    )
    replica_id = (
        str(uuid.uuid5(uuid.NAMESPACE_URL, "counterfoil-managed-replica:" + work_session_id))
        if ref.kind == "internal"
        else None
    )
    branch_ref = f"refs/heads/counterfoil/{work_session_id}"
    worktree = _start_path(state_root, ref.project_id, work_session_id)
    findings = list(repository.findings)
    if not work_committed:
        findings.append("uncommitted-work-owner")
    if git_command(project, "show-ref", "--verify", branch_ref, allow_failure=True):
        findings.append("branch-collision")
    if worktree.exists() or worktree.is_symlink():
        findings.append("existing-worktree-path")
    if git_command(project, "ls-files", "--", ".counterfoil/state"):
        findings.append("tracked-private-state-unsupported")
    # A clean porcelain status can hide an assume-unchanged policy downgrade.
    if not manifest_committed:
        findings.append("uncommitted-work-session-policy")
    value = {
        "schema": (
            "counterfoil-work-session-start-plan-v2"
            if ref.kind == "internal"
            else "counterfoil-work-session-start-plan-v1"
        ),
        "project_id": ref.project_id,
        "work_ref": work_ref,
        "work_sha256": work_sha256,
        "policy_digest": policy_digest,
        "publication": policy.publication,
        "remote": policy.remote,
        "retry_key": retry_key,
        "work_session_id": work_session_id,
        "branch_ref": branch_ref,
        "worktree_path": str(worktree),
        "state_root": str(state_root),
        "repository": repository.as_dict(),
        "findings": findings,
        "ready": not findings,
    }
    if ref.kind == "internal":
        value.update(
            project_kind="internal",
            root_project_id=manifest["project_id"],
            root_policy_digest=policy_digest,
            source_pins=source_pins,
            replica_id=replica_id,
        )
    return StartPlan(
        ref.project_id,
        work_ref,
        work_sha256,
        policy_digest,
        policy.publication,
        policy.remote,
        retry_key,
        work_session_id,
        branch_ref,
        str(worktree),
        str(state_root),
        repository,
        tuple(findings),
        _canonical_digest(value),
        ref.kind,
        manifest["project_id"] if ref.kind == "internal" else None,
        source_pins,
        replica_id,
    )


def _exact_worktree(plan: StartPlan) -> Path:
    target = Path(plan.worktree_path)
    root = Path(plan.state_root)
    if target != _start_path(root, plan.project_id, plan.work_session_id):
        raise ValueError("Managed worktree target is not the planned path")
    for parent in (root, root / "worktrees", root / "worktrees" / plan.project_id):
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise ValueError("Unsafe managed worktree parent")
    return target


def _branch_and_checkout(plan: StartPlan) -> Path:
    project = Path(plan.repository.project_path)
    target = _exact_worktree(plan)
    branch_oid = git_command(
        project, "rev-parse", "--verify", f"{plan.branch_ref}^{{commit}}", allow_failure=True
    )
    if branch_oid and branch_oid != plan.repository.integration_oid:
        raise ValueError("Existing session branch has another commit; recovery required")
    if not branch_oid:
        git_command(
            project,
            "branch",
            plan.branch_ref.removeprefix("refs/heads/"),
            plan.repository.integration_oid or "",
        )
    _start_checkpoint("after-branch-creation")
    if not target.exists() and not target.is_symlink():
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        git_command(
            project,
            "worktree",
            "add",
            str(target),
            plan.branch_ref.removeprefix("refs/heads/"),
            timeout=30,
        )
    elif target.is_symlink() or not target.is_dir():
        raise ValueError("Existing managed worktree path is unsafe")
    if git_command(target, "symbolic-ref", "-q", "HEAD") != plan.branch_ref:
        raise ValueError("Existing managed worktree branch differs; recovery required")
    if git_command(target, "rev-parse", "HEAD") != plan.repository.integration_oid:
        raise ValueError("Existing managed worktree HEAD differs; recovery required")
    common = git_command(target, "rev-parse", "--git-common-dir")
    common_path = Path(common)
    if not common_path.is_absolute():
        common_path = target / common_path
    if common_path.resolve(strict=True) != Path(plan.repository.common_dir):
        raise ValueError("Existing worktree belongs to another repository")
    _start_checkpoint("after-worktree-creation")
    if plan.project_kind == "internal":
        _assert_selected_private_namespace(target, plan.project_id, require_replica=False)
    _, source_ref, source_manifest = _selected_manifest(project, plan.project_id)
    _, target_ref, target_manifest = _selected_manifest(target, plan.project_id)
    source_relative, source_digest = _work_file(
        project, source_manifest, plan.work_ref, ref=source_ref
    )
    target_relative, target_digest = _work_file(
        target, target_manifest, plan.work_ref, ref=target_ref
    )
    if (
        source_relative != target_relative
        or source_digest != target_digest
        or source_digest != plan.work_sha256
    ):
        raise ValueError("Work owner bytes differ in managed worktree")
    if plan.project_kind == "internal":
        assert plan.source_pins is not None
        target_pins = _internal_pins(target, target_ref, target_relative)
        if any(
            target_pins[key]["sha256"] != plan.source_pins[key]["sha256"]
            for key in ("root_manifest", "declaration", "work")
        ):
            raise ValueError("Selected project bytes differ in managed worktree")
    return target


def _find_saved_session(store: Store, plan: StartPlan) -> dict | None:
    sessions_dir = store.root / "sessions"
    if sessions_dir.is_symlink() or (sessions_dir.exists() and not sessions_dir.is_dir()):
        raise ValueError("Saved session directory is unsafe; recovery required")
    matches = []
    if sessions_dir.exists():
        for folder in sessions_dir.iterdir():
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError("Saved session entry is unsafe; recovery required")
            record = folder / "session.json"
            if record.is_symlink() or not record.is_file() or record.stat().st_size > 2_000_000:
                raise ValueError("Saved session unreadable; recovery required")
            try:
                session = store.read(folder.name)
            except (OSError, ValueError, UnicodeError) as exc:
                raise ValueError("Saved session unreadable; recovery required") from exc
            if not isinstance(session, dict) or session.get("id") != folder.name:
                raise ValueError("Saved session identity changed; recovery required")
            if session.get("work_session_id") == plan.work_session_id:
                matches.append(session)
    if len(matches) > 1:
        raise ValueError("Managed work session has multiple saved sessions")
    if matches and (
        matches[0]["project"] != plan.worktree_path
        or matches[0]["project_id"] != plan.project_id
        or (
            plan.project_kind == "internal"
            and (
                matches[0].get("replica_id") != plan.replica_id
                or matches[0].get("private_state_root")
                != str(
                    Path(plan.worktree_path) / ".counterfoil/state/projects" / plan.project_id
                )
            )
        )
    ):
        raise ValueError("Managed saved session belongs to another checkout")
    return matches[0] if matches else None


def _append_once(journal: WorkSessionStore, plan: StartPlan, kind: str, payload: dict) -> None:
    view = journal.read(plan.work_session_id)
    prior = next((event for event in view.events if event.kind == kind), None)
    if prior:
        if _plain_json(prior.payload) != payload:
            raise ValueError("Existing lifecycle evidence differs; recovery required")
        return
    journal.append(
        plan.work_session_id,
        expected_revision=view.revision,
        kind=kind,
        request_digest=plan.digest,
        retry_key="start:" + _canonical_digest([plan.retry_key, kind])[:40],
        payload=payload,
    )


def _revalidate_start_source(plan: StartPlan, *, allow_owned_worktree: bool) -> None:
    """Compare source and fetched local refs without remote I/O under locks."""
    project = Path(plan.repository.project_path)
    if directory_identity(project) != (
        plan.repository.project_device,
        plan.repository.project_inode,
    ):
        raise ValueError("Git checkout identity changed during start")
    manifest, ref, selected = _selected_manifest(project, plan.project_id)
    expected_root_id = plan.root_project_id or plan.project_id
    if manifest["project_id"] != expected_root_id or ref.project_id != plan.project_id:
        raise ValueError("Project identity or runtime contract changed during start")
    policy = require_work_session_policy(manifest)
    if not _committed_manifest_matches(project, manifest):
        raise ValueError("Committed work-session policy differs from checkout during start")
    if _canonical_digest(manifest["work_session"]) != plan.policy_digest:
        raise ValueError("Committed work-session policy changed during start")
    relative, work_digest = _work_file(project, selected, plan.work_ref, ref=ref)
    if work_digest != plan.work_sha256:
        raise ValueError("Work owner bytes changed during start")
    if committed_file_pin(project, relative, limit=256_000)["sha256"] != plan.work_sha256:
        raise ValueError("Work owner differs from committed start bytes")
    if plan.project_kind == "internal":
        if plan.source_pins != _internal_pins(project, ref, relative):
            raise ValueError("Selected project source path or bytes changed during start")
    current = inspect_repository(project, policy, observe_remote=False)
    expected = plan.repository
    if not _work_matches_base(
        project, relative, plan.work_sha256, expected.integration_oid or expected.head_oid
    ):
        raise ValueError("Work owner differs from committed start base")
    fields = (
        "project_path",
        "project_device",
        "project_inode",
        "common_dir",
        "common_device",
        "common_inode",
        "repository_format",
        "head_ref",
        "head_oid",
        "integration_ref",
        "integration_oid",
        "upstream_ref",
        "status_porcelain",
    )
    if any(getattr(current, field) != getattr(expected, field) for field in fields):
        raise ValueError("stale Git source snapshot during start")
    if current.findings:
        raise ValueError("Git source is no longer ready: " + ", ".join(current.findings))
    required_upstream_oid = (
        expected.remote_oid if plan.publication == "remote-required" else expected.upstream_oid
    )
    if current.upstream_oid != required_upstream_oid:
        raise ValueError("Fetched upstream ref differs from previewed remote OID")
    before = {tuple(item.as_dict().values()) for item in expected.worktrees}
    after = {tuple(item.as_dict().values()) for item in current.worktrees}
    if allow_owned_worktree:
        extras = after - before
        if before - after or any(
            item[0] != plan.worktree_path or item[2] != plan.branch_ref for item in extras
        ):
            raise ValueError("Unrelated Git worktree changed during start")
    elif before != after:
        raise ValueError("stale Git worktree list during start")


def _assert_start_retry_binding(
    view: WorkSessionView,
    *,
    project_id: str,
    repository: RepositorySnapshot,
    state_root: Path,
    work_ref: str,
    work_sha256: str,
    policy_digest: str,
    expected_digest: str,
    retry_key: str,
    publication: str,
    remote: str | None,
    project_kind: str = "main",
    source_pins: dict | None = None,
    replica_id: str | None = None,
) -> None:
    """Refuse a receipt or intent not owned by this exact source and state root."""
    identity = view.identity
    target = _start_path(state_root, identity.project_id, identity.work_session_id)
    if (
        identity.project_id != project_id
        or identity.project_path != str(target)
        or identity.work_ref != work_ref
        or identity.integration_ref != repository.integration_ref
        or identity.publication != publication
        or identity.remote != remote
        or identity.project_kind != project_kind
        or (
            project_kind == "internal"
            and (
                identity.root_policy_digest != policy_digest
                or identity.root_manifest_sha256 != source_pins["root_manifest"]["sha256"]
                or identity.declaration_sha256 != source_pins["declaration"]["sha256"]
                or identity.work_sha256 != work_sha256
                or identity.replica_id != replica_id
            )
        )
        or view.events[0].retry_key != retry_key
        or view.events[0].request_digest != expected_digest
    ):
        raise ValueError("Start retry belongs to another source checkout or request")
    intent = next((event for event in view.events if event.kind == "provision-intent"), None)
    active = next((event for event in view.events if event.kind == "active"), None)
    if active and intent is None:
        raise ValueError("Active start lacks source-bound provision intent")
    if intent is None:
        return
    plan = _plain_json(intent.payload["plan"])
    if not isinstance(plan, dict) or not isinstance(plan.get("repository"), dict):
        raise ValueError("Invalid source-bound provision intent")
    original = plan["repository"]
    pins = (
        "project_path",
        "project_device",
        "project_inode",
        "common_dir",
        "common_device",
        "common_inode",
    )
    if (
        intent.request_digest != expected_digest
        or plan.get("digest") != expected_digest
        or plan.get("retry_key") != retry_key
        or plan.get("project_id") != identity.project_id
        or plan.get("work_session_id") != identity.work_session_id
        or plan.get("worktree_path") != str(target)
        or plan.get("state_root") != str(state_root)
        or plan.get("work_ref") != work_ref
        or plan.get("work_sha256") != work_sha256
        or plan.get("policy_digest") != policy_digest
        or (
            project_kind == "internal"
            and (
                plan.get("project_kind") != project_kind
                or plan.get("source_pins") != source_pins
                or plan.get("replica_id") != replica_id
            )
        )
        or any(original.get(pin) != getattr(repository, pin) for pin in pins)
    ):
        raise ValueError("Start retry source checkout, policy or request changed")
    if active:
        receipt = _plain_json(active.payload["receipt"])
        if not isinstance(receipt, dict) or (
            receipt.get("plan_digest") != expected_digest
            or receipt.get("work_session_id") != identity.work_session_id
            or receipt.get("project_id") != project_id
            or receipt.get("work_ref") != work_ref
            or receipt.get("worktree_path") != str(target)
            or (
                project_kind == "internal"
                and (
                    receipt.get("project_kind") != project_kind
                    or receipt.get("replica_id") != replica_id
                    or receipt.get("root_manifest_sha256")
                    != source_pins["root_manifest"]["sha256"]
                    or receipt.get("declaration_sha256") != source_pins["declaration"]["sha256"]
                    or receipt.get("work_sha256") != work_sha256
                )
            )
        ):
            raise ValueError("Active receipt differs from source-bound start intent")


def _revalidate_start_checkout(
    plan: StartPlan,
    target: Path,
    *,
    expected_identity: tuple[int, int],
    expected_replica_id: str,
) -> None:
    """Pin the managed checkout again immediately before active publication."""
    if directory_identity(target) != expected_identity:
        raise ValueError("Managed checkout directory identity changed during start")
    if (
        git_command(target, "rev-parse", "--show-toplevel") != str(target)
        or git_command(target, "symbolic-ref", "-q", "HEAD") != plan.branch_ref
        or git_command(target, "rev-parse", "HEAD") != plan.repository.integration_oid
    ):
        raise ValueError("Managed checkout HEAD or branch changed during start")
    common_text = git_command(target, "rev-parse", "--git-common-dir")
    common = Path(common_text)
    if not common.is_absolute():
        common = target / common
    common = common.resolve(strict=True)
    if common != Path(plan.repository.common_dir) or directory_identity(common) != (
        plan.repository.common_device,
        plan.repository.common_inode,
    ):
        raise ValueError("Managed checkout repository identity changed during start")
    if git_command(target, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("Managed checkout became dirty during start")
    if plan.project_kind == "internal":
        _assert_selected_private_namespace(target, plan.project_id, require_replica=True)
    manifest, ref, selected = _selected_manifest(target, plan.project_id)
    if (
        manifest["project_id"] != (plan.root_project_id or plan.project_id)
        or ref.project_id != plan.project_id
        or not _committed_manifest_matches(target, manifest)
        or _canonical_digest(manifest["work_session"]) != plan.policy_digest
    ):
        raise ValueError("Managed checkout policy or project identity changed")
    relative, work_digest = _work_file(target, selected, plan.work_ref, ref=ref)
    if work_digest != plan.work_sha256:
        raise ValueError("Managed checkout Work bytes changed during start")
    if plan.project_kind == "internal":
        assert plan.source_pins is not None
        target_pins = _internal_pins(target, ref, relative)
        if any(
            target_pins[key]["sha256"] != plan.source_pins[key]["sha256"]
            for key in ("root_manifest", "declaration", "work")
        ):
            raise ValueError("Managed checkout selected project bytes changed")
        replica_id = ref.replica_id
    else:
        replica_id = load_replica(target, expected_project_id=plan.project_id).replica_id
    if replica_id != expected_replica_id:
        raise ValueError("Managed checkout replica identity changed during start")
    if directory_identity(target) != expected_identity:
        raise ValueError("Managed checkout directory identity changed during start")


def apply_work_session_start(
    project: Path,
    work_ref: str,
    *,
    state_root: Path,
    project_id: str | None = None,
    expected_digest: str,
    retry_key: str,
    integration_ref: str | None = None,
    publication: str | None = None,
    remote: str | None = None,
) -> StartReceipt:
    """Resume or publish one digest-pinned start without deleting uncertain bytes."""
    assert_work_session_writes_enabled()
    if not isinstance(expected_digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", expected_digest
    ):
        raise ValueError("Exact start plan digest is required")
    # A prior intent carries the plan after provisioning changes Git's listing.
    supplied = project.expanduser().absolute()
    directory_identity(supplied)
    if supplied.resolve(strict=True) != supplied:
        raise ValueError("Symlinked project checkout refused")
    state_root = state_root.expanduser().absolute()
    if state_root.is_relative_to(supplied) or state_root.is_symlink():
        raise ValueError("Managed session state must be external and exact")
    manifest, ref, selected = _selected_manifest(supplied, project_id)
    _require_internal_declaration_committed(supplied, ref)
    policy = require_work_session_policy(manifest)
    if not _committed_manifest_matches(supplied, manifest):
        raise ValueError("Committed work-session policy differs from checkout during start")
    if not isinstance(retry_key, str) or not _START_KEY.fullmatch(retry_key):
        raise ValueError("A stable start retry key is required")
    relative, work_sha256 = _work_file(supplied, selected, work_ref, ref=ref)
    source_pins = _internal_pins(supplied, ref, relative) if ref.kind == "internal" else None
    policy_digest = _canonical_digest(manifest["work_session"])
    caller_repository = inspect_repository(supplied, policy, observe_remote=False)
    identifier = _start_id(
        ref.project_id,
        retry_key,
        work_ref,
        work_sha256,
        policy_digest,
        state_root,
        caller_repository,
        source_pins,
    )
    replica_id = (
        str(uuid.uuid5(uuid.NAMESPACE_URL, "counterfoil-managed-replica:" + identifier))
        if ref.kind == "internal"
        else None
    )
    journal = WorkSessionStore(state_root)
    existing = None
    if (state_root / "work-sessions" / identifier).exists():
        existing = journal.read(identifier)
        _assert_start_retry_binding(
            existing,
            project_id=ref.project_id,
            repository=caller_repository,
            state_root=state_root,
            work_ref=work_ref,
            work_sha256=work_sha256,
            policy_digest=policy_digest,
            expected_digest=expected_digest,
            retry_key=retry_key,
            publication=policy.publication,
            remote=policy.remote,
            project_kind=ref.kind,
            source_pins=source_pins,
            replica_id=replica_id,
        )
        intent = next(
            (event for event in existing.events if event.kind == "provision-intent"), None
        )
        if intent and intent.request_digest != expected_digest:
            raise ValueError("Start retry digest differs from published intent")
        active = next((event for event in existing.events if event.kind == "active"), None)
        if active:
            receipt = StartReceipt.from_dict(dict(active.payload["receipt"]))
            if receipt.plan_digest != expected_digest:
                raise ValueError("Start retry digest differs from active receipt")
            if (
                (
                    integration_ref is not None
                    and integration_ref != existing.identity.integration_ref
                )
                or (publication is not None and publication != receipt.publication)
                or (remote is not None and remote != receipt.remote)
            ):
                raise ValueError("CLI confirmation differs from committed start policy")
            return receipt
    if existing and intent:
        plan_value = dict(intent.payload["plan"])
        # Git's current worktree listing includes the provisioned checkout.
        if plan_value["digest"] != expected_digest:
            raise ValueError("Start retry digest differs from published plan")
        plan = StartPlan.from_dict(plan_value)
        if policy_digest != plan.policy_digest:
            raise ValueError("Committed policy changed during start; recovery required")
    else:
        plan = preview_work_session_start(
            supplied,
            work_ref,
            state_root=state_root,
            project_id=project_id,
            retry_key=retry_key,
            integration_ref=integration_ref,
            publication=publication,
            remote=remote,
        )
        if plan.digest != expected_digest:
            raise ValueError("stale start plan digest; preview again")
        if not plan.ready:
            raise ValueError("Start plan has blockers: " + ", ".join(plan.findings))
    if plan.repository.integration_oid is None:
        raise ValueError("Missing integration commit")
    if (
        (integration_ref is not None and integration_ref != plan.repository.integration_ref)
        or (publication is not None and publication != plan.publication)
        or (remote is not None and remote != plan.remote)
    ):
        raise ValueError("CLI confirmation differs from committed start policy")

    # The planned identity and complete provision intent commit before any Git mutation.
    if not existing or intent is None:
        with git_lifecycle_lock(plan.repository):
            raced = (
                journal.read(identifier)
                if (state_root / "work-sessions" / identifier).exists()
                else None
            )
            if raced is not None:
                _assert_start_retry_binding(
                    raced,
                    project_id=ref.project_id,
                    repository=caller_repository,
                    state_root=state_root,
                    work_ref=work_ref,
                    work_sha256=work_sha256,
                    policy_digest=policy_digest,
                    expected_digest=expected_digest,
                    retry_key=retry_key,
                    publication=policy.publication,
                    remote=policy.remote,
                    project_kind=ref.kind,
                    source_pins=source_pins,
                    replica_id=replica_id,
                )
                active = next((event for event in raced.events if event.kind == "active"), None)
                if active:
                    receipt = StartReceipt.from_dict(dict(active.payload["receipt"]))
                    if receipt.plan_digest != expected_digest:
                        raise ValueError("Start retry digest differs from active receipt")
                    return receipt
                prior_intent = next(
                    (event for event in raced.events if event.kind == "provision-intent"), None
                )
                if prior_intent is not None and prior_intent.request_digest != expected_digest:
                    raise ValueError("Start retry digest differs from published intent")
            with project_lock(supplied), state_directory_lock(supplied / ".counterfoil/state"):
                _revalidate_start_source(
                    plan, allow_owned_worktree=bool(raced and prior_intent)
                )
                if raced is None:
                    identity = WorkSessionIdentity(
                        plan.work_session_id,
                        plan.project_id,
                        plan.worktree_path,
                        work_ref,
                        plan.repository.integration_ref,
                        plan.publication,
                        plan.remote,
                        project_kind=plan.project_kind,
                        root_policy_digest=(
                            plan.policy_digest if plan.project_kind == "internal" else None
                        ),
                        root_manifest_sha256=plan.root_manifest_sha256,
                        declaration_sha256=plan.declaration_sha256,
                        work_sha256=(
                            plan.work_sha256 if plan.project_kind == "internal" else None
                        ),
                        replica_id=plan.replica_id,
                    )
                    journal.create(identity, request_digest=plan.digest, retry_key=retry_key)
                _append_once(journal, plan, "provision-intent", {"plan": plan.as_dict()})
        _start_checkpoint("after-provision-intent")

    # Fetch and remote observation are outside every lifecycle/project/state lock.
    if plan.publication == "remote-required":
        upstream = plan.repository.upstream_ref
        if upstream is None or plan.repository.remote_oid is None:
            raise ValueError("Remote upstream is unavailable")
        branch = upstream.removeprefix(f"refs/remotes/{plan.remote}/")
        git_command(
            supplied,
            "fetch",
            "--no-tags",
            plan.remote or "",
            f"refs/heads/{branch}:{upstream}",
            timeout=30,
        )
        observed = inspect_repository(
            supplied, require_work_session_policy(load_project(supplied))
        )
        if observed.remote_oid != plan.repository.remote_oid:
            raise ValueError("Remote ref changed after start preview; recovery required")

    with git_lifecycle_lock(plan.repository):
        current_view = journal.read(identifier)
        _assert_start_retry_binding(
            current_view,
            project_id=ref.project_id,
            repository=caller_repository,
            state_root=state_root,
            work_ref=work_ref,
            work_sha256=work_sha256,
            policy_digest=policy_digest,
            expected_digest=expected_digest,
            retry_key=retry_key,
            publication=policy.publication,
            remote=policy.remote,
            project_kind=ref.kind,
            source_pins=source_pins,
            replica_id=replica_id,
        )
        active = next((event for event in current_view.events if event.kind == "active"), None)
        if active:
            receipt = StartReceipt.from_dict(dict(active.payload["receipt"]))
            if receipt.plan_digest != expected_digest:
                raise ValueError("Start retry digest differs from active receipt")
            return receipt
        _revalidate_start_source(plan, allow_owned_worktree=True)
        _append_once(journal, plan, "provisioning", {})
        target = _branch_and_checkout(plan)
        _revalidate_start_source(plan, allow_owned_worktree=True)
        checkout_identity = directory_identity(target)
        if plan.project_kind == "internal":
            assert plan.replica_id is not None
            checkout_ref = resolve_project(target, plan.project_id)
            checkout_ref = initialize_project_replica(checkout_ref, plan.replica_id)
            actual_replica_id = checkout_ref.require_replica()
        else:
            replica = load_or_create_replica(target)
            actual_replica_id = replica.replica_id
        _start_checkpoint("after-replica-creation")
        from .store import Store

        store = Store(state_root)
        saved = _find_saved_session(store, plan)
        if saved is None:
            saved = store.create(
                checkout_ref if plan.project_kind == "internal" else target,
                project_bound=True,
                work_session_id=plan.work_session_id,
            )
        if saved["work_ref"] != work_ref:
            if saved["work_ref"] is not None:
                raise ValueError("Saved session has another selected work")
            # Portability is the start gate; a full evidence assessment belongs to
            # explicit check/review and may legitimately report missing evidence.
            store.update(
                saved["id"],
                lambda value: value.update(
                    {"work_ref": work_ref, "lane_ref": None, "worker_ref": None}
                ),
            )
        _start_checkpoint("after-saved-session-creation")
        _revalidate_start_checkout(
            plan,
            target,
            expected_identity=checkout_identity,
            expected_replica_id=actual_replica_id,
        )
        checkout_device, checkout_inode = checkout_identity
        receipt = StartReceipt(
            plan.work_session_id,
            saved["id"],
            plan.project_id,
            work_ref,
            plan.worktree_path,
            checkout_device,
            checkout_inode,
            plan.repository.common_dir,
            plan.repository.common_device,
            plan.repository.common_inode,
            plan.branch_ref,
            plan.repository.integration_oid,
            git_command(target, "rev-parse", "HEAD"),
            actual_replica_id,
            plan.policy_digest,
            plan.publication,
            plan.remote,
            plan.digest,
            project_kind=plan.project_kind,
            root_policy_digest=(
                plan.policy_digest if plan.project_kind == "internal" else None
            ),
            root_manifest_sha256=plan.root_manifest_sha256,
            declaration_sha256=plan.declaration_sha256,
            work_sha256=plan.work_sha256 if plan.project_kind == "internal" else None,
        )
        _revalidate_start_source(plan, allow_owned_worktree=True)
        _revalidate_start_checkout(
            plan,
            target,
            expected_identity=checkout_identity,
            expected_replica_id=actual_replica_id,
        )
        _append_once(journal, plan, "checkout", {"receipt": receipt.as_dict()})
        _revalidate_start_source(plan, allow_owned_worktree=True)
        _revalidate_start_checkout(
            plan,
            target,
            expected_identity=checkout_identity,
            expected_replica_id=actual_replica_id,
        )
        _append_once(journal, plan, "active", {"receipt": receipt.as_dict()})
        return receipt


def new_project_session(store: Store, project: Path, purpose: str = "") -> dict:
    """Create a fresh project-bound session without the purpose reuse path."""
    project = project.expanduser().resolve(strict=True)
    if len(purpose) > 4_000:
        raise ValueError("Session purpose is too long")
    # Create fresh ignores the launch environment, so the binding is given none.
    request = BindingRequest(store, Intent.CREATE_FRESH, {}, project=project, purpose=purpose)
    return require_bound(request).session


def bootstrap_destination(name: str, parent: Path | None = None) -> Path:
    """Calculate one safe, exact destination without creating it."""
    if not isinstance(name, str) or not name or name in {".", ".."} or Path(name).name != name:
        raise ValueError("Project name must be one directory name")
    root = (parent.expanduser() if parent is not None else Path.home() / "Projects").resolve()
    return root / name


def bootstrap_project(name: str, parent: Path | None = None) -> dict:
    """Exclusively create, revalidate, and adopt one empty project directory."""
    destination = bootstrap_destination(name, parent)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    try:
        destination.mkdir(mode=0o755)
    except FileExistsError as exc:
        raise ValueError(f"Bootstrap destination already exists: {destination}") from exc
    if destination.is_symlink():
        raise ValueError(f"Bootstrap destination became a symlink: {destination}")
    resolved = destination.resolve(strict=True)
    if resolved != destination or not destination.is_dir():
        raise ValueError(f"Bootstrap destination is not the created directory: {destination}")
    manifest = initialize(destination, expected_identity=directory_identity(destination))
    return {"project": str(destination), "manifest": manifest}


def _source(path: Path, role: str, *, declared_context: bool = False) -> dict:
    """Describe one locally readable source without changing it."""
    base = {
        "path": str(path),
        "role": role,
        "declared_context": declared_context,
        "size_bytes": None,
    }
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return {**base, "availability": "unavailable", "digest": None, "modified_at": None}
    except OSError:
        return {**base, "availability": "refused", "digest": None, "modified_at": None}
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            return {**base, "availability": "refused", "digest": None, "modified_at": None}
        data = b"".join(iter(lambda: os.read(fd, 65_536), b""))
        after = os.fstat(fd)
        if (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) != (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        ):
            return {**base, "availability": "refused", "digest": None, "modified_at": None}
    finally:
        os.close(fd)
    return {
        **base,
        "availability": "available",
        "digest": hashlib.sha256(data).hexdigest(),
        "modified_at": metadata.st_mtime_ns,
        "size_bytes": metadata.st_size,
    }


def context_inventory(project: Path | ProjectRef) -> dict:
    """Return exact selected context sources; never claim model acknowledgment."""
    selected = project if isinstance(project, ProjectRef) else None
    project = selected.repository if selected else project.expanduser().resolve(strict=True)
    read_manifest = (
        (lambda: load_project_ref(selected)) if selected else (lambda: load_project(project))
    )
    read_context = (
        (lambda: project_context_for(selected))
        if selected
        else (lambda: project_context(project))
    )
    manifest = read_manifest()
    current = read_context()
    declared = manifest.get("context", [])
    entry_roles = {
        "AGENTS.md": "project entry card",
        "CLAUDE.md": "Claude provider discovery",
        "GEMINI.md": "Gemini provider discovery",
    }
    sources = [
        *[
            _source(project / name, entry_roles[name])
            for name in ENTRY_FILES
            if selected is None or selected.kind == "main"
        ],
        _source(
            selected.declaration_path if selected else safe_path(project, MANIFEST),
            "project manifest",
        ),
        _source(safe_path(project, manifest["method_file"]), "project method"),
        _source(safe_path(project, manifest["guide_file"]), "project guide"),
        *[
            _source(safe_path(project, relative), "declared context", declared_context=True)
            for relative in declared
        ],
    ]
    if (
        read_manifest() != manifest
        or read_context()["method_digest"] != current["method_digest"]
    ):
        raise ValueError("Project context changed during inventory; refresh and retry")
    sources = [
        {
            **source,
            "transport": "embedded"
            if source["declared_context"]
            else ("embedded" if source["role"] == "project guide" else "represented")
            if selected is not None and selected.kind == "internal"
            else source_transport(Path(source["path"]), manifest),
        }
        for source in sources
    ]
    return {
        "project": str(project),
        "project_id": manifest["project_id"],
        "manifest": manifest,
        "method_revision": current["method_revision"],
        "method_digest": current["method_digest"],
        "declared_context_status": "declared" if declared else "not declared",
        "prepared_status": "prepared",
        "observed_status": "not observed",
        "sources": sources,
        "limits": (
            "Prepared sources are local inputs; they do not prove a provider received, "
            "acknowledged, or followed them."
        ),
    }
