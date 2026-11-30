"""Keyed repository identity that recognizes other checkouts of one repository.

The fingerprint is an HMAC under a per-user, per-machine key, so a published
fingerprint cannot be reversed by hashing a dictionary of public remote URLs.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .git_workspace import git_command

KEY_NAME = "fingerprint.key"
KEY_BYTES = 32
PREFIX = "rfp1:"
CASE_INSENSITIVE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
_SCP = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[^:/\s]{2,}):(?P<path>(?!//)\S+)$")


@dataclass(frozen=True)
class RepositoryFingerprint:
    fingerprint: str | None
    toplevel: str
    common_dir: str
    relative_cwd: str


def user_state_dir() -> Path:
    """Per-user Counterfoil state; deliberately not the per-project COUNTERFOIL_STATE_DIR."""
    base = os.environ.get("XDG_STATE_HOME")
    return (
        Path(base).expanduser() if base else Path.home() / ".local" / "state"
    ) / "counterfoil"


def normalize_remote(url: str) -> str | None:
    """One comparable `host/path` identity for every spelling of one remote."""
    if not isinstance(url, str):
        return None
    value = url.strip()
    if not value or any(character.isspace() for character in value):
        return None
    if "://" in value:
        try:
            parts = urlsplit(value)
            host = parts.hostname  # drops user info and port, lowercases
        except ValueError:
            return None
        if parts.scheme.lower() == "file" or not host:
            return None
        path = parts.path
    else:
        match = _SCP.match(value)
        if match is None:
            return None
        host, path = match["host"].lower(), match["path"]
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4].rstrip("/")
    if not path or ".." in path.split("/"):
        return None
    if host in CASE_INSENSITIVE_HOSTS:
        path = path.lower()
    return f"{host}/{path}"


def _read_key(path: Path) -> bytes:
    info = path.lstat()  # FileNotFoundError propagates to the creator
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Fingerprint key is not a regular file: {path}")
    if info.st_uid != os.getuid():
        raise ValueError(f"Fingerprint key is owned by another user: {path}")
    if info.st_mode & 0o077:
        raise ValueError(f"Fingerprint key is readable by other users; run chmod 600 {path}")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())  # the checks above must hold for what we read
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_uid != os.getuid()
            or opened.st_mode & 0o077
            or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise ValueError(f"Fingerprint key changed while it was being opened: {path}")
        key = handle.read(KEY_BYTES + 1)
    if len(key) != KEY_BYTES:
        raise ValueError(f"Fingerprint key has the wrong length: {path}")
    return key


def fingerprint_key(state_dir: Path) -> bytes:
    """Read or atomically create the private per-user fingerprint key."""
    state_dir = Path(state_dir).expanduser()
    if state_dir.is_symlink():
        raise ValueError(f"Fingerprint key directory is a symlink: {state_dir}")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state_dir / KEY_NAME
    try:
        return _read_key(path)
    except FileNotFoundError:
        pass
    descriptor, temporary = tempfile.mkstemp(prefix=".fingerprint-", dir=state_dir)
    try:
        os.fchmod(descriptor, 0o600)
        os.write(descriptor, secrets.token_bytes(KEY_BYTES))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    try:
        os.link(temporary, path)  # no-replace publish: the first creator's key wins
    except FileExistsError:
        pass
    finally:
        os.unlink(temporary)
    return _read_key(path)


def repository_fingerprint(checkout: Path, key: bytes | None) -> RepositoryFingerprint | None:
    """Git identity of a checkout; `fingerprint` is None without a usable remote or key."""
    checkout = Path(checkout).expanduser()
    if not checkout.is_dir():
        return None
    try:
        toplevel = git_command(checkout, "rev-parse", "--show-toplevel", timeout=5)
        common = git_command(
            checkout, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=5
        )
        remote = git_command(
            checkout, "config", "--get", "remote.origin.url", timeout=5, allow_failure=True
        )
    except ValueError:
        return None
    if not toplevel or not common:
        return None
    top = Path(toplevel).resolve()
    try:
        relative = checkout.resolve().relative_to(top).as_posix()
    except ValueError:
        return None
    normalized = normalize_remote(remote) if remote else None
    fingerprint = (
        None
        if normalized is None or key is None
        else PREFIX + hmac.new(key, normalized.encode(), hashlib.sha256).hexdigest()[:32]
    )
    return RepositoryFingerprint(fingerprint, str(top), str(Path(common).resolve()), relative)
