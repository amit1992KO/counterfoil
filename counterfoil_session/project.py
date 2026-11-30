"""Idempotent project adoption, existing-owner bindings and local method revisions."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import unicodedata
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .owner_config import (
    DATABASE,
    load_owner_config_for,
    read_config,
    read_context,
    validate_config,
)
from .primitives import FIELDS, PrimitiveStore
from .store import DEFAULT_METHOD, RevisionConflict, atomic_json, now

if TYPE_CHECKING:
    from .project_scope import ProjectRef
    from .runtime_registry import RuntimeRegistry

MANIFEST = ".counterfoil/project.json"
MAX_MANIFEST_BYTES = 8_000_000
METHOD_VERSION = "2.1.0"
START = "<!-- COUNTERFOIL PROJECT START -->"
END = "<!-- COUNTERFOIL PROJECT END -->"
PENDING = ".counterfoil/.adoption.json"
ENTRY_FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md")
LEGACY_BRIDGE = (
    "\n" + START + "\n"
    "Apply this project’s Counterfoil method in `.counterfoil/METHOD.md` and its owner "
    "mappings in `.counterfoil/project.json`. Read `.counterfoil/method.json` for the "
    "current WS00–WS05 revision. "
    "Existing project instructions, permissions and domain owners remain authoritative. "
    "Do not substitute another project’s context. Record actual capability loads, evidence "
    "limits, corrections and the owner of the next action.\n" + END + "\n"
)
BRIDGE = (
    "\n" + START + "\n"
    "Use the Counterfoil project identity named by the launch snapshot. Main uses "
    "`.counterfoil/METHOD.md`, `.counterfoil/method.json`, and "
    "`.counterfoil/project.json`; an internal "
    "project uses its declared `.counterfoil/projects/<slug>/` method and declaration files. "
    "Read only the selected project's method and owner mappings. Existing project "
    "instructions, permissions, and domain owners remain authoritative. Record actual "
    "capability loads, evidence limits, corrections, and the owner of the next action.\n"
    + END
    + "\n"
)
BASE_GUIDE_2_0 = """# Counterfoil in this project

This is a project-owned operating method. Its version is pinned in `.counterfoil/project.json`;
its current instructions and revision history live in `.counterfoil/method.json`. Apply the six
WS responsibilities concurrently where relevant, never as six mandatory stages or agents.

## Entry and capabilities

Read the manifest owner bindings and the existing root and applicable nested project
instructions first. Native tool grants, credentials, hooks and human approvals stay with
their existing owners. A provider swap does not transfer these capabilities. State the
project, method revision, role and work scope. Separate configured, available, actually
loaded and actually called capabilities. A skill named in a brief is not proof of loading.
A Counterfoil launch receipt proves supplied instructions, not your acknowledgment or compliance.

## Work, evidence and review

Frame the outcome, beneficiary, acceptance and explicit write paths before consequential
work. Validate a brief's premises against its cited source, rather than a session summary.
For inquiry, name competing explanations, an observation that distinguishes them and a stop
condition. A comparison baseline must precede the event; a control must differ meaningfully
from the treatment. An available connector may still lack the deciding measurement.

Bind claims to dated evidence, its versions, warrant and limits. Keep reported observations,
computed results and inference distinct. Test important negative conclusions with a negative
control when feasible. A successful HTTP response is not proof of the expected page content.
Classify world, visibility, measurement and interpretation changes separately. Preserve the
old claim and its justification; a corrected interpretation does not erase valid observations.

Review consequential results using the deciding evidence or a permitted repeat read. Record
inconclusive results honestly and name the next instrument, owner and gate; do not repeat a
metered call that cannot resolve the question. Account for shared connector use across lanes.
No database row, review assertion or model proposal grants permission for an external action.

## Continuity and learning

Resolve the current authoritative owner before writing. Existing registries, contracts,
deliverable homes and graphs are retained through the manifest; do not duplicate their status
in Counterfoil's fallback database. Keep stable work IDs and versioned handoffs across providers.
Measure the available context budget after required boot material; include only relevant
evidence and name every material omission. Hash after the final edit. Recheck changed sources
before relying on the next launch's context and reopen affected conclusions.

Route a correction to the document or registry that owns it. A wiki entry alone is not a
completed learning loop: identify the owning update, its review and a subsequent use that
tests structural fit. Candidate, promoted, reused and validated are separate states. Project
learning stays in this project unless the operator explicitly chooses to generalize it.

## Local primitives

Run `counterfoil records schema` for the exact fallback record contract and primitive body fields.
Use `counterfoil records put --file record.json` for a revision-checked write with a stable retry
key. Use `counterfoil records list` and `counterfoil graph` for inspection. If a primitive maps to an
existing file owner, work through that owner instead; these commands will not create a
second authority. The embedded SQLite database supplies missing work, evidence, claim,
inquiry, change, handoff, review, learning, reuse, resource-accounting and graph primitives.
Its validation is structural; good evidence and semantic acceptance still require review.

The runtime database is private and ignored by Git. It is local to this checkout; Git does
not synchronize its contents. Use an explicitly selected handoff when moving private work.
"""


GUIDE_ADDITION = """
## Explicit evidence loop (2.1.0)

Select work with `counterfoil work select REF --lane LANE --worker WORKER`. Run `counterfoil check`
for structural findings, named owners and correction actions. For strict domain schemas,
use `counterfoil check --input-template` and an explicitly saved `.counterfoil/review-inputs/NAME.json`
descriptor; do not add unsupported fields to owner records. Review explicitly with
`counterfoil review --assessment ID --verdict accepted-with-gaps --reviewer NAME --rationale TEXT
--expected-digest DIGEST`. An unqualified acceptance requires no errors or material questions.

Use `counterfoil handoff preview`, then explicit `pack --output NEW.json` and
`verify --file NEW.json`.
The whole UTF-8 envelope must fit its transport budget, including metadata and omissions.
Required deciding evidence cannot be silently removed: use lossless evidence, explicitly
revise the work contract or budget, or stop. Qualified reviews preserve unresolved findings
and limits; they do not restore redacted bytes or authorize an external action.

Citing or discussing an unpromoted candidate is not application, proven reuse or a promotion
violation. Applying a candidate invokes its owner's promotion and structural-fit requirements.
Checks happen on explicit requests, not automatically on every native tool use. Use
`counterfoil method upgrade` to preview changed defaults; adoption never upgrades existing policy.
"""
GUIDE = BASE_GUIDE_2_0 + GUIDE_ADDITION
UPGRADE_PENDING = ".counterfoil/.method-upgrade.json"
SETUP_PENDING = ".counterfoil/state/.setup-apply.json"
RUNTIME_MIGRATION_PENDING = ".counterfoil/state/.runtime-migration.json"
_LOCK_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}
_LOCK_DEPTH = threading.local()
_STATE_LOCKS: dict[str, threading.RLock] = {}
_STATE_LOCK_DEPTH = threading.local()


@dataclass(frozen=True)
class CheckCommand:
    id: str
    argv: tuple[str, ...]
    timeout_seconds: int


@dataclass(frozen=True)
class WorkSessionPolicy:
    integration_ref: str
    publication: Literal["local-only", "remote-required"]
    remote: str | None
    required_checks: tuple[CheckCommand, ...]


_POLICY_KEYS = {"integration_ref", "publication", "remote", "required_checks"}
_CHECK_KEYS = {"id", "argv", "timeout_seconds"}
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_SAFE_REF = re.compile(r"[A-Za-z0-9._/+\-]+\Z")


def _valid_integration_ref(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("refs/heads/") or len(value) > 255:
        return False
    branch = value.removeprefix("refs/heads/")
    if not branch or not _SAFE_REF.fullmatch(branch) or ".." in branch or "//" in branch:
        return False
    if branch.endswith(".") or any(
        not part or part.startswith((".", "-")) or part.endswith((".", ".lock"))
        for part in branch.split("/")
    ):
        return False
    return True


def _valid_remote_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(_SAFE_NAME.fullmatch(value))
        and ".." not in value
        and not value.endswith((".", ".lock"))
    )


def work_session_policy(manifest: dict) -> WorkSessionPolicy | None:
    """Normalize an explicit managed-session policy without changing legacy manifests."""
    if "work_session" not in manifest:
        return None
    raw = manifest["work_session"]
    if not isinstance(raw, dict) or set(raw) != _POLICY_KEYS:
        raise ValueError("Invalid work_session policy fields")
    integration_ref = raw["integration_ref"]
    if not _valid_integration_ref(integration_ref):
        raise ValueError("Invalid work_session integration_ref")
    publication = raw["publication"]
    if publication not in ("local-only", "remote-required"):
        raise ValueError("Invalid work_session publication")
    remote = raw["remote"]
    if publication == "local-only":
        if remote is not None:
            raise ValueError("Local-only work_session policy cannot name a remote")
    elif not _valid_remote_name(remote):
        raise ValueError("Remote-required work_session policy needs a safe remote name")
    checks = raw["required_checks"]
    if not isinstance(checks, list) or not 1 <= len(checks) <= 16:
        raise ValueError("work_session requires 1–16 check commands")
    normalized_checks = []
    seen_ids: set[str] = set()
    for check in checks:
        if not isinstance(check, dict) or set(check) != _CHECK_KEYS:
            raise ValueError("Invalid work_session check fields")
        check_id = check["id"]
        if not isinstance(check_id, str) or not _SAFE_NAME.fullmatch(check_id):
            raise ValueError("Invalid work_session check ID")
        if check_id in seen_ids:
            raise ValueError("Duplicate work_session check ID")
        seen_ids.add(check_id)
        argv = check["argv"]
        if (
            not isinstance(argv, list)
            or not 1 <= len(argv) <= 32
            or not isinstance(argv[0], str)
            or not argv[0].strip()
            or any(
                not isinstance(argument, str)
                or len(argument) > 1000
                or any(
                    unicodedata.category(character) == "Cc"
                    or 0xD800 <= ord(character) <= 0xDFFF
                    for character in argument
                )
                for argument in argv
            )
        ):
            raise ValueError("Invalid work_session check argv")
        timeout = check["timeout_seconds"]
        if type(timeout) is not int or not 1 <= timeout <= 3600:
            raise ValueError("Invalid work_session check timeout")
        normalized_checks.append(CheckCommand(check_id, tuple(argv), timeout))
    return WorkSessionPolicy(integration_ref, publication, remote, tuple(normalized_checks))


def require_work_session_policy(manifest: dict) -> WorkSessionPolicy:
    """Refuse a managed start when an otherwise valid legacy manifest has no policy."""
    policy = work_session_policy(manifest)
    if policy is None:
        raise ValueError("policy-required: add a reviewed work_session manifest policy")
    return policy


def safe_path(project: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("Expected a project-relative path")
    rel = Path(relative)
    if rel.is_absolute() or any(part in {".", ".."} for part in relative.split("/")):
        raise ValueError("Path must stay inside this project")
    path = project
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Symlink project path refused: {relative}")
    if not path.resolve().is_relative_to(project):
        raise ValueError("Project path escape refused")
    return path


def directory_identity(path: Path) -> tuple[int, int]:
    """Return a non-symlink directory identity for an exact-path operation."""
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("Expected an exact directory, not a symlink or non-directory")
    return metadata.st_dev, metadata.st_ino


def discover_project(start: Path) -> Path | None:
    current = start.expanduser().resolve(strict=True)
    if not current.is_dir():
        current = current.parent
    fallback = None
    for folder in (current, *current.parents):
        if folder == Path.home().resolve() or folder == Path(folder.anchor):
            break
        if (
            (folder / MANIFEST).exists()
            or (folder / ".git").exists()
            or any(
                (folder / name).is_file()
                for name in ("pyproject.toml", "package.json", "Cargo.toml", "go.mod")
            )
        ):
            return folder
        if fallback is None and any((folder / name).is_file() for name in ENTRY_FILES):
            fallback = folder
    if current in {Path.home().resolve(), Path(current.anchor)}:
        return None
    return fallback or current


@contextmanager
def project_lock(project: Path, *, write: bool = True) -> Iterator[None]:
    """Reentrant per-thread lock plus interprocess flock, shared by all policy readers."""
    project = project.resolve()
    key = str(project)
    with _LOCK_GUARD:
        local = _LOCKS.setdefault(key, threading.RLock())
    with local:
        active = getattr(_LOCK_DEPTH, "active", set())
        if key in active:
            yield
            return
        directory = safe_path(project, ".counterfoil")
        if write:
            directory.mkdir(mode=0o700, exist_ok=True)
        # The directory exists in adopted checkouts even when ignored lock files
        # are absent. Locking it permits read-only clones without creating files.
        directory_fd = os.open(directory, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            lock_fd = None
            if write:
                lockpath = safe_path(project, ".counterfoil/.project.lock")
                lock_fd = os.open(lockpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            _LOCK_DEPTH.active = active | {key}
            try:
                yield
            finally:
                _LOCK_DEPTH.active = active
                if lock_fd is not None:
                    os.close(lock_fd)
        finally:
            os.close(directory_fd)


@contextmanager
def state_directory_lock(state: Path, *, write: bool = True) -> Iterator[None]:
    """Lock an exact state directory for cooperating checkout-local operations.

    Callers that also need ``project_lock`` acquire that lock first. This fixed order
    prevents replica publication and runtime-database publication from crossing.
    """
    state = state.expanduser().absolute()
    key = str(state)
    with _LOCK_GUARD:
        local = _STATE_LOCKS.setdefault(key, threading.RLock())
    with local:
        active = getattr(_STATE_LOCK_DEPTH, "active", set())
        if key in active:
            yield
            return
        try:
            directory_fd = os.open(state, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise ValueError("Counterfoil state path must be an exact directory") from exc
        try:
            metadata = os.fstat(directory_fd)
            if not stat.S_ISDIR(metadata.st_mode):
                raise ValueError("Counterfoil state path must be an exact directory")
            fcntl.flock(directory_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            _STATE_LOCK_DEPTH.active = active | {key}
            try:
                yield
            finally:
                _STATE_LOCK_DEPTH.active = active
        finally:
            os.close(directory_fd)


def read_json(path: Path, limit: int = 100_000) -> dict:
    if path.stat().st_size > limit:
        raise ValueError(f"Configuration too large: {path.name}")

    def unique_fields(pairs: list[tuple[str, object]]) -> dict:
        fields = {}
        for key, item in pairs:
            if key in fields:
                raise ValueError(f"Duplicate configuration field: {key}")
            fields[key] = item
        return fields

    value = json.loads(path.read_text(), object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError(f"Expected object: {path.name}")
    return value


def load_project(project: Path) -> dict:
    project = project.expanduser().resolve(strict=True)
    with project_lock(project, write=False):
        if safe_path(project, SETUP_PENDING).exists():
            raise ValueError(
                "Interrupted setup apply; run counterfoil setup apply with its original "
                "plan and expected plan digest to recover"
            )
        if safe_path(project, RUNTIME_MIGRATION_PENDING).exists():
            raise ValueError(
                "Interrupted runtime migration; run counterfoil runtime migrate --apply "
                "with its original expected digest to recover"
            )
        if safe_path(project, UPGRADE_PENDING).exists():
            raise ValueError(
                "Interrupted method upgrade; run counterfoil method upgrade --apply with"
                " its original expected revision/digest to recover"
            )
        manifest = read_json(safe_path(project, MANIFEST), MAX_MANIFEST_BYTES)
        validate_manifest(project, manifest)
        return manifest


def project_identity(project: Path) -> str:
    """Return the authoritative identity from an adopted project's manifest."""
    project_id = load_project(project)["project_id"]
    if not isinstance(project_id, str):  # Kept explicit at this public boundary.
        raise ValueError("Invalid project identity")
    return project_id


def main_project_ref(project: Path) -> ProjectRef:
    """Resolve the main Counterfoil project from an exact repository root."""
    from .project_scope import main_project_ref as resolve_main

    return resolve_main(project)


def load_project_ref(ref: ProjectRef) -> dict:
    """Load the declaration selected by a scoped project reference."""
    from .project_scope import load_project_ref as load_selected

    return load_selected(ref)


def validate_manifest(project: Path, manifest: dict) -> None:
    if manifest.get("schema") != "counterfoil-project-v1":
        raise ValueError("Unsupported Counterfoil project manifest")
    try:
        uuid.UUID(manifest["project_id"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid project identity") from exc
    version = manifest.get("method_version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid pinned method version")
    if not isinstance(manifest.get("profile"), str) or not manifest["profile"].strip():
        raise ValueError("Project profile must be nonempty compatibility metadata")
    if not isinstance(manifest.get("created_at"), str) or not manifest["created_at"]:
        raise ValueError("Missing project creation timestamp")
    paths = [manifest.get(key) for key in ("database", "method_file", "guide_file")]
    for path in paths:
        safe_path(project, path)
    if len(set(paths + [MANIFEST])) != 4:
        raise ValueError("Project artifacts must have distinct paths")
    bindings = manifest.get("bindings")
    if not isinstance(bindings, dict) or set(bindings) != set(FIELDS) | {"graph"}:
        raise ValueError("Manifest must map every primitive owner")
    for binding in bindings.values():
        if (
            not isinstance(binding, dict)
            or not isinstance(binding.get("kind"), str)
            or binding["kind"] not in {"files", "sqlite"}
        ):
            raise ValueError("Unknown primitive owner type")
        path = safe_path(project, binding.get("path"))
        if binding["kind"] == "files" and not path.exists():
            raise ValueError(f"Existing primitive owner is missing: {binding['path']}")
        if binding["kind"] == "sqlite" and binding["path"] != manifest["database"]:
            raise ValueError("SQLite bindings must use this project database")
    validate_config(
        project,
        {
            "schema": "counterfoil-owners-v1",
            "bindings": bindings,
            "observation": manifest.get("observation", {}),
            "context": manifest.get("context", []),
        },
    )
    if not isinstance(manifest.get("providers", {}), dict):
        raise ValueError("providers must be an adapter mapping")
    work_session_policy(manifest)
    runtime_contract = manifest.get("runtime_contract")
    if runtime_contract is not None:
        required = {
            "schema",
            "record_schema",
            "replica_id",
            "runtime_id",
            "database",
            "legacy_database",
        }
        if not isinstance(runtime_contract, dict) or set(runtime_contract) != required:
            raise ValueError("Invalid runtime contract pointer")
        if (
            runtime_contract["schema"] != "counterfoil-runtime-v2"
            or runtime_contract["record_schema"] != 2
            or not isinstance(runtime_contract["replica_id"], str)
            or not isinstance(runtime_contract["runtime_id"], str)
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", runtime_contract["runtime_id"]
            )
            or runtime_contract["database"] != ".counterfoil/state/runtime-v2.db"
            or runtime_contract["legacy_database"] != manifest["database"]
        ):
            raise ValueError("Invalid runtime contract pointer")
        try:
            parsed_replica = uuid.UUID(runtime_contract["replica_id"])
        except ValueError as exc:
            raise ValueError("Invalid runtime contract pointer") from exc
        if str(parsed_replica) != runtime_contract["replica_id"]:
            raise ValueError("Invalid runtime contract pointer")
        safe_path(project, runtime_contract["database"])
    from .loadouts import validate_loadout_declarations

    validate_loadout_declarations(project, manifest, kind="main")


def _write_text(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, temporary = tempfile.mkstemp(prefix=".counterfoil-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def validate_bridges(project: Path) -> None:
    for name in ENTRY_FILES:
        path = safe_path(project, name)
        if not path.is_file() or path.stat().st_size > 300_000:
            raise ValueError(f"Managed Counterfoil bridge missing or invalid: {name}")
        text = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        if (
            text.count(START) != 1
            or text.count(END) != 1
            or (BRIDGE not in text and LEGACY_BRIDGE not in text)
        ):
            raise ValueError(
                f"Managed Counterfoil bridge changed in {name}; restore it explicitly"
            )


def finish_adoption(project: Path, journal: dict) -> dict:
    """Resume only known adoption bytes; changed user files always stop recovery."""
    expected_files = {
        ".counterfoil/.gitignore",
        ".counterfoil/method.json",
        ".counterfoil/METHOD.md",
        *ENTRY_FILES,
    }
    if journal.get("schema") != "counterfoil-adoption-v1":
        raise ValueError("Unknown adoption recovery marker")
    manifest, files = journal.get("manifest"), journal.get("files")
    if (
        not isinstance(manifest, dict)
        or not isinstance(files, dict)
        or set(files) != expected_files
    ):
        raise ValueError("Incomplete adoption recovery marker")
    validate_manifest(project, manifest)
    if (manifest["database"], manifest["method_file"], manifest["guide_file"]) != (
        ".counterfoil/state/work.db",
        ".counterfoil/method.json",
        ".counterfoil/METHOD.md",
    ):
        raise ValueError("Unexpected adoption recovery artifact paths")
    for name, change in files.items():
        if (
            not isinstance(change, dict)
            or set(change) != {"before", "after"}
            or not isinstance(change["after"], str)
            or (change["before"] is not None and not isinstance(change["before"], str))
        ):
            raise ValueError("Invalid adoption recovery file contents")
        path = safe_path(project, name)
        if path.exists() and (not path.is_file() or path.stat().st_size > 1_000_000):
            raise ValueError(f"Adoption recovery file unavailable: {name}")
        actual = path.read_bytes().decode("utf-8") if path.exists() else None
        if actual not in (change["before"], change["after"]):
            raise RevisionConflict(f"{name} changed during adoption; user changes preserved")
    validate_method_document(json.loads(files[".counterfoil/method.json"]["after"]))
    database = safe_path(project, manifest["database"])
    if database.exists():
        PrimitiveStore(database, manifest["project_id"]).validate()
    else:
        database.parent.mkdir(mode=0o700, exist_ok=True)
        # A crash can leave an unused private staging directory, never a half-created
        # final database. Recovery generates another staging database if necessary.
        with tempfile.TemporaryDirectory(prefix=".adoption-", dir=database.parent) as staging:
            staged = Path(staging) / "work.db"
            PrimitiveStore(staged, manifest["project_id"]).initialize()
            os.link(staged, database)  # Refuse a destination created since preflight.
    for name, change in files.items():
        path = safe_path(project, name)
        actual = path.read_bytes().decode("utf-8") if path.exists() else None
        if actual == change["after"]:
            continue
        if actual != change["before"]:
            raise RevisionConflict(f"{name} changed during adoption; user changes preserved")
        _write_text(path, change["after"])
    validate_bridges(project)
    atomic_json(safe_path(project, MANIFEST), manifest)
    safe_path(project, PENDING).unlink()
    return manifest


def initialize(
    project: Path,
    owners: Path | None = None,
    *,
    expected_identity: tuple[int, int] | None = None,
) -> dict:
    project = project.expanduser().resolve(strict=True)
    if expected_identity is not None and directory_identity(project) != expected_identity:
        raise ValueError("Project directory identity changed before initialization")
    if not project.is_dir() or project in {Path.home().resolve(), Path(project.anchor)}:
        raise ValueError("Choose a project directory, not your home or filesystem root")
    supplied = read_config(project, owners) if owners is not None else None
    legacy_db = safe_path(project, ".counterfoil/work.db")
    if (
        not safe_path(project, MANIFEST).exists()
        and not safe_path(project, PENDING).exists()
        and legacy_db.exists()
    ):
        if not supplied or not any(
            b == {"kind": "files", "path": ".counterfoil/work.db"}
            for b in supplied["bindings"].values()
        ):
            raise ValueError(
                "Existing legacy database requires explicit read-only owner bindings"
            )
    with project_lock(project):
        if expected_identity is not None and directory_identity(project) != expected_identity:
            raise ValueError("Project directory identity changed before initialization")
        state = safe_path(project, ".counterfoil/state")
        if state.exists() and not state.is_dir():
            raise ValueError(
                ".counterfoil/state must be a directory; existing file left unchanged"
            )
        if safe_path(project, MANIFEST).exists():
            manifest = load_project(project)
            _same_configuration(project, manifest, supplied)
            project_context(project)
            validate_bridges(project)
            PrimitiveStore(
                safe_path(project, manifest["database"]), manifest["project_id"]
            ).initialize()
            pending = safe_path(project, PENDING)
            if pending.exists():
                journal = read_json(pending, 2_000_000)
                if journal.get("manifest") != manifest:
                    raise ValueError("Adoption recovery marker conflicts with the project")
                pending.unlink()
            return manifest
        if safe_path(project, PENDING).exists():
            journal = read_json(safe_path(project, PENDING), 2_000_000)
            _same_configuration(project, journal["manifest"], supplied)
            return finish_adoption(project, journal)
        # Preflight all mutations before creating method or provider entry files.
        names = (
            ".counterfoil/method.json",
            ".counterfoil/METHOD.md",
            ".counterfoil/.gitignore",
            ".counterfoil/state/work.db",
        )
        for name in names:
            if safe_path(project, name).exists():
                raise ValueError(
                    f"Unmanaged Counterfoil file exists: {name}; bind or recover it explicitly"
                )
        entries = {}
        for name in ENTRY_FILES:
            path = safe_path(project, name)
            if path.exists() and (not path.is_file() or path.stat().st_size > 256_000):
                raise ValueError(f"Cannot safely append instruction bridge to {name}")
            text = path.read_bytes().decode("utf-8") if path.exists() else ""
            if START in text or END in text:
                raise ValueError(f"Unmanaged/incomplete Counterfoil bridge in {name}")
            entries[name] = text if path.exists() else None
        dbpath = DATABASE
        configuration = supplied or validate_config(
            project, {"schema": "counterfoil-owners-v1"}
        )
        bindings = {kind: {"kind": "sqlite", "path": dbpath} for kind in (*FIELDS, "graph")}
        bindings.update(configuration["bindings"])
        manifest = {
            "schema": "counterfoil-project-v1",
            "project_id": str(uuid.uuid4()),
            "method_version": METHOD_VERSION,
            "method_file": ".counterfoil/method.json",
            "guide_file": ".counterfoil/METHOD.md",
            "database": dbpath,
            "profile": "generic",
            "observation": configuration["observation"],
            "context": configuration["context"],
            "bindings": bindings,
            "providers": {},
            "created_at": now(),
        }
        for binding in bindings.values():
            safe_path(project, binding["path"])
        method = {
            "revision": 1,
            "method": dict(DEFAULT_METHOD),
            "history": [
                {
                    "revision": 1,
                    "method": dict(DEFAULT_METHOD),
                    "reason": "Project adopted",
                    "at": now(),
                }
            ],
        }
        files = {
            ".counterfoil/.gitignore": {
                "before": None,
                "after": "state/\n.project.lock\n.adoption.json\n.method-upgrade.json\n",
            },
            ".counterfoil/method.json": {
                "before": None,
                "after": json.dumps(method, ensure_ascii=False, indent=2) + "\n",
            },
            ".counterfoil/METHOD.md": {"before": None, "after": GUIDE},
            **{
                name: {
                    "before": original,
                    "after": (original or "")
                    + BRIDGE
                    + "\nRelated Counterfoil entry cards: "
                    + ", ".join(f"[{peer}]({peer})" for peer in ENTRY_FILES if peer != name)
                    + "\n",
                }
                for name, original in entries.items()
            },
        }
        journal = {"schema": "counterfoil-adoption-v1", "manifest": manifest, "files": files}
        atomic_json(safe_path(project, PENDING), journal)
        return finish_adoption(project, journal)


def project_context(project: Path) -> dict:
    project = project.expanduser().resolve(strict=True)
    with project_lock(project, write=False):
        return _project_context(project)


def project_context_for(ref: ProjectRef, *, displayed_root: Path | None = None) -> dict:
    """Build selected project context; the optional root label changes no file read."""
    if displayed_root is not None and (
        not isinstance(displayed_root, Path) or not displayed_root.is_absolute()
    ):
        raise ValueError("Displayed project root must be an absolute path")
    manifest = load_project_ref(ref)
    if ref.kind == "main":
        _guard_main_context(ref.repository, manifest.get("context", []))
    config = load_owner_config_for(ref)
    return _build_project_context(
        ref.repository,
        {**manifest, "bindings": config["bindings"]},
        config,
        ref=ref,
        displayed_root=displayed_root,
    )


def _project_context(project: Path) -> dict:
    project = project.expanduser().resolve(strict=True)
    manifest = load_project(project)
    _guard_main_context(project, manifest.get("context", []))
    config = validate_config(
        project,
        {
            "schema": "counterfoil-owners-v1",
            "bindings": manifest["bindings"],
            "observation": manifest.get("observation", {}),
            "context": manifest.get("context", []),
        },
    )
    return _build_project_context(project, manifest, config)


def _build_project_context(
    project: Path,
    manifest: dict,
    config: dict,
    *,
    ref: ProjectRef | None = None,
    displayed_root: Path | None = None,
) -> dict:
    methodpath = safe_path(project, manifest["method_file"])
    method = read_json(methodpath, 2_000_000)
    validate_method_document(method)
    guidepath = safe_path(project, manifest["guide_file"])
    if not guidepath.is_file() or guidepath.stat().st_size > 32_000:
        raise ValueError("Project method guide missing or exceeds 32000 bytes")
    guide = guidepath.read_text()
    owners = "\n".join(
        f"- {kind}: {binding['kind']} at {binding['path']}"
        for kind, binding in manifest["bindings"].items()
    )
    local = "\n".join(
        f"Declared project context: {relative}\n" + read_context(safe_path(project, relative))
        for relative in config["context"]
    )
    version = manifest.get("method_version", "internal")
    root_label = displayed_root or project
    context = (
        f"Project root: {root_label}\nProject identity: {manifest['project_id']}\n"
        f"Project declaration: "
        f"{ref.declaration_path.relative_to(project) if ref else MANIFEST}\n"
        f"Project method file: {manifest['method_file']}\n"
        f"Project method guide: {manifest['guide_file']}\n"
        f"Project method version: {version}; "
        f"revision {method['revision']}.\n"
        f"Authoritative project mappings:\n{owners}\n{local}\n\n{guide}"
    )
    digest = hashlib.sha256(
        json.dumps(
            {
                "manifest": {k: v for k, v in manifest.items() if k != "profile"},
                "context": local,
                "method": method["method"],
                "revision": method["revision"],
                "guide": guide,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    result = {
        "project_id": manifest["project_id"],
        "project_manifest": str(ref.declaration_path.relative_to(project)) if ref else MANIFEST,
        "method_source": "project",
        "method_revision": method["revision"],
        "method": method["method"],
        "method_digest": digest,
        "context": context,
        "provider_adapters": manifest.get("providers", {}),
    }
    if "runtime_contract" in manifest:
        result["runtime_contract"] = manifest["runtime_contract"]
    return result


def _guard_main_context(project: Path, context_paths: list[str]) -> None:
    if not context_paths:
        return
    from .project_scope import declared_internal_content_scopes

    scopes = declared_internal_content_scopes(project) if (project / ".git").exists() else ()
    reject_main_context_overlap(project, context_paths, scopes)


def reject_main_context_overlap(
    project: Path, context_paths: list[str], internal_scopes: tuple[str, ...]
) -> None:
    """Keep explicitly declared main context out of internal content directories."""
    from .owner_config import same_scope_directory

    if any(
        same_scope_directory(project, relative, scope)
        for relative in context_paths
        for scope in internal_scopes
    ):
        raise ValueError("Main project context belongs to an internal project content scope")


def validate_method(expected: int, method: dict, reason: str) -> None:
    if type(expected) is not int or expected < 1:
        raise ValueError("Invalid method revision")
    if not isinstance(method, dict) or set(method) != set(DEFAULT_METHOD):
        raise ValueError("Method must contain exactly WS00–WS05")
    if any(not isinstance(v, str) or not v.strip() or len(v) > 8000 for v in method.values()):
        raise ValueError("Each workstream needs 1–8000 characters")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValueError("A bounded revision reason is required")


def validate_method_document(document: dict) -> None:
    if not isinstance(document, dict):
        raise ValueError("Method document must be an object")
    validate_method(document.get("revision"), document.get("method"), "load")
    history = document.get("history")
    if not isinstance(history, list) or not history:
        raise ValueError("Method history must contain the current revision")
    previous = 0
    for entry in history:
        if not isinstance(entry, dict):
            raise ValueError("Invalid method history entry")
        validate_method(entry.get("revision"), entry.get("method"), entry.get("reason"))
        if (
            entry["revision"] <= previous
            or not isinstance(entry.get("at"), str)
            or not entry["at"]
        ):
            raise ValueError("Invalid method history revision order or timestamp")
        previous = entry["revision"]
    if (
        history[-1]["revision"] != document["revision"]
        or history[-1]["method"] != document["method"]
    ):
        raise ValueError("Method history does not match the current revision")


def revise_method(
    project: Path,
    expected: int,
    method: dict,
    reason: str,
    *,
    expected_digest: str | None = None,
) -> dict:
    validate_method(expected, method, reason)
    project = project.expanduser().resolve(strict=True)
    with project_lock(project):
        context = project_context(project)
        if expected_digest is not None and context["method_digest"] != expected_digest:
            raise RevisionConflict(
                "Project method or mappings changed since the draft was saved"
            )
        manifest = load_project(project)
        path = safe_path(project, manifest["method_file"])
        current = read_json(path, 2_000_000)
        validate_method_document(current)
        if current["revision"] != expected:
            raise RevisionConflict("Project method changed; reload before applying")
        revision = expected + 1
        current["history"].append(
            {"revision": revision, "method": method, "reason": reason, "at": now()}
        )
        current.update(revision=revision, method=dict(method))
        if len(json.dumps(current).encode()) > 2_000_000:
            raise ValueError(
                "Method history exceeds 2 MB; archive it explicitly before editing"
            )
        atomic_json(path, current)
        return {"revision": revision, "method": method}


def primitive_store(project: Path) -> PrimitiveStore:
    manifest = load_project(project)
    return PrimitiveStore(safe_path(project, manifest["database"]), manifest["project_id"])


def primitive_store_for(ref: ProjectRef) -> PrimitiveStore:
    """Open only the selected checkout replica's fallback primitive namespace."""
    load_project_ref(ref)
    ref.require_replica()
    path = ref.private_state_root / "work.db"
    if path.is_symlink() or ref.private_state_root.is_symlink():
        raise ValueError("Symlink private database path refused")
    return PrimitiveStore(path, ref.project_id)


def load_runtime_registry(project: Path) -> RuntimeRegistry:
    """Open the exact replica-bound v2 registry after its explicit cutover."""
    from .replica import load_replica
    from .runtime_registry import RuntimeRegistry
    from .runtime_store import RuntimeStore

    selected = project.expanduser().resolve(strict=True)
    manifest = load_project(selected)
    contract = manifest.get("runtime_contract")
    if not isinstance(contract, dict):
        raise ValueError("Project has no migrated runtime contract")
    replica = load_replica(selected, expected_project_id=manifest["project_id"])
    if contract["replica_id"] != replica.replica_id:
        raise ValueError("Runtime contract belongs to a different checkout replica")
    expected_runtime_id = f"runtime:{replica.replica_id}"
    if contract["runtime_id"] != expected_runtime_id:
        raise ValueError("Runtime contract project identity is not canonical")
    state = safe_path(selected, ".counterfoil/state")
    with state_directory_lock(state):
        legacy = PrimitiveStore(
            safe_path(selected, contract["legacy_database"]), manifest["project_id"]
        )
        if not legacy.has_durable_v2_cutover():
            raise ValueError("Runtime registry requires validated durable cutover evidence")
        store = RuntimeStore(
            safe_path(selected, contract["database"]),
            manifest["project_id"],
            replica.replica_id,
        )
        registry = RuntimeRegistry(store)
        root = registry.project_runtime()
        if root.address.runtime_id != expected_runtime_id:
            raise ValueError("Runtime database project identity is not canonical")
        return registry


def _same_configuration(project: Path, manifest: dict, supplied: dict | None) -> None:
    if supplied is None:
        return
    bindings = {kind: {"kind": "sqlite", "path": DATABASE} for kind in (*FIELDS, "graph")}
    bindings.update(supplied["bindings"])
    current = validate_config(
        project,
        {
            "schema": "counterfoil-owners-v1",
            "bindings": manifest["bindings"],
            "observation": manifest.get("observation", {}),
            "context": manifest.get("context", []),
        },
    )
    if dict(supplied, bindings=bindings) != current:
        raise ValueError("Existing adoption cannot be silently reconfigured")
