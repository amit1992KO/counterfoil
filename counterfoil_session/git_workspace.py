"""Bounded, argument-vector Git inspection for managed work sessions."""

from __future__ import annotations

import fcntl
import hashlib
import os
import selectors
import shutil
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .project import WorkSessionPolicy, directory_identity, safe_path

_GIT = shutil.which("git")
_LOCAL_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[str, threading.RLock] = {}
_MAX_OUTPUT = 1_000_000


def committed_file_pin(project: Path, relative: str, *, limit: int) -> dict[str, str | int]:
    """Pin exact regular-file bytes, path identity, and the same bytes at HEAD."""
    path = safe_path(project, relative)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("Committed source is not a bounded regular file")
        data = os.read(descriptor, limit + 1)
        after = os.fstat(descriptor)
        if len(data) > limit or (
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
            raise ValueError("Committed source changed while reading")
    finally:
        os.close(descriptor)
    committed = git_bytes(
        project, "show", f"HEAD:{relative}", allow_failure=True, max_output=limit + 1
    )
    if committed != data:
        raise ValueError("project-not-integrated: selected source differs from committed HEAD")
    return {
        "path": relative,
        "sha256": hashlib.sha256(data).hexdigest(),
        "device": before.st_dev,
        "inode": before.st_ino,
    }


@dataclass(frozen=True)
class GitWorktree:
    path: str
    head: str | None
    branch: str | None

    def as_dict(self) -> dict:
        return {"path": self.path, "head": self.head, "branch": self.branch}

    @classmethod
    def from_dict(cls, value: dict) -> GitWorktree:
        return cls(value["path"], value["head"], value["branch"])


@dataclass(frozen=True)
class GitRepositoryIdentity:
    """Exact checkout and common-directory pin, independent of session policy."""

    path: Path
    device: int
    inode: int
    common_dir: Path
    common_device: int
    common_inode: int


def inspect_git_identity(repository: Path) -> GitRepositoryIdentity:
    """Read a selected Git top level without fetching or creating files."""
    supplied = repository.expanduser().absolute()
    before = directory_identity(supplied)
    selected = supplied.resolve(strict=True)
    if selected != supplied or (selected / ".git").is_symlink():
        raise ValueError("Symlink Git checkout refused")
    if git_command(selected, "rev-parse", "--is-inside-work-tree") != "true":
        raise ValueError("Git worktree is required")
    if git_command(selected, "rev-parse", "--is-bare-repository") != "false":
        raise ValueError("Bare Git repository refused")
    if git_command(selected, "rev-parse", "--show-toplevel") != str(selected):
        raise ValueError("Select the exact Git top level")
    if git_command(selected, "rev-parse", "--show-superproject-working-tree"):
        raise ValueError("Submodule Git checkout refused")
    common_text = git_command(selected, "rev-parse", "--git-common-dir")
    common = Path(common_text)
    if not common.is_absolute():
        common = selected / common
    common = common.resolve(strict=True)
    common_pin = directory_identity(common)
    if directory_identity(supplied) != before or directory_identity(common) != common_pin:
        raise ValueError("Git repository identity changed during inspection")
    return GitRepositoryIdentity(
        selected, before[0], before[1], common, common_pin[0], common_pin[1]
    )


@dataclass(frozen=True)
class RepositorySnapshot:
    project_path: str
    project_device: int
    project_inode: int
    common_dir: str
    common_device: int
    common_inode: int
    repository_format: str
    head_ref: str | None
    head_oid: str
    integration_ref: str
    integration_oid: str | None
    upstream_ref: str | None
    upstream_oid: str | None
    remote_oid: str | None
    status_porcelain: str
    worktrees: tuple[GitWorktree, ...]
    findings: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "project_path": self.project_path,
            "project_device": self.project_device,
            "project_inode": self.project_inode,
            "common_dir": self.common_dir,
            "common_device": self.common_device,
            "common_inode": self.common_inode,
            "repository_format": self.repository_format,
            "head_ref": self.head_ref,
            "head_oid": self.head_oid,
            "integration_ref": self.integration_ref,
            "integration_oid": self.integration_oid,
            "upstream_ref": self.upstream_ref,
            "upstream_oid": self.upstream_oid,
            "remote_oid": self.remote_oid,
            "status_porcelain": self.status_porcelain,
            "worktrees": [item.as_dict() for item in self.worktrees],
            "findings": list(self.findings),
        }

    @classmethod
    def from_dict(cls, value: dict) -> RepositorySnapshot:
        return cls(
            value["project_path"],
            value["project_device"],
            value["project_inode"],
            value["common_dir"],
            value["common_device"],
            value["common_inode"],
            value["repository_format"],
            value["head_ref"],
            value["head_oid"],
            value["integration_ref"],
            value["integration_oid"],
            value["upstream_ref"],
            value["upstream_oid"],
            value["remote_oid"],
            value["status_porcelain"],
            tuple(GitWorktree.from_dict(item) for item in value["worktrees"]),
            tuple(value["findings"]),
        )


def git_bytes(
    project: Path,
    *args: str,
    timeout: int = 15,
    allow_failure: bool = False,
    max_output: int = _MAX_OUTPUT,
) -> bytes:
    """Capture Git bytes with a live output cap and reap on overflow or timeout."""
    if _GIT is None:
        raise ValueError("Git executable is unavailable")
    if type(max_output) is not int or not 1 <= max_output <= 8_000_001:
        raise ValueError("Invalid Git output bound")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "/usr/bin/false",
            "GCM_INTERACTIVE": "never",
            "LC_ALL": "C",
        }
    )
    process: subprocess.Popen[bytes] | None = None
    complete = False
    try:
        process = subprocess.Popen(
            [_GIT, "--no-optional-locks", "-C", str(project), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        assert process.stdout is not None and process.stderr is not None
        deadline = time.monotonic() + timeout
        captured = {"stdout": bytearray(), "stderr": bytearray()}
        total = 0
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                ready = selector.select(remaining)
                if not ready:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                for key, _ in ready:
                    chunk = os.read(key.fileobj.fileno(), min(65_536, max_output - total + 1))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    total += len(chunk)
                    if total > max_output:
                        raise ValueError("Git output exceeds bound")
                    captured[key.data].extend(chunk)
        process.wait(timeout=max(0.001, deadline - time.monotonic()))
        complete = True
        if process.returncode:
            if allow_failure:
                return b""
            # Git stderr can contain credentials or remote URLs; never surface it.
            raise ValueError(f"Git operation failed: {args[0] if args else 'unknown'}")
        return bytes(captured["stdout"])
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Git operation unavailable or timed out") from exc
    finally:
        if process is not None:
            if not complete:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)


def git_command(
    project: Path, *args: str, timeout: int = 15, allow_failure: bool = False
) -> str:
    """Run a bounded Git argument vector without prompts or inherited overrides."""
    raw = git_bytes(project, *args, timeout=timeout, allow_failure=allow_failure)
    try:
        return raw.decode("utf-8", "strict").strip()
    except UnicodeError as exc:
        raise ValueError("Git output is not UTF-8") from exc


def _worktrees(porcelain: str) -> tuple[GitWorktree, ...]:
    entries = []
    for block in porcelain.split("\n\n"):
        if not block:
            continue
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if "worktree" not in fields:
            raise ValueError("Malformed Git worktree listing")
        entries.append(
            GitWorktree(fields["worktree"], fields.get("HEAD"), fields.get("branch"))
        )
    return tuple(entries)


def _oid(value: str | None) -> bool:
    return (
        value is not None
        and len(value) in {40, 64}
        and all(character in "0123456789abcdef" for character in value)
    )


def inspect_repository(
    project: Path, policy: WorkSessionPolicy, *, observe_remote: bool = True
) -> RepositorySnapshot:
    """Read exact checkout, ref, upstream, remote, status and worktree identities."""
    supplied = project.expanduser().absolute()
    project_device, project_inode = directory_identity(supplied)
    project = supplied.resolve(strict=True)
    if project != supplied or (project / ".git").is_symlink():
        raise ValueError("Symlinked Git checkout refused")
    if not (project / ".git").is_dir():
        raise ValueError(
            "Git source must be the main checkout, not a linked or nested checkout"
        )
    if git_command(project, "rev-parse", "--is-inside-work-tree") != "true":
        raise ValueError("Git worktree is required")
    if git_command(project, "rev-parse", "--is-bare-repository") != "false":
        raise ValueError("Bare Git repository refused")
    if git_command(project, "rev-parse", "--show-toplevel") != str(project):
        raise ValueError("Nested Git repository refused")
    if git_command(project.parent, "rev-parse", "--show-toplevel", allow_failure=True):
        raise ValueError("Nested Git repository refused")
    if git_command(project, "rev-parse", "--show-superproject-working-tree"):
        raise ValueError("Submodule Git checkout refused")
    common_text = git_command(project, "rev-parse", "--git-common-dir")
    common = Path(common_text)
    if not common.is_absolute():
        common = project / common
    common = common.resolve(strict=True)
    if common != (project / ".git").resolve(strict=True):
        raise ValueError("Alternate Git common directory refused")
    common_device, common_inode = directory_identity(common)
    if (common / "objects/info/alternates").exists():
        raise ValueError("Alternate Git object store refused")
    repository_format = git_command(project, "rev-parse", "--show-object-format=storage")
    head_ref = git_command(project, "symbolic-ref", "-q", "HEAD", allow_failure=True) or None
    head_oid = git_command(project, "rev-parse", "--verify", "HEAD^{commit}")
    integration_oid = (
        git_command(
            project,
            "rev-parse",
            "--verify",
            f"{policy.integration_ref}^{{commit}}",
            allow_failure=True,
        )
        or None
    )
    upstream_ref = (
        git_command(
            project,
            "for-each-ref",
            "--format=%(upstream)",
            policy.integration_ref,
        )
        or None
    )
    upstream_oid = (
        git_command(
            project, "rev-parse", "--verify", f"{upstream_ref}^{{commit}}", allow_failure=True
        )
        or None
        if upstream_ref
        else None
    )
    status = git_command(project, "status", "--porcelain=v1", "--untracked-files=all")
    worktrees = _worktrees(git_command(project, "worktree", "list", "--porcelain"))
    findings = []
    if head_ref is None:
        findings.append("detached-head")
    elif head_ref != policy.integration_ref:
        findings.append("source-not-integration-checkout")
    if integration_oid is None:
        findings.append("missing-integration-ref")
    elif head_oid != integration_oid:
        findings.append("integration-head-mismatch")
    if status:
        findings.append("dirty-integration-checkout")
    if len([item for item in worktrees if item.branch == policy.integration_ref]) != 1:
        findings.append("integration-checkout-not-unique")
    remote_oid = None
    if policy.publication == "remote-required" and observe_remote:
        if upstream_ref is None or not upstream_ref.startswith(
            f"refs/remotes/{policy.remote}/"
        ):
            findings.append("missing-integration-upstream")
        else:
            remote_branch = upstream_ref.removeprefix(f"refs/remotes/{policy.remote}/")
            try:
                lines = git_command(
                    project,
                    "ls-remote",
                    "--exit-code",
                    policy.remote or "",
                    f"refs/heads/{remote_branch}",
                    timeout=30,
                ).splitlines()
                exact = [
                    line.split("\t", 1)[0]
                    for line in lines
                    if line.endswith(f"\trefs/heads/{remote_branch}")
                ]
                if len(exact) != 1 or not _oid(exact[0]):
                    findings.append("remote-ref-unavailable")
                else:
                    remote_oid = exact[0]
            except ValueError:
                findings.append("remote-unavailable")
            if upstream_oid is None:
                findings.append("missing-local-upstream-ref")
            elif remote_oid and upstream_oid != remote_oid:
                findings.append("local-remote-ref-divergence")
            if remote_oid and integration_oid and remote_oid != integration_oid:
                result = git_command(
                    project, "merge-base", integration_oid, remote_oid, allow_failure=True
                )
                if result not in {integration_oid, remote_oid}:
                    findings.append("local-remote-divergence")
                elif result == integration_oid:
                    findings.append("remote-ahead-of-integration")
    if directory_identity(supplied) != (project_device, project_inode):
        raise ValueError("Git checkout identity changed during inspection")
    if directory_identity(common) != (common_device, common_inode):
        raise ValueError("Git common directory changed during inspection")
    return RepositorySnapshot(
        str(project),
        project_device,
        project_inode,
        str(common),
        common_device,
        common_inode,
        repository_format,
        head_ref,
        head_oid,
        policy.integration_ref,
        integration_oid,
        upstream_ref,
        upstream_oid,
        remote_oid,
        status,
        worktrees,
        tuple(findings),
    )


@contextmanager
def git_lifecycle_lock(snapshot: RepositorySnapshot) -> Iterator[None]:
    """Serialize managed Git mutations under the exact common directory."""
    common = Path(snapshot.common_dir)
    if directory_identity(common) != (snapshot.common_device, snapshot.common_inode):
        raise ValueError("Git common directory identity changed")
    key = str(common)
    with _LOCAL_GUARD:
        local = _LOCAL_LOCKS.setdefault(key, threading.RLock())
    with local:
        fd = os.open(
            common / "counterfoil-lifecycle.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("Unsafe Git lifecycle lock")
            fcntl.flock(fd, fcntl.LOCK_EX)
            if directory_identity(common) != (snapshot.common_device, snapshot.common_inode):
                raise ValueError("Git common directory identity changed")
            yield
        finally:
            os.close(fd)
