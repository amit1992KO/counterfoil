"""Digest-pinned, recoverable publication of direct internal project declarations."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .method_upgrade import _sync_directory
from .primitives import IDENTIFIER
from .project import (
    BRIDGE,
    END,
    ENTRY_FILES,
    GUIDE,
    LEGACY_BRIDGE,
    MANIFEST,
    MAX_MANIFEST_BYTES,
    START,
    _write_text,
    load_project,
    project_lock,
    reject_main_context_overlap,
    safe_path,
    validate_bridges,
    validate_method_document,
)
from .project_scope import (
    _MAX_PROJECTS,
    _SLUG,
    _declared_project_refs,
    _overlap,
    _repository_root,
    _scope,
)
from .store import DEFAULT_METHOD, RevisionConflict, atomic_json

_JOURNAL_SCHEMA = "counterfoil-internal-project-create-journal-v1"
_MAX_CARD_BYTES = 300_000
_MAX_JOURNAL_BYTES = 2_000_000
_FILES = ("project.json", "method.json", "METHOD.md")


@dataclass(frozen=True)
class InternalProjectRequest:
    project_id: str
    slug: str
    display_name: str
    content_scope: tuple[str, ...]
    retry_key: str


@dataclass(frozen=True)
class ProjectCreatePlan:
    repository: Path
    request: InternalProjectRequest
    declaration_path: Path
    digest: str
    root_manifest_sha256: str
    existing_projects: tuple[tuple[str, str], ...]
    scope_identities: tuple[tuple[str, int, int], ...]
    files: tuple[tuple[str, bytes], ...]
    cards: tuple[tuple[str, bytes, bytes], ...]


@dataclass(frozen=True)
class ProjectCreateReceipt:
    project_id: str
    slug: str
    declaration_path: Path
    plan_digest: str
    retry_key: str
    integration_status: Literal["pending-integration"] = "pending-integration"


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _request_dict(request: InternalProjectRequest) -> dict:
    return {
        "project_id": request.project_id,
        "slug": request.slug,
        "display_name": request.display_name,
        "content_scope": list(request.content_scope),
        "retry_key": request.retry_key,
    }


def _validate_request(repository: Path, request: InternalProjectRequest) -> tuple[str, ...]:
    if type(request) is not InternalProjectRequest:
        raise ValueError("Invalid internal project request")
    if (
        type(request.project_id) is not str
        or IDENTIFIER.fullmatch(request.project_id) is None
        or type(request.slug) is not str
        or _SLUG.fullmatch(request.slug) is None
        or type(request.retry_key) is not str
        or IDENTIFIER.fullmatch(request.retry_key) is None
    ):
        raise ValueError("Invalid internal project identity, slug, or retry key")
    label = request.display_name
    if (
        type(label) is not str
        or not label.strip()
        or label != label.strip()
        or len(label) > 160
        or any(unicodedata.category(character) == "Cc" for character in label)
    ):
        raise ValueError("Invalid internal project display name")
    if type(request.content_scope) is not tuple:
        raise ValueError("Invalid internal project content scope")
    return _scope(repository, list(request.content_scope))


def _regular_bytes(path: Path, limit: int) -> bytes:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ValueError(f"Unavailable exact file: {path.name}") from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise ValueError(f"Invalid exact file: {path.name}")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            data = handle.read(limit + 1)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(data) > limit:
        raise ValueError(f"Invalid exact file: {path.name}")
    return data


def _routed_card(data: bytes, name: str) -> bytes:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 root card: {name}") from exc
    if data.count(START.encode()) != 1 or data.count(END.encode()) != 1:
        raise ValueError(f"Managed Counterfoil bridge changed in {name}")
    ending = b"\r\n" if b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"") else b"\n"
    old = LEGACY_BRIDGE.encode().replace(b"\n", ending)
    new = BRIDGE.encode().replace(b"\n", ending)
    if data.count(old) == 1:
        return data.replace(old, new, 1)
    if data.count(new) == 1:
        return data
    raise ValueError(f"Managed Counterfoil bridge changed in {name}")


def _files(request: InternalProjectRequest, adopted_at: str) -> tuple[tuple[str, bytes], ...]:
    directory = f".counterfoil/projects/{request.slug}"
    declaration = {
        "schema": "counterfoil-internal-project-v1",
        "project_id": request.project_id,
        "slug": request.slug,
        "display_name": request.display_name,
        "content_scope": list(request.content_scope),
        "method_file": f"{directory}/method.json",
        "guide_file": f"{directory}/METHOD.md",
        "bindings": {},
        "context_packages": {},
        "loadouts": {},
        "default_loadout_id": None,
    }
    method = {
        "revision": 1,
        "method": dict(DEFAULT_METHOD),
        "history": [
            {
                "revision": 1,
                "method": dict(DEFAULT_METHOD),
                "reason": "Internal project method baseline",
                "at": adopted_at,
            }
        ],
    }
    validate_method_document(method)
    guide = (
        GUIDE.replace("`.counterfoil/project.json`", f"`{directory}/project.json`")
        .replace("`.counterfoil/method.json`", f"`{directory}/method.json`")
        .replace(
            ".counterfoil/state/work.db",
            f".counterfoil/state/projects/{request.project_id}/work.db",
        )
    )
    return (
        (
            "project.json",
            json.dumps(declaration, ensure_ascii=False, indent=2).encode() + b"\n",
        ),
        ("method.json", json.dumps(method, ensure_ascii=False, indent=2).encode() + b"\n"),
        ("METHOD.md", guide.encode()),
    )


def _plan_body(plan: ProjectCreatePlan) -> dict:
    return {
        "repository": str(plan.repository),
        "request": _request_dict(plan.request),
        "root_manifest_sha256": plan.root_manifest_sha256,
        "existing_projects": [list(row) for row in plan.existing_projects],
        "scope_identities": [list(row) for row in plan.scope_identities],
        "files": [[name, data.decode("utf-8")] for name, data in plan.files],
        "cards": [
            [name, before.decode("utf-8"), after.decode("utf-8")]
            for name, before, after in plan.cards
        ],
    }


def _existing_pins(
    repository: Path, *, exclude_slug: str | None = None
) -> tuple[tuple[str, str], ...]:
    refs = _declared_project_refs(repository)
    return tuple(
        (ref.slug or "", _sha256(_regular_bytes(ref.declaration_path, MAX_MANIFEST_BYTES)))
        for ref in refs[1:]
        if ref.slug != exclude_slug
    )


def preview_internal_project(
    repository: Path, request: InternalProjectRequest
) -> ProjectCreatePlan:
    """Return exact proposed declaration and card bytes without touching the checkout."""
    repository = _repository_root(repository)
    with project_lock(repository, write=False):
        scopes = _validate_request(repository, request)
        refs = _declared_project_refs(repository)
        if len(refs) - 1 >= _MAX_PROJECTS:
            raise ValueError("Too many internal projects")
        if any(ref.project_id.casefold() == request.project_id.casefold() for ref in refs):
            raise ValueError("duplicate-project-id")
        if any(ref.slug and ref.slug.casefold() == request.slug.casefold() for ref in refs):
            raise ValueError("duplicate-project-slug")
        if any(
            _overlap(scope, existing)
            for scope in scopes
            for ref in refs[1:]
            for existing in ref.content_scope
        ):
            raise ValueError("Internal project content scopes overlap")
        declaration_path = safe_path(
            repository, f".counterfoil/projects/{request.slug}/project.json"
        )
        if declaration_path.parent.exists():
            raise ValueError("duplicate-project-slug")
        root = safe_path(repository, ".counterfoil/projects")
        if root.exists() and not root.is_dir():
            raise ValueError("Internal projects path must be a directory")
        if root.exists() and len(tuple(root.iterdir())) >= _MAX_PROJECTS:
            raise ValueError("Too many internal projects")
        validate_bridges(repository)
        main = load_project(repository)
        reject_main_context_overlap(repository, main.get("context", []), scopes)
        root_manifest_sha256 = _sha256(
            _regular_bytes(safe_path(repository, MANIFEST), MAX_MANIFEST_BYTES)
        )
        card_rows = tuple(
            (name, before, _routed_card(before, name))
            for name in ENTRY_FILES
            for before in [_regular_bytes(safe_path(repository, name), _MAX_CARD_BYTES)]
        )
        identities = tuple(
            (scope, metadata.st_dev, metadata.st_ino)
            for scope in scopes
            for metadata in [os.stat(safe_path(repository, scope), follow_symlinks=False)]
        )
        plan = ProjectCreatePlan(
            repository=repository,
            request=request,
            declaration_path=declaration_path,
            digest="",
            root_manifest_sha256=root_manifest_sha256,
            existing_projects=_existing_pins(repository),
            scope_identities=identities,
            files=_files(request, main["created_at"]),
            cards=card_rows,
        )
        return ProjectCreatePlan(
            **(vars(plan) | {"digest": _sha256(_canonical(_plan_body(plan)))})
        )


def _journal_path(repository: Path, retry_key: str) -> Path:
    key_hash = _sha256(retry_key.encode("utf-8"))
    return safe_path(repository, f".counterfoil/state/project-create-{key_hash}.json")


def _stage_path(repository: Path, retry_key: str) -> Path:
    key_hash = _sha256(retry_key.encode("utf-8"))
    return safe_path(repository, f".counterfoil/state/project-create-stage-{key_hash}")


def _read_journal(path: Path) -> dict:
    data = _regular_bytes(path, _MAX_JOURNAL_BYTES)

    def unique(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate project create journal field")
            result[key] = value
        return result

    try:
        journal = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid project create journal") from exc
    if not isinstance(journal, dict):
        raise ValueError("Invalid project create journal")
    return journal


def _restore_plan(
    repository: Path, request: InternalProjectRequest, journal: dict
) -> ProjectCreatePlan:
    if set(journal) != {"schema", "phase", "plan", "digest", "receipt"}:
        raise ValueError("Invalid project create journal fields")
    if journal["schema"] != _JOURNAL_SCHEMA or journal["phase"] not in {"intent", "complete"}:
        raise ValueError("Invalid project create journal schema or phase")
    body = journal["plan"]
    if not isinstance(body, dict) or set(body) != {
        "repository",
        "request",
        "root_manifest_sha256",
        "existing_projects",
        "scope_identities",
        "files",
        "cards",
    }:
        raise ValueError("Invalid project create journal plan")
    if body["repository"] != str(repository) or body["request"] != _request_dict(request):
        raise ValueError("retry-key-conflict")
    if journal["digest"] != _sha256(_canonical(body)):
        raise ValueError("Invalid project create journal digest")
    files = body["files"]
    cards = body["cards"]
    if (
        not isinstance(files, list)
        or [row[0] for row in files if isinstance(row, list) and len(row) == 2] != list(_FILES)
        or len(files) != len(_FILES)
        or not isinstance(cards, list)
        or [row[0] for row in cards if isinstance(row, list) and len(row) == 3]
        != list(ENTRY_FILES)
        or len(cards) != len(ENTRY_FILES)
        or any(not all(isinstance(value, str) for value in row) for row in (*files, *cards))
    ):
        raise ValueError("Invalid project create journal artifacts")
    plan = ProjectCreatePlan(
        repository=repository,
        request=request,
        declaration_path=safe_path(
            repository, f".counterfoil/projects/{request.slug}/project.json"
        ),
        digest=journal["digest"],
        root_manifest_sha256=body["root_manifest_sha256"],
        existing_projects=tuple(tuple(row) for row in body["existing_projects"]),
        scope_identities=tuple(tuple(row) for row in body["scope_identities"]),
        files=tuple((row[0], row[1].encode()) for row in files),
        cards=tuple((row[0], row[1].encode(), row[2].encode()) for row in cards),
    )
    if _plan_body(plan) != body:
        raise ValueError("Invalid project create journal plan")
    return plan


def _regular_bytes_at(directory_fd: int, name: str, limit: int) -> bytes:
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise RevisionConflict("Project publication file is not bounded and regular")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            data = handle.read(limit + 1)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(data) > limit:
        raise RevisionConflict("Project publication file exceeds byte bound")
    return data


def _validate_directory_at(
    parent_fd: int,
    name: str,
    path: Path,
    files: tuple[tuple[str, bytes], ...],
    *,
    expected_identity: tuple[int, int] | None = None,
) -> tuple[int, int]:
    descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        metadata = os.fstat(descriptor)
        identity = (metadata.st_dev, metadata.st_ino)
        if expected_identity is not None and identity != expected_identity:
            raise RevisionConflict("Project publication directory identity changed")
        _same_open_directory(path, descriptor)
        if set(os.listdir(descriptor)) != set(_FILES):
            raise RevisionConflict("Project publication directory changed")
        for filename, expected in files:
            if _regular_bytes_at(descriptor, filename, MAX_MANIFEST_BYTES) != expected:
                raise RevisionConflict("Project publication bytes changed")
        _same_open_directory(path, descriptor)
        return identity
    finally:
        os.close(descriptor)


def _write_stage(path: Path, files: tuple[tuple[str, bytes], ...]) -> tuple[int, int]:
    parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _same_open_directory(path.parent, parent_fd)
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent_fd)
            os.fsync(parent_fd)
        except FileExistsError:
            pass
        stage_fd = os.open(
            path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
        )
        try:
            metadata = os.fstat(stage_fd)
            identity = (metadata.st_dev, metadata.st_ino)
            for index, (name, data) in enumerate(files, start=1):
                _same_open_directory(path.parent, parent_fd)
                _same_open_directory(path, stage_fd)
                try:
                    existing = _regular_bytes_at(stage_fd, name, MAX_MANIFEST_BYTES)
                except FileNotFoundError:
                    descriptor = os.open(
                        name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o644,
                        dir_fd=stage_fd,
                    )
                    with os.fdopen(descriptor, "wb") as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.fsync(stage_fd)
                else:
                    if existing == data:
                        pass
                    elif len(existing) < len(data) and data.startswith(existing):
                        descriptor = os.open(
                            name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=stage_fd
                        )
                        with os.fdopen(descriptor, "r+b") as handle:
                            metadata = os.fstat(handle.fileno())
                            observed = handle.read(MAX_MANIFEST_BYTES + 1)
                            if (
                                not stat.S_ISREG(metadata.st_mode)
                                or len(observed) >= len(data)
                                or not data.startswith(observed)
                            ):
                                raise RevisionConflict("Staged project file changed")
                            handle.write(data[len(observed) :])
                            handle.flush()
                            os.fsync(handle.fileno())
                        os.fsync(stage_fd)
                    else:
                        raise RevisionConflict("Staged project file changed")
                _creation_checkpoint(f"stage-file-{index}")
            _same_open_directory(path.parent, parent_fd)
            _same_open_directory(path, stage_fd)
            if set(os.listdir(stage_fd)) != set(_FILES):
                raise RevisionConflict("Staged project directory has unknown files")
            os.fsync(stage_fd)
            return identity
        finally:
            os.close(stage_fd)
    finally:
        os.close(parent_fd)


def _creation_checkpoint(phase: str) -> None:
    """Crash-test seam after durable intent and around directory publication."""


def _same_open_directory(path: Path, descriptor: int) -> None:
    """Refuse a renamed or symlink-substituted directory before publication."""
    observed = os.stat(path, follow_symlinks=False)
    opened = os.fstat(descriptor)
    if not stat.S_ISDIR(observed.st_mode) or (observed.st_dev, observed.st_ino) != (
        opened.st_dev,
        opened.st_ino,
    ):
        raise RevisionConflict("Internal projects directory changed during publication")


def _quarantine_substituted_target(
    root_fd: int, state_fd: int, slug: str, retry_key: str
) -> str:
    """Preserve a wrong renamed entry privately so the exact intent can retry."""
    key_hash = _sha256(retry_key.encode("utf-8"))[:16]
    for _ in range(4):
        name = f"project-create-rejected-{key_hash}-{uuid.uuid4().hex}"
        try:
            os.stat(name, dir_fd=state_fd, follow_symlinks=False)
        except FileNotFoundError:
            os.rename(slug, name, src_dir_fd=root_fd, dst_dir_fd=state_fd)
            os.fsync(root_fd)
            os.fsync(state_fd)
            return name
    raise RevisionConflict("No private quarantine path available for substituted project")


def _publish(repository: Path, plan: ProjectCreatePlan) -> None:
    target = plan.declaration_path.parent
    stage = _stage_path(repository, plan.request.retry_key)
    root = safe_path(repository, ".counterfoil/projects")
    if not root.exists():
        root.mkdir(mode=0o755)
        _sync_directory(root.parent)
    if root.is_symlink() or not root.is_dir():
        raise RevisionConflict("Internal projects path changed")
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _same_open_directory(root, root_fd)
        if target.exists():
            _creation_checkpoint("existing-target")
            _same_open_directory(root, root_fd)
            _validate_directory_at(root_fd, target.name, target, plan.files)
        else:
            stage_identity = _write_stage(stage, plan.files)
            _creation_checkpoint("before-rename")
            _same_open_directory(root, root_fd)
            _revalidate_intent(repository, plan)
            try:
                os.stat(plan.request.slug, dir_fd=root_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise RevisionConflict("Internal project target appeared during publication")
            stage_parent_fd = os.open(
                stage.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
            try:
                _same_open_directory(stage.parent, stage_parent_fd)
                _validate_directory_at(
                    stage_parent_fd,
                    stage.name,
                    stage,
                    plan.files,
                    expected_identity=stage_identity,
                )
                os.rename(
                    stage.name,
                    plan.request.slug,
                    src_dir_fd=stage_parent_fd,
                    dst_dir_fd=root_fd,
                )
                observed = os.stat(plan.request.slug, dir_fd=root_fd, follow_symlinks=False)
                if (
                    not stat.S_ISDIR(observed.st_mode)
                    or (
                        observed.st_dev,
                        observed.st_ino,
                    )
                    != stage_identity
                ):
                    quarantined = _quarantine_substituted_target(
                        root_fd,
                        stage_parent_fd,
                        plan.request.slug,
                        plan.request.retry_key,
                    )
                    raise RevisionConflict(
                        "Staged project changed at publication; exact retry can rebuild it; "
                        f"substituted entry preserved in .counterfoil/state/{quarantined}"
                    )
                os.fsync(root_fd)
                os.fsync(stage_parent_fd)
            finally:
                os.close(stage_parent_fd)
            _creation_checkpoint("after-rename")
            _same_open_directory(root, root_fd)
            _validate_directory_at(root_fd, target.name, target, plan.files)
    finally:
        os.close(root_fd)
    for name, before, after in plan.cards:
        path = safe_path(repository, name)
        current = _regular_bytes(path, _MAX_CARD_BYTES)
        if current == after:
            continue
        if current != before:
            raise RevisionConflict(f"Root entry card changed during creation: {name}")
        mode = path.stat().st_mode & 0o777
        _write_text(path, after.decode("utf-8"))
        os.chmod(path, mode)
        _sync_directory(path.parent)
    validate_bridges(repository)


def apply_internal_project(
    repository: Path,
    request: InternalProjectRequest,
    expected_digest: str,
    retry_key: str,
) -> ProjectCreateReceipt:
    """Publish one complete project directory after exact confirmation; retry safely."""
    repository = _repository_root(repository)
    _validate_request(repository, request)
    if type(retry_key) is not str or retry_key != request.retry_key:
        raise ValueError("retry-key-conflict")
    if type(expected_digest) is not str or len(expected_digest) != 64:
        raise ValueError("plan-digest-mismatch")
    with project_lock(repository):
        journal_path = _journal_path(repository, retry_key)
        if journal_path.exists():
            journal = _read_journal(journal_path)
            plan = _restore_plan(repository, request, journal)
            if expected_digest != plan.digest:
                raise ValueError("plan-digest-mismatch")
            receipt = ProjectCreateReceipt(
                request.project_id, request.slug, plan.declaration_path, plan.digest, retry_key
            )
            if journal["receipt"] != _receipt_dict(receipt):
                raise ValueError("Invalid project create journal receipt")
            if journal["phase"] == "complete":
                return receipt
            _revalidate_intent(repository, plan)
        else:
            plan = preview_internal_project(repository, request)
            if expected_digest != plan.digest:
                raise ValueError("plan-digest-mismatch")
            receipt = ProjectCreateReceipt(
                request.project_id, request.slug, plan.declaration_path, plan.digest, retry_key
            )
            journal = {
                "schema": _JOURNAL_SCHEMA,
                "phase": "intent",
                "plan": _plan_body(plan),
                "digest": plan.digest,
                "receipt": _receipt_dict(receipt),
            }
            if len(_canonical(journal)) > _MAX_JOURNAL_BYTES:
                raise ValueError("Project create journal exceeds byte bound")
            atomic_json(journal_path, journal)
            _sync_directory(journal_path.parent)
        _revalidate_intent(repository, plan)
        _publish(repository, plan)
        journal["phase"] = "complete"
        atomic_json(journal_path, journal)
        _sync_directory(journal_path.parent)
        return receipt


def _receipt_dict(receipt: ProjectCreateReceipt) -> dict:
    return {
        "project_id": receipt.project_id,
        "slug": receipt.slug,
        "declaration_path": str(receipt.declaration_path),
        "plan_digest": receipt.plan_digest,
        "retry_key": receipt.retry_key,
        "integration_status": receipt.integration_status,
    }


def _revalidate_intent(repository: Path, plan: ProjectCreatePlan) -> None:
    if (
        _sha256(_regular_bytes(safe_path(repository, MANIFEST), MAX_MANIFEST_BYTES))
        != plan.root_manifest_sha256
    ):
        raise RevisionConflict("Main project changed since creation preview")
    if _existing_pins(repository, exclude_slug=plan.request.slug) != plan.existing_projects:
        raise RevisionConflict("Internal projects changed since creation preview")
    if _validate_request(repository, plan.request) != plan.request.content_scope:
        raise RevisionConflict("Content scope changed since creation preview")
    for scope, device, inode in plan.scope_identities:
        metadata = os.stat(safe_path(repository, scope), follow_symlinks=False)
        if (metadata.st_dev, metadata.st_ino) != (device, inode):
            raise RevisionConflict("Content scope changed since creation preview")
    for name, before, after in plan.cards:
        current = _regular_bytes(safe_path(repository, name), _MAX_CARD_BYTES)
        if current not in (before, after):
            raise RevisionConflict(f"Root entry card changed during creation: {name}")
