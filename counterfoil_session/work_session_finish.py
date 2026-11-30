"""Checked, digest-pinned reconciliation and publication of managed work sessions.

The work branch and checkout are immutable inputs to this operation.  Only a
session-owned detached candidate worktree is provisional; main is advanced by
its checked-out owner, never by writing a ref behind that checkout.
"""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import signal
import stat
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .assessment_rules import evaluate
from .assessment_sources import assert_pins, inspect_work
from .git_workspace import (
    committed_file_pin,
    git_bytes,
    git_command,
    git_lifecycle_lock,
    inspect_repository,
)
from .project import (
    MAX_MANIFEST_BYTES,
    directory_identity,
    require_work_session_policy,
)
from .project_scope import ProjectRef, load_project_ref, resolve_project
from .store import Store
from .work_session import (
    FinishPlan,
    FinishReceipt,
    StartPlan,
    StartReceipt,
    WorkSessionState,
)
from .work_session_store import WorkSessionStore, assert_work_session_writes_enabled

_MAX_CHECK_OUTPUT = 64_000
_MAX_CANDIDATES = 32


def _checkpoint(phase: str) -> None:
    """Crash-injection boundary after durable candidate/publication side effects."""


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _writes_enabled() -> None:
    assert_work_session_writes_enabled()


def _event(view: object, kind: str):
    return next((row for row in view.events if row.kind == kind), None)  # type: ignore[attr-defined]


def _append(
    journal: WorkSessionStore,
    identifier: str,
    kind: str,
    payload: dict[str, Any],
    *,
    key: str,
) -> None:
    view = journal.read(identifier)
    retry = (
        "finish-" + hashlib.sha256(f"{key}:{kind}:{_digest(payload)}".encode()).hexdigest()[:48]
    )
    prior = next((row for row in view.events if row.retry_key == retry), None)
    if prior is not None:
        if (
            prior.kind != kind
            or prior.request_digest != _digest(payload)
            or prior.as_dict()["payload"] != payload
        ):
            raise ValueError("Finish lifecycle retry key changed")
        return
    journal.append(
        identifier,
        expected_revision=view.revision,
        kind=kind,
        request_digest=_digest(payload),
        retry_key=retry,
        payload=payload,
    )


@dataclass(frozen=True)
class _Binding:
    project_ref: ProjectRef
    journal: WorkSessionStore
    start_plan: StartPlan
    start: StartReceipt
    saved: dict[str, Any]
    policy: Any


def _binding(ref: ProjectRef, identifier: str, state_root: Path) -> _Binding:
    if not isinstance(ref, ProjectRef):
        raise ValueError("An exact ProjectRef is required")
    journal = WorkSessionStore(state_root)
    view = journal.read(identifier)
    intent = _event(view, "provision-intent")
    active = _event(view, "active")
    if intent is None or active is None:
        raise ValueError("Managed work session has no completed start")
    start_plan = StartPlan.from_dict(dict(intent.payload["plan"]))
    start = StartReceipt.from_dict(dict(active.payload["receipt"]))
    repository = Path(start_plan.repository.project_path)
    # Compare the supplied key to journal authority before resolving its
    # declaration/replica, so a mismatched sibling is never read as context.
    if (
        ref.repository != repository
        or ref.project_id != start.project_id
        or ref.kind != start.project_kind
    ):
        raise ValueError("Managed finish project identity mismatch")
    load_project_ref(ref)
    if (
        start.work_session_id != identifier
        or view.identity.project_id != start.project_id
        or view.identity.project_path != start.worktree_path
        or view.identity.work_ref != start.work_ref
        or start_plan.worktree_path != start.worktree_path
        or start_plan.state_root != str(state_root)
        or start_plan.policy_digest != start.policy_digest
        or start_plan.branch_ref != start.branch_ref
        or start_plan.repository.common_dir != start.common_dir
        or start_plan.repository.common_device != start.common_device
        or start_plan.repository.common_inode != start.common_inode
        or (
            view.identity.replica_id is not None
            and view.identity.replica_id != start.replica_id
        )
    ):
        raise ValueError("Managed finish project, checkout, or replica identity mismatch")
    if directory_identity(repository) != (
        start_plan.repository.project_device,
        start_plan.repository.project_inode,
    ) or directory_identity(Path(start.common_dir)) != (
        start.common_device,
        start.common_inode,
    ):
        raise ValueError("Managed finish repository identity changed")
    saved = Store(state_root).read(start.saved_session_id)
    if (
        saved.get("work_session_id") != identifier
        or saved.get("project_id") != ref.project_id
        or saved.get("project") != start.worktree_path
        or saved.get("work_ref") != start.work_ref
    ):
        raise ValueError("Managed finish saved-session binding changed")
    if ref.kind == "internal":
        checkout_ref = resolve_project(Path(start.worktree_path), ref.project_id)
        if checkout_ref.require_replica() != start.replica_id:
            raise ValueError("Managed finish selected replica changed")
    else:
        from .replica import load_replica

        if load_replica(Path(start.worktree_path)).replica_id != start.replica_id:
            raise ValueError("Managed finish checkout replica changed")
    raw_policy = git_bytes(
        repository,
        "show",
        f"{start.base_oid}:.counterfoil/project.json",
        max_output=MAX_MANIFEST_BYTES + 1,
    )
    manifest = json.loads(raw_policy)
    policy = require_work_session_policy(manifest)
    if _digest(manifest["work_session"]) != start.policy_digest or (
        policy.integration_ref != view.identity.integration_ref
        or policy.publication != view.identity.publication
        or policy.remote != view.identity.remote
        or not policy.required_checks
    ):
        raise ValueError("Pinned committed finish policy changed or lacks checks")
    return _Binding(ref, journal, start_plan, start, saved, policy)


def _worker_findings(binding: _Binding) -> list[str]:
    from .launch import observed_launch

    saved = Store(Path(binding.start_plan.state_root)).read(binding.start.saved_session_id)
    if (
        saved.get("work_session_id") != binding.start.work_session_id
        or saved.get("project_id") != binding.start.project_id
        or saved.get("project") != binding.start.worktree_path
        or saved.get("work_ref") != binding.start.work_ref
    ):
        raise ValueError("Managed finish saved-session binding changed")
    view = binding.journal.read(binding.start.work_session_id)
    associations = {
        row.payload.get("launch_id"): row
        for row in view.events
        if row.kind == "launch-association"
    }
    reserved = _event(view, "launch-reserved")
    requested = _event(view, "spawn-requested")
    failed = _event(view, "spawn-failed")
    failed_launch_id = (
        reserved.payload.get("launch_id")
        if reserved is not None
        and requested is not None
        and failed is not None
        and failed.request_digest == requested.request_digest == reserved.request_digest
        and failed.payload.get("launch_id")
        == requested.payload.get("launch_id")
        == reserved.payload.get("launch_id")
        and failed.payload.get("command_digest") == requested.payload.get("command_digest")
        and failed.payload.get("saved_session_id") == binding.start.saved_session_id
        and failed.payload.get("no_process") is True
        else None
    )
    managed_launch_id = (
        reserved.payload.get("launch_id")
        if reserved is not None and _event(view, "provider-spawned") is not None
        else None
    )
    findings = []
    reconciled_failed_launch = False
    for worker in saved.get("launches", []):
        association = associations.get(worker.get("id"))
        proven_failed = (
            failed_launch_id is not None
            and worker.get("id") == failed_launch_id
            and worker.get("status") == "launch-failed"
            and worker.get("no_process") is True
            and worker.get("pid") is None
            and worker.get("launcher") == "counterfoil"
            and worker.get("project_id") == binding.start.project_id
            and worker.get("work_ref") == binding.start.work_ref
        )
        reconciled_failed_launch = reconciled_failed_launch or proven_failed
        if (
            worker.get("id") != managed_launch_id
            and not proven_failed
            and (
                association is None
                or association.payload.get("saved_session_id") != binding.start.saved_session_id
                or association.payload.get("work_ref") != binding.start.work_ref
                or association.payload.get("provider") != worker.get("provider")
            )
        ):
            findings.append("worker-unassociated")
        if worker.get("launcher") == "external":
            acknowledged = any(
                row.kind == "quiescence"
                and row.sequence > (association.sequence if association is not None else 10**9)
                and row.payload.get("launch_id") == worker.get("id")
                and row.payload.get("saved_session_id") == binding.start.saved_session_id
                and row.payload.get("provider_session_id") == worker.get("provider_session_id")
                and row.payload.get("work_ref") == binding.start.work_ref
                and row.payload.get("observed_state") == "not-running"
                and row.payload.get("declared_quiescent") is True
                for row in view.events
            )
            if not acknowledged:
                findings.append("external-worker-quiescence-unknown")
            continue
        state = observed_launch(worker)["process_observation"]["state"]
        if state != "not-running":
            findings.append("worker-" + state)
    phases = {row.kind for row in view.events}
    if (
        "launch-reserved" in phases
        and "provider-spawned" not in phases
        and not reconciled_failed_launch
    ):
        findings.append("launch-reservation-unreconciled")
    if "provider-spawned" in phases:
        launch_id = None if reserved is None else reserved.payload.get("launch_id")
        if launch_id is None or not any(
            row.get("id") == launch_id for row in saved.get("launches", [])
        ):
            findings.append("managed-worker-unreconciled")
    return findings


def _work_findings(binding: _Binding) -> tuple[str, list[str]]:
    start = binding.start
    checkout = Path(start.worktree_path)
    findings = []
    if checkout.resolve(strict=True) != checkout or directory_identity(checkout) != (
        start.checkout_device,
        start.checkout_inode,
    ):
        raise ValueError("Managed work checkout identity changed")
    if git_command(checkout, "rev-parse", "--show-toplevel") != str(checkout):
        raise ValueError("Managed work checkout was replaced")
    common = Path(git_command(checkout, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = checkout / common
    if common.resolve(strict=True) != Path(start.common_dir):
        raise ValueError("Managed work checkout repository changed")
    if (
        git_command(checkout, "symbolic-ref", "-q", "HEAD", allow_failure=True)
        != start.branch_ref
    ):
        findings.append("work-branch-changed")
    head = git_command(checkout, "rev-parse", "HEAD")
    if head == start.base_oid:
        findings.append("empty-work-head")
    if (
        git_command(checkout, "merge-base", start.base_oid, head, allow_failure=True)
        != start.base_oid
    ):
        findings.append("work-head-not-based-on-start")
    if git_command(checkout, "status", "--porcelain=v1", "--untracked-files=all"):
        findings.append("dirty-work-checkout")
    try:
        committed_file_pin(checkout, ".counterfoil/project.json", limit=MAX_MANIFEST_BYTES)
        relative = start.work_ref.removeprefix("file:").split("#", 1)[0]
        committed_file_pin(checkout, relative, limit=256_000)
        if start.project_kind == "internal":
            declaration = binding.start_plan.source_pins["declaration"]["path"]  # type: ignore[index]
            committed_file_pin(checkout, str(declaration), limit=MAX_MANIFEST_BYTES)
    except (OSError, ValueError):
        findings.append("hidden-uncommitted-work-source")
    work_policy_bytes = git_bytes(
        checkout,
        "show",
        f"{head}:.counterfoil/project.json",
        allow_failure=True,
        max_output=MAX_MANIFEST_BYTES + 1,
    )
    try:
        current_policy = json.loads(work_policy_bytes)["work_session"]
    except (ValueError, KeyError, TypeError):
        current_policy = None
    if current_policy is None or _digest(current_policy) != start.policy_digest:
        findings.append("work-branch-policy-changed")
    return head, findings


def _remote_oid(binding: _Binding) -> str | None:
    if binding.policy.publication == "local-only":
        return None
    upstream = binding.start_plan.repository.upstream_ref
    remote = binding.start.remote
    if not upstream or not remote or not upstream.startswith(f"refs/remotes/{remote}/"):
        raise ValueError("Pinned integration upstream is missing")
    branch = upstream.removeprefix(f"refs/remotes/{remote}/")
    ref = f"refs/heads/{branch}"
    lines = git_command(
        binding.project_ref.repository, "ls-remote", "--exit-code", remote, ref, timeout=30
    ).splitlines()
    exact = [line.split("\t", 1)[0] for line in lines if line.endswith("\t" + ref)]
    if len(exact) != 1 or len(exact[0]) not in {40, 64}:
        raise ValueError("Remote integration ref unavailable")
    return exact[0]


def _fetch_remote(binding: _Binding, expected: str) -> None:
    upstream = binding.start_plan.repository.upstream_ref
    assert upstream is not None and binding.start.remote is not None
    branch = upstream.removeprefix(f"refs/remotes/{binding.start.remote}/")
    # Fetches never run under the lifecycle lock. FETCH_HEAD is only an object pin.
    git_command(
        binding.project_ref.repository,
        "fetch",
        "--no-tags",
        binding.start.remote,
        f"refs/heads/{branch}",
        timeout=60,
    )
    if git_command(binding.project_ref.repository, "rev-parse", "FETCH_HEAD") != expected:
        raise ValueError("Remote integration ref changed during fetch")


def _candidate_path(binding: _Binding, main: str, remote: str | None, work: str) -> Path:
    key = _digest([main, remote, work])[:32]
    return (
        Path(binding.start_plan.state_root)
        / "work-sessions"
        / binding.start.work_session_id
        / "candidates"
        / key
    )


def _candidate_identity(
    path: Path, main: str, remote: str | None, work: str, *, expected_common: str
) -> tuple[str, str]:
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Candidate worktree path is unsafe")
    marker = path / ".git"
    if marker.is_symlink() or not marker.is_file():
        raise ValueError("Candidate worktree Git marker is unsafe")
    if git_command(path, "rev-parse", "--show-toplevel") != str(path):
        raise ValueError("Candidate worktree was replaced")
    common = Path(git_command(path, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = path / common
    if common.resolve(strict=True) != Path(expected_common):
        raise ValueError("Candidate repository identity changed")
    if git_command(path, "symbolic-ref", "-q", "HEAD", allow_failure=True):
        raise ValueError("Integration candidate must be detached")
    head = git_command(path, "rev-parse", "HEAD")
    tree = git_command(path, "rev-parse", "HEAD^{tree}")
    for parent in (main, remote, work):
        if (
            parent
            and git_command(path, "merge-base", parent, head, allow_failure=True) != parent
        ):
            raise ValueError("Candidate no longer descends from every pinned head")
    if git_command(path, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("Integration candidate is dirty")
    return head, tree


def _candidate_metadata(path: Path, *, expected_common: str) -> dict[str, str | int]:
    """Prove the exact directory, Git marker, and linked-worktree admin entry."""
    candidate_device, candidate_inode = directory_identity(path)
    marker = path / ".git"
    marker_stat = marker.lstat()
    if not stat.S_ISREG(marker_stat.st_mode):
        raise ValueError("Candidate Git marker identity is unsafe")
    git_dir = Path(git_command(path, "rev-parse", "--git-dir"))
    if not git_dir.is_absolute():
        git_dir = path / git_dir
    git_dir = git_dir.resolve(strict=True)
    metadata_root = Path(expected_common) / "worktrees"
    directory_identity(metadata_root)
    if git_dir.parent != metadata_root:
        raise ValueError("Candidate Git worktree metadata escaped its repository")
    git_device, git_inode = directory_identity(git_dir)
    backpointer = Path((git_dir / "gitdir").read_text().strip())
    if backpointer.resolve(strict=True) != marker.resolve(strict=True):
        raise ValueError("Candidate Git worktree metadata backpointer changed")
    return {
        "candidate_device": candidate_device,
        "candidate_inode": candidate_inode,
        "git_marker_device": marker_stat.st_dev,
        "git_marker_inode": marker_stat.st_ino,
        "git_dir": str(git_dir),
        "git_dir_device": git_device,
        "git_dir_inode": git_inode,
    }


def _created_candidate(
    binding: _Binding, path: Path, main: str, remote: str | None, work: str
) -> None:
    rows = [
        row.as_dict()["payload"]
        for row in binding.journal.read(binding.start.work_session_id).events
        if row.kind == "candidate-created" and row.payload.get("path") == str(path)
    ]
    expected = {
        "path": str(path),
        "main_oid": main,
        "remote_oid": remote,
        "work_head": work,
        **_candidate_metadata(path, expected_common=binding.start.common_dir),
    }
    if len(rows) != 1 or rows[0] != expected:
        raise ValueError("Candidate creation identity or ownership changed")


def _verified_candidate(
    binding: _Binding, path: Path, main: str, remote: str | None, work: str
) -> tuple[str, str]:
    _created_candidate(binding, path, main, remote, work)
    return _candidate_identity(
        path, main, remote, work, expected_common=binding.start.common_dir
    )


def _build_candidate(
    binding: _Binding, main: str, remote: str | None, work: str
) -> tuple[Path, str, str]:
    path = _candidate_path(binding, main, remote, work)
    parent = path.parent
    if parent.is_symlink():
        raise ValueError("Candidate parent is unsafe")
    if parent.exists() and len(list(parent.iterdir())) >= _MAX_CANDIDATES and not path.exists():
        raise ValueError("Too many retained integration candidates; explicit cleanup required")
    if not path.exists() and not path.is_symlink():
        # Creating the parent is itself a filesystem side effect, so journal
        # ownership before making either directory or Git worktree.
        _append(
            binding.journal,
            binding.start.work_session_id,
            "candidate-intent",
            {
                "path": str(path),
                "main_oid": main,
                "remote_oid": remote,
                "work_head": work,
            },
            key="preview",
        )
    if not parent.exists():
        parent.mkdir(mode=0o700)
        parent_fd = os.open(parent.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    if not path.exists() and not path.is_symlink():
        git_command(
            binding.project_ref.repository, "worktree", "add", "--detach", str(path), main
        )
        _append(
            binding.journal,
            binding.start.work_session_id,
            "candidate-created",
            {
                "path": str(path),
                "main_oid": main,
                "remote_oid": remote,
                "work_head": work,
                **_candidate_metadata(path, expected_common=binding.start.common_dir),
            },
            key="preview",
        )
        _checkpoint("after-candidate-worktree")
    else:
        intent = next(
            (
                row
                for row in binding.journal.read(binding.start.work_session_id).events
                if row.kind == "candidate-intent" and row.payload.get("path") == str(path)
            ),
            None,
        )
        if intent is None or intent.as_dict()["payload"] != {
            "path": str(path),
            "main_oid": main,
            "remote_oid": remote,
            "work_head": work,
        }:
            raise ValueError("Candidate path lacks exact journaled ownership")
    _created_candidate(binding, path, main, remote, work)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Candidate path was replaced")
    if git_command(path, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("Candidate conflict or untracked bytes require explicit recovery")
    current = git_command(path, "rev-parse", "HEAD")
    if current != main:
        try:
            return (
                path,
                *_verified_candidate(binding, path, main, remote, work),
            )
        except ValueError:
            # A crash between the remote merge and work merge can be resumed
            # only when the exact two-parent intermediate commit is provable.
            parents = git_command(path, "rev-list", "--parents", "-n", "1", "HEAD").split()
            if remote is None or parents[1:] != [main, remote]:
                raise ValueError("Partial candidate has uncertain ancestry") from None
            git_command(
                path,
                "-c",
                "user.name=Counterfoil Integration",
                "-c",
                "user.email=counterfoil@localhost.invalid",
                "merge",
                "--no-ff",
                "--no-edit",
                work,
            )
            head, tree = _verified_candidate(binding, path, main, remote, work)
            return path, head, tree
    for oid in (remote, work):
        if oid is None or oid == main:
            continue
        # A conflict is retained as evidence; no work branch is rewritten.
        git_command(
            path,
            "-c",
            "user.name=Counterfoil Integration",
            "-c",
            "user.email=counterfoil@localhost.invalid",
            "merge",
            "--no-ff",
            "--no-edit",
            oid,
        )
    head, tree = _verified_candidate(binding, path, main, remote, work)
    return path, head, tree


def _run_check(path: Path, command: Any) -> dict[str, Any]:
    argv = tuple(command.argv)
    started = time.monotonic()
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    process = subprocess.Popen(
        argv,
        cwd=path,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    output = bytearray()
    complete = False
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            deadline = started + command.timeout_seconds
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("required-check-timeout")
                for key, _ in selector.select(remaining):
                    chunk = os.read(
                        key.fileobj.fileno(), min(8192, _MAX_CHECK_OUTPUT - len(output) + 1)
                    )
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        output.extend(chunk)
                        if len(output) > _MAX_CHECK_OUTPUT:
                            raise ValueError("required-check-output-exceeded")
        process.wait(timeout=max(0.001, deadline - time.monotonic()))
        complete = True
        return {
            "id": command.id,
            "argv_digest": _digest(argv),
            "exit_code": process.returncode,
            "output_sha256": hashlib.sha256(output).hexdigest(),
            "output_bytes": len(output),
            "candidate_oid": git_command(path, "rev-parse", "HEAD"),
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("required-check-unavailable") from exc
    finally:
        if not complete:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process.stdout is not None:
            process.stdout.close()
        process.wait(timeout=2)


def _assess_and_check(
    binding: _Binding, path: Path, main: str, remote: str | None, work: str
) -> tuple[dict, tuple[dict, ...], list[str]]:
    target = (
        resolve_project(path, binding.start.project_id)
        if binding.start.project_kind == "internal"
        else path
    )
    snapshot = inspect_work(target, binding.start.work_ref, sources=[])
    result = evaluate(snapshot)
    assessment = {
        "snapshot_digest": _digest(snapshot),
        "source_versions": snapshot["source_versions"],
        "workstreams": result["workstreams"],
        "findings": result["findings"],
    }
    findings = [
        "structural-assessment-error"
        for finding in result["findings"]
        if finding["severity"] == "error"
    ]
    checks = []
    for command in binding.policy.required_checks:
        candidate_before = _verified_candidate(binding, path, main, remote, work)
        result = _run_check(path, command)
        assert_pins(target, snapshot["source_versions"])
        if _verified_candidate(binding, path, main, remote, work) != candidate_before:
            raise ValueError("Integration candidate changed during required check")
        checks.append(result)
        if result["exit_code"] != 0:
            findings.append("required-check-failed:" + command.id)
    return assessment, tuple(checks), findings


def _finish_plan(
    binding: _Binding,
    *,
    work: str,
    main: str,
    remote: str | None,
    path: Path | None,
    candidate: str | None,
    tree: str | None,
    assessment: dict | None,
    checks: tuple[dict, ...],
    findings: list[str],
    revision: int,
) -> FinishPlan:
    value = {
        "schema": "counterfoil-work-session-finish-plan-v1",
        "work_session_id": binding.start.work_session_id,
        "project_id": binding.start.project_id,
        "project_kind": binding.start.project_kind,
        "replica_id": binding.start.replica_id,
        "saved_session_id": binding.start.saved_session_id,
        "state_root": binding.start_plan.state_root,
        "worktree_path": binding.start.worktree_path,
        "work_head": work,
        "main_oid": main,
        "remote_oid": remote,
        "candidate_path": None if path is None else str(path),
        "candidate_oid": candidate,
        "candidate_tree": tree,
        "publication": binding.start.publication,
        "remote": binding.start.remote,
        "integration_ref": binding.start_plan.repository.integration_ref,
        "policy_digest": binding.start.policy_digest,
        "assessment": assessment,
        "checks": list(checks),
        "findings": list(dict.fromkeys(findings)),
        "revision": revision,
        "ready": not findings and candidate is not None,
    }
    return FinishPlan.from_dict({**value, "digest": _digest(value)})


def _current_main(binding: _Binding):
    snapshot = inspect_repository(
        binding.project_ref.repository, binding.policy, observe_remote=False
    )
    if snapshot.common_dir != binding.start.common_dir or (
        snapshot.common_device,
        snapshot.common_inode,
    ) != (binding.start.common_device, binding.start.common_inode):
        raise ValueError("Integration repository identity changed")
    index_flags = git_command(binding.project_ref.repository, "ls-files", "-v")
    if any(line and line[0] != "H" for line in index_flags.splitlines()):
        snapshot = replace(snapshot, findings=(*snapshot.findings, "opaque-main-index-flags"))
    if snapshot.integration_oid is not None:
        current_manifest = git_bytes(
            binding.project_ref.repository,
            "show",
            f"{snapshot.integration_oid}:.counterfoil/project.json",
            allow_failure=True,
            max_output=MAX_MANIFEST_BYTES + 1,
        )
        try:
            current_policy = json.loads(current_manifest)["work_session"]
        except (ValueError, KeyError, TypeError):
            current_policy = None
        if current_policy is None or _digest(current_policy) != binding.start.policy_digest:
            snapshot = replace(snapshot, findings=(*snapshot.findings, "main-policy-changed"))
    return snapshot


def _latest_candidate(view: object, work: str, main: str, remote: str | None):
    for row in reversed(view.events):  # type: ignore[attr-defined]
        if row.kind != "integration-candidate":
            continue
        payload = row.as_dict()["payload"]
        if (
            payload.get("work_head") == work
            and payload.get("main_oid") == main
            and payload.get("remote_oid") == remote
        ):
            return payload
    return None


def preview_work_session_finish(
    project_ref: ProjectRef,
    work_session_id: str,
    *,
    state_root: Path,
) -> FinishPlan:
    """Quiesce and check a candidate, but do not advance local or remote main."""
    state_root = state_root.expanduser().absolute()
    binding = _binding(project_ref, work_session_id, state_root)
    journal = binding.journal
    # This reservation is the finish/launch race boundary.  It is journaled
    # under the same repository lock used by managed launch registration.
    with git_lifecycle_lock(binding.start_plan.repository):
        view = journal.read(work_session_id)
        if (
            view.state is WorkSessionState.ACTIVE
            and os.environ.get("COUNTERFOIL_WORK_SESSION_WRITES") != "disabled"
        ):
            _append(journal, work_session_id, "quiescing", {}, key="preview")
    view = journal.read(work_session_id)
    snapshot = _current_main(binding)
    work, findings = _work_findings(binding)
    findings.extend(snapshot.findings)
    findings.extend(_worker_findings(binding))
    if view.state is WorkSessionState.FINISHED:
        findings.append("already-finished")
    if view.state is WorkSessionState.ABANDONED:
        findings.append("abandoned")
    if view.recovery_required:
        findings.append("recovery-required")
    if os.environ.get("COUNTERFOIL_WORK_SESSION_WRITES") == "disabled":
        findings.append("managed-work-session-writes-disabled")
    remote = None
    if binding.start.publication == "remote-required":
        try:
            remote = _remote_oid(binding)
        except ValueError:
            findings.append("remote-unavailable")
    main = snapshot.integration_oid or ""
    if not main:
        findings.append("missing-integration-ref")
    if findings:
        return _finish_plan(
            binding,
            work=work,
            main=main,
            remote=remote,
            path=None,
            candidate=None,
            tree=None,
            assessment=None,
            checks=(),
            findings=findings,
            revision=view.revision,
        )
    if remote is not None:
        try:
            _fetch_remote(binding, remote)
        except ValueError:
            findings.append("remote-fetch-stale-or-unavailable")
    if findings:
        return _finish_plan(
            binding,
            work=work,
            main=main,
            remote=remote,
            path=None,
            candidate=None,
            tree=None,
            assessment=None,
            checks=(),
            findings=findings,
            revision=view.revision,
        )
    existing = _latest_candidate(view, work, main, remote)
    if existing is not None:
        path = Path(existing["candidate_path"])
        oid, tree = _verified_candidate(binding, path, main, remote, work)
        if (oid, tree) != (existing["candidate_oid"], existing["candidate_tree"]):
            raise ValueError("Journaled integration candidate changed")
        return _finish_plan(
            binding,
            work=work,
            main=main,
            remote=remote,
            path=path,
            candidate=oid,
            tree=tree,
            assessment=dict(existing["assessment"]),
            checks=tuple(dict(row) for row in existing["checks"]),
            findings=[],
            revision=view.revision,
        )
    with git_lifecycle_lock(binding.start_plan.repository):
        view = journal.read(work_session_id)
        if view.state is WorkSessionState.QUIESCING:
            _append(journal, work_session_id, "ready", {}, key="preview")
        view = journal.read(work_session_id)
        if view.state is WorkSessionState.READY:
            _append(journal, work_session_id, "integrating", {}, key="preview")
        if _current_main(binding).integration_oid != main or _work_findings(binding)[0] != work:
            raise ValueError("stale finish source or integration head")
        try:
            path, oid, tree = _build_candidate(binding, main, remote, work)
        except ValueError:
            view = journal.read(work_session_id)
            return _finish_plan(
                binding,
                work=work,
                main=main,
                remote=remote,
                path=None,
                candidate=None,
                tree=None,
                assessment=None,
                checks=(),
                findings=["blocked-conflict"],
                revision=view.revision,
            )
    _checkpoint("after-candidate")
    try:
        assessment, checks, check_findings = _assess_and_check(
            binding, path, main, remote, work
        )
    except (ValueError, OSError) as exc:
        view = journal.read(work_session_id)
        return _finish_plan(
            binding,
            work=work,
            main=main,
            remote=remote,
            path=path,
            candidate=oid,
            tree=tree,
            assessment=None,
            checks=(),
            findings=["blocked-checks:" + str(exc)],
            revision=view.revision,
        )
    if check_findings:
        view = journal.read(work_session_id)
        return _finish_plan(
            binding,
            work=work,
            main=main,
            remote=remote,
            path=path,
            candidate=oid,
            tree=tree,
            assessment=assessment,
            checks=checks,
            findings=check_findings,
            revision=view.revision,
        )
    # Remote observation happens without lifecycle locks.  A changed remote
    # requires a new checked candidate on the next preview.
    if binding.start.publication == "remote-required" and _remote_oid(binding) != remote:
        raise ValueError("stale remote integration ref during candidate checks")
    with git_lifecycle_lock(binding.start_plan.repository):
        if (
            _current_main(binding).integration_oid != main
            or _work_findings(binding) != (work, [])
            or _worker_findings(binding)
            or _verified_candidate(binding, path, main, remote, work) != (oid, tree)
        ):
            raise ValueError("stale source, worker, or candidate after checks")
        payload = {
            "candidate_path": str(path),
            "candidate_oid": oid,
            "candidate_tree": tree,
            "main_oid": main,
            "remote_oid": remote,
            "work_head": work,
            "assessment": assessment,
            "checks": list(checks),
        }
        _append(
            journal,
            work_session_id,
            "check-result",
            {
                "candidate_oid": oid,
                "assessment": assessment,
                "checks": list(checks),
            },
            key="preview",
        )
        _append(journal, work_session_id, "integration-candidate", payload, key="preview")
        view = journal.read(work_session_id)
        if view.state is WorkSessionState.INTEGRATING:
            _append(journal, work_session_id, "candidate-ready", {}, key="preview")
        view = journal.read(work_session_id)
    return _finish_plan(
        binding,
        work=work,
        main=main,
        remote=remote,
        path=path,
        candidate=oid,
        tree=tree,
        assessment=assessment,
        checks=checks,
        findings=[],
        revision=view.revision,
    )


def _assert_plan(binding: _Binding, plan: FinishPlan, *, initial: bool) -> None:
    if not plan.ready or FinishPlan.from_dict(plan.as_dict()) != plan:
        raise ValueError("Finish plan is not ready or its digest changed")
    view = binding.journal.read(plan.work_session_id)
    if initial and view.revision != plan.revision:
        raise ValueError("stale finish lifecycle revision")
    if (
        plan.project_id != binding.start.project_id
        or plan.project_kind != binding.start.project_kind
        or plan.replica_id != binding.start.replica_id
        or plan.saved_session_id != binding.start.saved_session_id
        or plan.worktree_path != binding.start.worktree_path
        or plan.state_root != binding.start_plan.state_root
        or plan.policy_digest != binding.start.policy_digest
        or plan.publication != binding.start.publication
        or plan.remote != binding.start.remote
        or plan.integration_ref != binding.start_plan.repository.integration_ref
    ):
        raise ValueError("Finish plan identity or committed policy changed")
    pinned = _latest_candidate(view, plan.work_head, plan.main_oid, plan.remote_oid)
    if pinned is None or any(
        pinned[key] != getattr(plan, key)
        for key in ("candidate_path", "candidate_oid", "candidate_tree", "assessment", "checks")
    ):
        # `checks` in a dataclass are immutable tuples but journal JSON arrays.
        if pinned is None or not (
            pinned["candidate_path"] == plan.candidate_path
            and pinned["candidate_oid"] == plan.candidate_oid
            and pinned["candidate_tree"] == plan.candidate_tree
            and pinned["assessment"] == plan.assessment
            and pinned["checks"] == list(plan.checks)
        ):
            raise ValueError("Finish candidate lacks exact journaled checks")
    assert plan.candidate_path is not None and plan.candidate_oid is not None
    assert plan.candidate_tree is not None
    if _verified_candidate(
        binding,
        Path(plan.candidate_path),
        plan.main_oid,
        plan.remote_oid,
        plan.work_head,
    ) != (plan.candidate_oid, plan.candidate_tree):
        raise ValueError("Finish candidate changed")
    work, findings = _work_findings(binding)
    if work != plan.work_head or findings or _worker_findings(binding):
        raise ValueError("stale work head, worker, or checkout")
    main = _current_main(binding)
    if main.integration_oid != plan.main_oid or main.findings:
        raise ValueError("stale integration head or owner checkout")
    if (
        binding.start.publication == "remote-required"
        and _remote_oid(binding) != plan.remote_oid
    ):
        raise ValueError("stale remote integration head")


def _finish_receipt(binding: _Binding, plan: FinishPlan) -> FinishReceipt:
    assert plan.candidate_oid is not None and plan.candidate_tree is not None
    remote_proven = binding.start.publication == "remote-required"
    body = {
        "work_session_id": binding.start.work_session_id,
        "project_id": binding.start.project_id,
        "candidate_oid": plan.candidate_oid,
        "candidate_tree": plan.candidate_tree,
        "local_oid": plan.candidate_oid,
        "remote_oid": plan.candidate_oid if remote_proven else None,
        "remote_proven": remote_proven,
        "publication": binding.start.publication,
        "integration_ref": binding.start_plan.repository.integration_ref,
        "work_head": plan.work_head,
        "plan_digest": plan.digest,
        "disclosure": (
            "remote-ref-verified"
            if remote_proven
            else "local-only-no-remote-publication-attempted-or-proven"
        ),
    }
    return FinishReceipt(**body, digest=_digest(body))


def _finished(binding: _Binding, plan: FinishPlan, *, key: str) -> FinishReceipt:
    receipt = _finish_receipt(binding, plan)
    if (
        binding.start.publication == "remote-required"
        and _remote_oid(binding) != plan.candidate_oid
    ):
        raise ValueError("Remote integration proof changed before finish")
    with git_lifecycle_lock(binding.start_plan.repository):
        view = binding.journal.read(plan.work_session_id)
        prior = _event(view, "finished")
        if prior is not None:
            actual = FinishReceipt.from_dict(prior.as_dict()["payload"]["receipt"])
            if actual.plan_digest != plan.digest:
                raise ValueError("Work session was finished by another plan")
            return actual
        main = _current_main(binding)
        if main.integration_oid != plan.candidate_oid or main.findings:
            raise ValueError("Local integration proof changed before finish")
        if _work_findings(binding) != (plan.work_head, []) or _worker_findings(binding):
            raise ValueError("Work or workers changed before finish")
        if _verified_candidate(
            binding,
            Path(plan.candidate_path or ""),
            plan.main_oid,
            plan.remote_oid,
            plan.work_head,
        ) != (plan.candidate_oid, plan.candidate_tree):
            raise ValueError("Candidate proof changed before finish")
        if view.state is not WorkSessionState.INTEGRATED_LOCAL:
            raise ValueError("Local integration is not journaled")
        _append(
            binding.journal,
            plan.work_session_id,
            "local-integration",
            {
                "candidate_oid": plan.candidate_oid,
                "tree": plan.candidate_tree,
            },
            key=key,
        )
        _append(
            binding.journal,
            plan.work_session_id,
            "finished",
            {"receipt": receipt.as_dict()},
            key=key,
        )
    return receipt


def _local_integrate(binding: _Binding, plan: FinishPlan, *, key: str) -> None:
    assert plan.candidate_oid is not None
    with git_lifecycle_lock(binding.start_plan.repository):
        current = _current_main(binding)
        if current.findings:
            raise ValueError("Dirty or active integration owner checkout")
        if current.integration_oid not in {plan.main_oid, plan.candidate_oid}:
            raise ValueError("stale local main; rebuild checked candidate")
        if _work_findings(binding) != (plan.work_head, []) or _worker_findings(binding):
            raise ValueError("Work or workers changed before local integration")
        _verified_candidate(
            binding,
            Path(plan.candidate_path or ""),
            plan.main_oid,
            plan.remote_oid,
            plan.work_head,
        )
        view = binding.journal.read(plan.work_session_id)
        if view.state not in {
            WorkSessionState.CANDIDATE_READY,
            WorkSessionState.PUBLISHING,
            WorkSessionState.INTEGRATED_LOCAL,
        }:
            raise ValueError("Finish lifecycle is not ready for local integration")
        if current.integration_oid == plan.main_oid:
            _append(
                binding.journal,
                plan.work_session_id,
                "local-integration-intent",
                {
                    "candidate_oid": plan.candidate_oid,
                    "old_main_oid": plan.main_oid,
                    "plan_digest": plan.digest,
                },
                key=key,
            )
            git_command(
                binding.project_ref.repository, "merge", "--ff-only", plan.candidate_oid
            )
            _checkpoint("after-local-integration")
        proven = _current_main(binding)
        if proven.integration_oid != plan.candidate_oid or proven.findings:
            raise ValueError("Local integration proof is incomplete")
        view = binding.journal.read(plan.work_session_id)
        if view.state is not WorkSessionState.INTEGRATED_LOCAL:
            _append(
                binding.journal,
                plan.work_session_id,
                "integrated-local",
                {
                    "candidate_oid": plan.candidate_oid,
                },
                key=key,
            )
        _append(
            binding.journal,
            plan.work_session_id,
            "local-integration",
            {
                "candidate_oid": plan.candidate_oid,
                "tree": plan.candidate_tree,
            },
            key=key,
        )


def _push_candidate(binding: _Binding, plan: FinishPlan, *, key: str) -> bool:
    assert plan.candidate_oid is not None and binding.start.remote is not None
    if _work_findings(binding) != (plan.work_head, []) or _worker_findings(binding):
        raise ValueError("stale work or worker before remote publication")
    main_snapshot = _current_main(binding)
    if main_snapshot.findings:
        raise ValueError("Dirty or active integration owner checkout")
    if main_snapshot.integration_oid not in {plan.main_oid, plan.candidate_oid}:
        return False
    if _verified_candidate(
        binding,
        Path(plan.candidate_path or ""),
        plan.main_oid,
        plan.remote_oid,
        plan.work_head,
    ) != (plan.candidate_oid, plan.candidate_tree):
        raise ValueError("Integration candidate changed before remote publication")
    with git_lifecycle_lock(binding.start_plan.repository):
        view = binding.journal.read(plan.work_session_id)
        if view.state is WorkSessionState.CANDIDATE_READY:
            _append(
                binding.journal,
                plan.work_session_id,
                "publishing",
                {
                    "candidate_oid": plan.candidate_oid,
                    "plan_digest": plan.digest,
                },
                key=key,
            )
        elif view.state is not WorkSessionState.PUBLISHING:
            raise ValueError("Finish lifecycle is not ready for remote publication")
    remote_before = _remote_oid(binding)
    if remote_before == plan.candidate_oid:
        pass  # Crash after a successful push: exact ref proof is enough.
    elif remote_before == plan.remote_oid:
        # Never force. A concurrent remote update causes a normal push rejection.
        try:
            git_command(
                binding.project_ref.repository,
                "push",
                "--porcelain",
                binding.start.remote,
                f"{plan.candidate_oid}:{binding.start_plan.repository.integration_ref}",
                timeout=60,
            )
        except ValueError:
            remote_after = _remote_oid(binding)
            if remote_after == plan.candidate_oid:
                pass  # The push succeeded; only its response was lost.
            elif remote_after != remote_before:
                return False
            else:
                raise ValueError(
                    "Remote publication failed without a proved ref advance"
                ) from None
        _checkpoint("after-remote-publication")
    else:
        return False
    if _remote_oid(binding) != plan.candidate_oid:
        return False
    with git_lifecycle_lock(binding.start_plan.repository):
        _append(
            binding.journal,
            plan.work_session_id,
            "remote-publication",
            {
                "candidate_oid": plan.candidate_oid,
                "remote": binding.start.remote,
                "integration_ref": binding.start_plan.repository.integration_ref,
            },
            key=key,
        )
    return True


def _continue_publication(binding: _Binding, plan: FinishPlan, *, key: str) -> FinishReceipt:
    latest = plan
    for attempt in range(5):
        view = binding.journal.read(plan.work_session_id)
        if view.state is WorkSessionState.FINISHED:
            receipt = FinishReceipt.from_dict(
                _event(view, "finished").as_dict()["payload"]["receipt"]
            )
            if _current_main(binding).integration_oid != receipt.candidate_oid or (
                binding.start.publication == "remote-required"
                and _remote_oid(binding) != receipt.candidate_oid
            ):
                raise ValueError("Finished receipt no longer has exact integration proof")
            return receipt
        if view.state is WorkSessionState.INTEGRATED_LOCAL:
            if (
                binding.start.publication == "remote-required"
                and _remote_oid(binding) != latest.candidate_oid
            ):
                raise ValueError(
                    "Remote proof changed after local integration; recovery required"
                )
            return _finished(binding, latest, key=key)
        if attempt:
            # A rejected push or changed local main must be rebuilt and checked
            # from both current heads; the original work branch stays untouched.
            latest = preview_work_session_finish(
                binding.project_ref,
                plan.work_session_id,
                state_root=Path(plan.state_root),
            )
            if not latest.ready:
                raise ValueError(
                    "Rebuilt finish candidate is blocked: " + ", ".join(latest.findings)
                )
            _assert_plan(binding, latest, initial=False)
        if binding.start.publication == "remote-required":
            try:
                if not _push_candidate(binding, latest, key=key):
                    continue
            except ValueError as exc:
                if "not ready for remote publication" in str(exc) and binding.journal.read(
                    plan.work_session_id
                ).state in {WorkSessionState.INTEGRATED_LOCAL, WorkSessionState.FINISHED}:
                    continue  # An identical retry already passed this phase.
                raise
            if _current_main(binding).integration_oid not in {
                latest.main_oid,
                latest.candidate_oid,
            }:
                continue
            if _remote_oid(binding) != latest.candidate_oid:
                continue
        try:
            _local_integrate(binding, latest, key=key)
        except ValueError as exc:
            if "stale local main" in str(exc) or (
                "not ready for local integration" in str(exc)
                and binding.journal.read(plan.work_session_id).state
                in {WorkSessionState.INTEGRATED_LOCAL, WorkSessionState.FINISHED}
            ):
                continue
            raise
        if (
            binding.start.publication == "remote-required"
            and _remote_oid(binding) != latest.candidate_oid
        ):
            raise ValueError("Remote proof changed after local integration; recovery required")
        return _finished(binding, latest, key=key)
    raise ValueError("Finish publication raced repeatedly; recovery required")


def apply_work_session_finish(
    project_ref: ProjectRef,
    work_session_id: str,
    *,
    state_root: Path,
    expected_digest: str,
    expected_revision: int,
    retry_key: str,
) -> FinishReceipt:
    """Publish one checked candidate, replaying only its exact durable intent."""
    _writes_enabled()
    binding = _binding(project_ref, work_session_id, state_root.expanduser().absolute())
    view = binding.journal.read(work_session_id)
    intent = next(
        (
            row
            for row in view.events
            if row.kind == "finish-intent" and row.payload.get("retry_key") == retry_key
        ),
        None,
    )
    if intent is not None:
        plan = FinishPlan.from_dict(intent.as_dict()["payload"]["plan"])
        if plan.digest != expected_digest or plan.revision != expected_revision:
            raise ValueError("Changed finish retry key or digest")
        return _continue_publication(binding, plan, key=retry_key)
    if _event(view, "finish-intent") is not None:
        raise ValueError("Finish already belongs to another retry key")
    if view.state is WorkSessionState.FINISHED:
        raise ValueError("Work session already finished")
    latest = preview_work_session_finish(project_ref, work_session_id, state_root=state_root)
    if latest.digest != expected_digest or latest.revision != expected_revision:
        raced = next(
            (
                row
                for row in binding.journal.read(work_session_id).events
                if row.kind == "finish-intent" and row.payload.get("retry_key") == retry_key
            ),
            None,
        )
        if raced is not None:
            pinned = FinishPlan.from_dict(raced.as_dict()["payload"]["plan"])
            if pinned.digest == expected_digest and pinned.revision == expected_revision:
                return _continue_publication(binding, pinned, key=retry_key)
        raise ValueError("stale finish plan digest or revision")
    try:
        _assert_plan(binding, latest, initial=True)
    except ValueError:
        raced = next(
            (
                row
                for row in binding.journal.read(work_session_id).events
                if row.kind == "finish-intent" and row.payload.get("retry_key") == retry_key
            ),
            None,
        )
        if raced is None:
            raise
        pinned = FinishPlan.from_dict(raced.as_dict()["payload"]["plan"])
        if pinned.digest != expected_digest or pinned.revision != expected_revision:
            raise
        return _continue_publication(binding, pinned, key=retry_key)
    published_intent = False
    with git_lifecycle_lock(binding.start_plan.repository):
        current = binding.journal.read(work_session_id)
        prior = _event(current, "finish-intent")
        if prior is not None:
            payload = prior.as_dict()["payload"]
            if payload != {"plan": latest.as_dict(), "retry_key": retry_key}:
                raise ValueError("Finish already belongs to another exact plan")
        elif current.revision != expected_revision:
            raise ValueError("stale finish lifecycle revision")
        else:
            _append(
                binding.journal,
                work_session_id,
                "finish-intent",
                {"plan": latest.as_dict(), "retry_key": retry_key},
                key=retry_key,
            )
            published_intent = True
    if published_intent:
        _checkpoint("after-finish-intent")
    return _continue_publication(binding, latest, key=retry_key)


def recover_work_session(
    project_ref: ProjectRef,
    work_session_id: str,
    *,
    state_root: Path,
    apply: bool = False,
    expected_digest: str | None = None,
    expected_revision: int | None = None,
    retry_key: str | None = None,
) -> dict[str, Any] | FinishReceipt:
    """Inspect an interrupted finish, or replay only its exact durable intent."""
    binding = _binding(project_ref, work_session_id, state_root.expanduser().absolute())
    view = binding.journal.read(work_session_id)
    intent = _event(view, "finish-intent")
    if not apply:
        return {
            "schema": "counterfoil-work-session-finish-recovery-v1",
            "work_session_id": work_session_id,
            "state": view.state.value,
            "revision": view.revision,
            "finish_intent": None if intent is None else intent.as_dict()["payload"],
            "requires_apply": intent is not None
            and view.state is not WorkSessionState.FINISHED,
        }
    _writes_enabled()
    if intent is None:
        raise ValueError("No durable finish intent to recover")
    pinned = intent.as_dict()["payload"]
    plan = FinishPlan.from_dict(pinned["plan"])
    if (
        expected_digest != plan.digest
        or expected_revision != plan.revision
        or retry_key != pinned["retry_key"]
    ):
        raise ValueError("Recovery requires exact finish digest, revision, and retry key")
    return apply_work_session_finish(
        project_ref,
        work_session_id,
        state_root=state_root,
        expected_digest=expected_digest,
        expected_revision=expected_revision,
        retry_key=retry_key,
    )


def preview_work_session_cleanup(
    project_ref: ProjectRef, work_session_id: str, *, state_root: Path
) -> dict[str, Any]:
    """Name only clean session-owned detached candidates; retain work checkout."""
    binding = _binding(project_ref, work_session_id, state_root.expanduser().absolute())
    view = binding.journal.read(work_session_id)
    if view.state is not WorkSessionState.FINISHED:
        raise ValueError("Cleanup requires finished work-session proof")
    candidate_root = _candidate_path(binding, "0" * 40, None, "0" * 40).parent
    paths: list[dict[str, Any]] = []
    if candidate_root.exists():
        if candidate_root.is_symlink() or not candidate_root.is_dir():
            raise ValueError("Candidate cleanup root is unsafe")
        known = {
            row.payload.get("candidate_path"): row.as_dict()["payload"]
            for row in view.events
            if row.kind == "integration-candidate"
        }
        for path in sorted(candidate_root.iterdir()):
            if str(path) not in known:
                raise ValueError("Unrecognized candidate bytes require manual review")
            if path.is_symlink() or not path.is_dir():
                raise ValueError("Unsafe integration candidate path")
            candidate = known[str(path)]
            if _verified_candidate(
                binding,
                path,
                candidate["main_oid"],
                candidate["remote_oid"],
                candidate["work_head"],
            ) != (candidate["candidate_oid"], candidate["candidate_tree"]):
                raise ValueError("Candidate proof changed before cleanup")
            if git_command(
                path,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--ignored=matching",
            ):
                raise ValueError("Candidate has untracked or ignored bytes")
            device, inode = directory_identity(path)
            paths.append({"path": str(path), "device": device, "inode": inode})
    body = {
        "schema": "counterfoil-work-session-cleanup-plan-v1",
        "work_session_id": work_session_id,
        "project_id": binding.start.project_id,
        "state_root": str(state_root.expanduser().absolute()),
        "revision": view.revision,
        "candidates": paths,
        "retention": "checkout-retained-private-state",
    }
    return {**body, "digest": _digest(body)}


def cleanup_work_session(
    project_ref: ProjectRef,
    work_session_id: str,
    *,
    state_root: Path,
    expected_digest: str,
    expected_revision: int,
    retry_key: str,
) -> dict[str, Any]:
    """Remove only proven clean temporary worktrees; never the work checkout."""
    _writes_enabled()
    binding = _binding(project_ref, work_session_id, state_root.expanduser().absolute())
    view = binding.journal.read(work_session_id)
    intent = next(
        (
            row
            for row in view.events
            if row.kind == "cleanup"
            and row.payload.get("phase") == "intent"
            and row.payload.get("retry_key") == retry_key
        ),
        None,
    )
    if intent is not None:
        plan = intent.as_dict()["payload"]["plan"]
        if plan["digest"] != expected_digest or plan["revision"] != expected_revision:
            raise ValueError("Cleanup retry changed")
    else:
        if any(
            row.kind == "cleanup" and row.payload.get("phase") == "intent"
            for row in view.events
        ):
            raise ValueError("Cleanup already belongs to another retry key")
        plan = preview_work_session_cleanup(project_ref, work_session_id, state_root=state_root)
        if plan["digest"] != expected_digest or plan["revision"] != expected_revision:
            raise ValueError("stale cleanup plan digest or revision")
        with git_lifecycle_lock(binding.start_plan.repository):
            if binding.journal.read(work_session_id).revision != expected_revision:
                raise ValueError("stale cleanup lifecycle revision")
            _append(
                binding.journal,
                work_session_id,
                "cleanup",
                {
                    "phase": "intent",
                    "plan": plan,
                    "retry_key": retry_key,
                },
                key=retry_key,
            )
    with git_lifecycle_lock(binding.start_plan.repository):
        for row in plan["candidates"]:
            path = Path(row["path"])
            if not path.exists():
                created = next(
                    (
                        event.as_dict()["payload"]
                        for event in binding.journal.read(work_session_id).events
                        if event.kind == "candidate-created"
                        and event.payload.get("path") == str(path)
                    ),
                    None,
                )
                if created is None or path.is_symlink():
                    raise ValueError("Candidate cleanup path is missing or replaced")
                git_dir = Path(created["git_dir"])
                if git_dir.exists() or git_dir.is_symlink():
                    raise ValueError("Candidate Git metadata remains after path removal")
                continue  # A prior cleanup removed both exact path and Git metadata.
            if directory_identity(path) != (row["device"], row["inode"]):
                raise ValueError("Candidate identity changed during cleanup")
            candidate = next(
                (
                    event.as_dict()["payload"]
                    for event in binding.journal.read(work_session_id).events
                    if event.kind == "integration-candidate"
                    and event.payload.get("candidate_path") == str(path)
                ),
                None,
            )
            if candidate is None or _verified_candidate(
                binding,
                path,
                candidate["main_oid"],
                candidate["remote_oid"],
                candidate["work_head"],
            ) != (candidate["candidate_oid"], candidate["candidate_tree"]):
                raise ValueError("Candidate proof changed during cleanup")
            if git_command(
                path,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--ignored=matching",
            ):
                raise ValueError("Candidate gained untracked or ignored bytes")
            git_command(binding.project_ref.repository, "worktree", "remove", str(path))
            _checkpoint("after-candidate-cleanup")
        _append(
            binding.journal,
            work_session_id,
            "cleanup",
            {
                "phase": "complete",
                "plan_digest": expected_digest,
                "retention": "checkout-retained-private-state",
            },
            key=retry_key,
        )
    return {
        "schema": "counterfoil-work-session-cleanup-receipt-v1",
        "work_session_id": work_session_id,
        "removed_candidate_count": len(plan["candidates"]),
        "retention": "checkout-retained-private-state",
    }
