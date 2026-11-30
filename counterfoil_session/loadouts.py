"""Strict project-owned context loadouts and immutable exact-byte resolutions."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import unicodedata
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from .method_upgrade import _sync_directory
from .owner_config import owner_path, same_scope_directory
from .primitives import IDENTIFIER
from .project import MAX_MANIFEST_BYTES, project_context_for, project_lock, safe_path
from .project_scope import ProjectRef, load_project_ref
from .store import RevisionConflict, atomic_json

MAX_PACKAGES = 32
MAX_LOADOUTS = 32
MAX_SOURCES = 64
MAX_SKILLS = 32
MAX_SOURCE_BYTES = 16_000
MAX_AGGREGATE_BYTES = 512_000
_TEXT_SUFFIXES = {".md", ".txt"}


@dataclass(frozen=True)
class ContextSource:
    source_id: str
    path: str
    required: bool
    transport: Literal["supplied", "discoverable"] = "supplied"


@dataclass(frozen=True)
class ContextPackage:
    package_id: str
    display_name: str
    purpose: str
    revision: int
    sources: tuple[ContextSource, ...]

    def __post_init__(self) -> None:
        if type(self.sources) is not tuple or any(
            type(source) is not ContextSource for source in self.sources
        ):
            raise ValueError("Context package sources must be immutable")


@dataclass(frozen=True)
class LoadoutDefinition:
    loadout_id: str
    display_name: str
    purpose: str
    revision: int
    package_ids: tuple[str, ...]
    requested_skill_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.package_ids) is not tuple or type(self.requested_skill_ids) is not tuple:
            raise ValueError("Loadout selection must be immutable")


@dataclass(frozen=True)
class SourceResolution:
    source_id: str
    path: str
    required: bool
    utf8_bytes: int
    sha256: str
    transport: Literal["supplied", "discoverable", "omitted"]
    omission_reason: str | None
    supplied_text: str | None
    file_device: int | None = None
    file_inode: int | None = None
    file_ctime_ns: int | None = None


@dataclass(frozen=True)
class SourceOmission:
    source_id: str
    path: str
    reason: Literal["unavailable", "context-budget"]


@dataclass(frozen=True)
class SkillResolution:
    skill_id: str
    selected: bool = True
    supplied: bool = False
    provider_confirmed: bool | None = None

    @property
    def state(self) -> Literal["selected", "supplied", "provider-confirmed"]:
        if self.provider_confirmed is True:
            return "provider-confirmed"
        return "supplied" if self.supplied else "selected"


@dataclass(frozen=True)
class LoadoutResolution:
    project_id: str
    loadout_id: str | None
    revision: int | None
    package_ids: tuple[str, ...]
    sources: tuple[SourceResolution, ...]
    omissions: tuple[SourceOmission, ...]
    requested_skills: tuple[SkillResolution, ...]
    context_fully_supplied: bool
    digest: str
    package_pins: tuple[tuple[str, int], ...] = ()

    @property
    def fully_loaded(self) -> bool:
        return self.context_fully_supplied and all(
            skill.provider_confirmed is True for skill in self.requested_skills
        )


@dataclass(frozen=True)
class LoadoutSavePreview:
    project_id: str
    declaration_path: Path
    definition: LoadoutDefinition
    packages: tuple[ContextPackage, ...]
    expected_revision: int
    make_default: bool
    retry_key: str
    expected_declaration_sha256: str
    proposed_declaration: bytes
    source_pins: tuple[tuple[str, str, str, int | None, int | None, int | None], ...]
    digest: str


@dataclass(frozen=True)
class LoadoutSaveReceipt:
    project_id: str
    loadout_id: str
    new_revision: int
    declaration_sha256: str
    plan_digest: str
    retry_key: str


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _identifier(value: object, label: str) -> str:
    if type(value) is not str or IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"Invalid {label}")
    return value


def _label(value: object, label: str, limit: int) -> str:
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or len(value) > limit
        or any(unicodedata.category(character).startswith("C") for character in value)
    ):
        raise ValueError(f"Invalid {label}")
    return value


def _revision(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 1_000_000:
        raise ValueError("Invalid loadout/package revision")
    return value


def _ids(value: object, label: str, limit: int) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > limit:
        raise ValueError(f"Invalid {label}")
    result = tuple(_identifier(item, label) for item in value)
    if len(set(result)) != len(result):
        raise ValueError(f"Duplicate {label}")
    return result


def _source_path(repository: Path, kind: str, scopes: tuple[str, ...], relative: str) -> None:
    if type(relative) is not str:
        raise ValueError("Invalid context source path")
    path = owner_path(repository, relative)
    if path.suffix not in _TEXT_SUFFIXES:
        raise ValueError("Unsupported context source format")
    if kind == "internal" and not any(
        same_scope_directory(repository, relative, scope) for scope in scopes
    ):
        raise ValueError("Context source is outside selected project content scope")
    if kind == "main" and Path(relative).parts[:2] == (".counterfoil", "projects"):
        raise ValueError("Main context cannot select an internal project declaration")


def _source_from_dict(
    repository: Path, kind: str, scopes: tuple[str, ...], value: object
) -> ContextSource:
    if not isinstance(value, dict) or set(value) != {
        "source_id",
        "path",
        "required",
        "transport",
    }:
        raise ValueError("Context source requires exact fields")
    source_id = _identifier(value["source_id"], "source ID")
    path = value["path"]
    _source_path(repository, kind, scopes, path)
    if (
        type(value["required"]) is not bool
        or type(value["transport"]) is not str
        or value["transport"]
        not in {
            "supplied",
            "discoverable",
        }
    ):
        raise ValueError("Invalid context source requirement or transport")
    return ContextSource(source_id, path, value["required"], value["transport"])


def _package_from_dict(
    repository: Path, kind: str, scopes: tuple[str, ...], package_id: str, value: object
) -> ContextPackage:
    if not isinstance(value, dict) or set(value) != {
        "display_name",
        "purpose",
        "revision",
        "sources",
    }:
        raise ValueError("Context package requires exact fields")
    sources = value["sources"]
    if not isinstance(sources, list) or len(sources) > MAX_SOURCES:
        raise ValueError("Invalid context package sources")
    parsed = tuple(_source_from_dict(repository, kind, scopes, row) for row in sources)
    if len({source.source_id for source in parsed}) != len(parsed):
        raise ValueError("Duplicate source ID in context package")
    return ContextPackage(
        _identifier(package_id, "package ID"),
        _label(value["display_name"], "package display name", 160),
        _label(value["purpose"], "package purpose", 2_000),
        _revision(value["revision"]),
        parsed,
    )


def _loadout_from_dict(loadout_id: str, value: object) -> LoadoutDefinition:
    if not isinstance(value, dict) or set(value) != {
        "display_name",
        "purpose",
        "revision",
        "package_ids",
        "requested_skill_ids",
    }:
        raise ValueError("Loadout requires exact fields")
    return LoadoutDefinition(
        _identifier(loadout_id, "loadout ID"),
        _label(value["display_name"], "loadout display name", 160),
        _label(value["purpose"], "loadout purpose", 2_000),
        _revision(value["revision"]),
        _ids(value["package_ids"], "package ID", MAX_PACKAGES),
        _ids(value["requested_skill_ids"], "skill ID", MAX_SKILLS),
    )


def _definitions(
    repository: Path,
    manifest: dict,
    *,
    kind: str,
    content_scope: tuple[str, ...],
) -> tuple[dict[str, ContextPackage], dict[str, LoadoutDefinition], str | None]:
    fields = {"context_packages", "loadouts", "default_loadout_id"}
    if kind == "main" and fields.isdisjoint(manifest):
        return {}, {}, None
    if not fields.issubset(manifest):
        raise ValueError("Incomplete loadout declaration fields")
    raw_packages = manifest["context_packages"]
    raw_loadouts = manifest["loadouts"]
    default = manifest["default_loadout_id"]
    if (
        not isinstance(raw_packages, dict)
        or len(raw_packages) > MAX_PACKAGES
        or not isinstance(raw_loadouts, dict)
        or len(raw_loadouts) > MAX_LOADOUTS
    ):
        raise ValueError("Invalid loadout declaration maps")
    packages = {
        key: _package_from_dict(repository, kind, content_scope, key, row)
        for key, row in raw_packages.items()
    }
    loadouts = {key: _loadout_from_dict(key, row) for key, row in raw_loadouts.items()}
    source_ids = {
        source.source_id for package in packages.values() for source in package.sources
    }
    if len(source_ids) > MAX_SOURCES:
        raise ValueError("Too many context sources")
    known: dict[str, ContextSource] = {}
    for package in packages.values():
        for source in package.sources:
            previous = known.setdefault(source.source_id, source)
            if previous != source:
                raise ValueError("source-identity-conflict")
    for loadout in loadouts.values():
        if any(package_id not in packages for package_id in loadout.package_ids):
            raise ValueError("Unknown package ID in loadout")
    if loadouts:
        if type(default) is not str or default not in loadouts:
            raise ValueError("Exactly one resolvable default loadout is required")
    elif default is not None:
        raise ValueError("Default loadout ID has no loadout")
    return packages, loadouts, default


def validate_loadout_declarations(
    repository: Path,
    manifest: dict,
    *,
    kind: str,
    content_scope: tuple[str, ...] = (),
) -> None:
    """Validate exact schema and references without reading optional source bytes."""
    _definitions(repository, manifest, kind=kind, content_scope=content_scope)


def _exact_file(
    repository: Path, relative: str, limit: int
) -> tuple[bytes, tuple[int, int, int]] | None:
    """Read one bounded file and its identity through no-follow descriptors."""
    safe_path(repository, relative)
    parts = Path(relative).parts
    directory_fd = os.open(repository, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            try:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd
                )
            except FileNotFoundError:
                return None
            os.close(directory_fd)
            directory_fd = next_fd
        try:
            file_fd = os.open(
                parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd
            )
        except FileNotFoundError:
            return None
        try:
            before = os.fstat(file_fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
                raise ValueError(f"Invalid exact context file: {relative}")
            with os.fdopen(file_fd, "rb") as stream:
                file_fd = -1
                data = stream.read(limit + 1)
                after = os.fstat(stream.fileno())
        finally:
            if file_fd >= 0:
                os.close(file_fd)
        if (
            len(data) > limit
            or len(data) != before.st_size
            or (
                before.st_dev,
                before.st_ino,
                before.st_mtime_ns,
                before.st_ctime_ns,
            )
            != (
                after.st_dev,
                after.st_ino,
                after.st_mtime_ns,
                after.st_ctime_ns,
            )
        ):
            raise ValueError(f"Context source changed during read: {relative}")
        data.decode("utf-8")
        return data, (before.st_dev, before.st_ino, before.st_ctime_ns)
    finally:
        os.close(directory_fd)


def _exact_bytes(repository: Path, relative: str, limit: int) -> bytes | None:
    file = _exact_file(repository, relative, limit)
    return file[0] if file is not None else None


def _selected_sources(
    packages: dict[str, ContextPackage], package_ids: tuple[str, ...]
) -> tuple[ContextSource, ...]:
    selected: dict[str, ContextSource] = {}
    for package_id in package_ids:
        for source in packages[package_id].sources:
            selected.setdefault(source.source_id, source)
    return tuple(selected.values())


def _main_scope_guard(ref: ProjectRef, sources: tuple[ContextSource, ...]) -> None:
    if ref.kind != "main":
        return
    from .project_scope import declared_internal_content_scopes

    scopes = declared_internal_content_scopes(ref.repository)
    if any(
        same_scope_directory(ref.repository, source.path, scope)
        for source in sources
        for scope in scopes
    ):
        raise ValueError("Main context belongs to an internal project content scope")


def _result(
    project_id: str,
    loadout_id: str | None,
    revision: int | None,
    package_ids: tuple[str, ...],
    sources: tuple[SourceResolution, ...],
    omissions: tuple[SourceOmission, ...],
    requested_skills: tuple[SkillResolution, ...],
    package_pins: tuple[tuple[str, int], ...] = (),
) -> LoadoutResolution:
    result = LoadoutResolution(
        project_id,
        loadout_id,
        revision,
        package_ids,
        sources,
        omissions,
        requested_skills,
        all(row.transport == "supplied" for row in sources) and not omissions,
        "",
        package_pins,
    )
    return replace(result, digest=_sha256(_canonical(asdict(result) | {"digest": None})))


def _virtual_default(
    ref: ProjectRef, byte_limit: int, virtual_project_root: Path | None
) -> LoadoutResolution:
    context = project_context_for(ref, displayed_root=virtual_project_root)["context"]
    data = context.encode("utf-8")
    if len(data) > byte_limit:
        raise ValueError("required-context-budget: virtual project context exceeds allocation")
    source = SourceResolution(
        "project-context",
        str(ref.declaration_path.relative_to(ref.repository)),
        True,
        len(data),
        _sha256(data),
        "supplied",
        None,
        context,
    )
    return _result(ref.project_id, "default", None, (), (source,), (), ())


def resolve_loadout(
    ref: ProjectRef,
    selection: str | dict | None = None,
    *,
    byte_limit: int,
    virtual_project_root: Path | None = None,
) -> LoadoutResolution:
    """Resolve selected project sources to pinned UTF-8 bytes and explicit limits."""
    if type(byte_limit) is not int or not 0 < byte_limit <= MAX_AGGREGATE_BYTES:
        raise ValueError("Invalid context byte limit")
    with project_lock(ref.repository, write=False):
        manifest = load_project_ref(ref)
        packages, loadouts, default = _definitions(
            ref.repository,
            manifest,
            kind=ref.kind,
            content_scope=ref.content_scope,
        )
        if ref.kind == "main" and not loadouts and selection in (None, "default"):
            return _virtual_default(ref, byte_limit, virtual_project_root)
        if selection is None:
            selection = default
        if isinstance(selection, str):
            if selection not in loadouts:
                raise ValueError("Unknown loadout ID")
            definition = loadouts[selection]
            package_ids = definition.package_ids
            skill_ids = definition.requested_skill_ids
            loadout_id, revision = selection, definition.revision
        elif isinstance(selection, dict) and set(selection) == {
            "package_ids",
            "requested_skill_ids",
        }:
            package_ids = _ids(selection["package_ids"], "package ID", MAX_PACKAGES)
            skill_ids = _ids(selection["requested_skill_ids"], "skill ID", MAX_SKILLS)
            loadout_id, revision = None, None
        else:
            raise ValueError("Invalid loadout selection")
        if any(package_id not in packages for package_id in package_ids):
            raise ValueError("Unknown package ID")
        selected = _selected_sources(packages, package_ids)
        _main_scope_guard(ref, selected)
        read: list[tuple[ContextSource, tuple[bytes, tuple[int, int, int]] | None]] = []
        for source in selected:
            file = _exact_file(ref.repository, source.path, MAX_SOURCE_BYTES)
            if file is None and source.required:
                raise ValueError(f"required-context-unavailable: {source.source_id}")
            read.append((source, file))
        required_bytes = sum(
            len(file[0])
            for source, file in read
            if file is not None and source.required and source.transport == "supplied"
        )
        if required_bytes > byte_limit:
            raise ValueError(
                "required-context-budget: selected required bytes exceed allocation"
            )
        remaining = byte_limit - required_bytes
        resolved: list[SourceResolution] = []
        omissions: list[SourceOmission] = []
        for source, file in read:
            if file is None:
                omissions.append(SourceOmission(source.source_id, source.path, "unavailable"))
                resolved.append(
                    SourceResolution(
                        source.source_id,
                        source.path,
                        source.required,
                        0,
                        "",
                        "omitted",
                        "unavailable",
                        None,
                    )
                )
                continue
            data, (device, inode, changed_at) = file
            digest = _sha256(data)
            if source.transport == "discoverable":
                transport, reason, supplied_text = "discoverable", None, None
            elif source.required or len(data) <= remaining:
                transport, reason, supplied_text = "supplied", None, data.decode("utf-8")
                if not source.required:
                    remaining -= len(data)
            else:
                transport, reason, supplied_text = "omitted", "context-budget", None
                omissions.append(
                    SourceOmission(source.source_id, source.path, "context-budget")
                )
            resolved.append(
                SourceResolution(
                    source.source_id,
                    source.path,
                    source.required,
                    len(data),
                    digest,
                    transport,
                    reason,
                    supplied_text,
                    device,
                    inode,
                    changed_at,
                )
            )
        return _result(
            ref.project_id,
            loadout_id,
            revision,
            package_ids,
            tuple(resolved),
            tuple(omissions),
            tuple(SkillResolution(skill_id) for skill_id in skill_ids),
            tuple((package_id, packages[package_id].revision) for package_id in package_ids),
        )


def _package_dict(package: ContextPackage) -> dict:
    if type(package) is not ContextPackage:
        raise ValueError("Invalid context package")
    return {
        "display_name": package.display_name,
        "purpose": package.purpose,
        "revision": package.revision,
        "sources": [asdict(source) for source in package.sources],
    }


def _loadout_dict(definition: LoadoutDefinition) -> dict:
    if type(definition) is not LoadoutDefinition:
        raise ValueError("Invalid loadout definition")
    return {
        "display_name": definition.display_name,
        "purpose": definition.purpose,
        "revision": definition.revision,
        "package_ids": list(definition.package_ids),
        "requested_skill_ids": list(definition.requested_skill_ids),
    }


def _plan_body(plan: LoadoutSavePreview) -> dict:
    return {
        "project_id": plan.project_id,
        "declaration_path": str(plan.declaration_path),
        "definition": asdict(plan.definition),
        "packages": [asdict(package) for package in plan.packages],
        "expected_revision": plan.expected_revision,
        "make_default": plan.make_default,
        "retry_key": plan.retry_key,
        "expected_declaration_sha256": plan.expected_declaration_sha256,
        "proposed_declaration": plan.proposed_declaration.decode("utf-8"),
        "source_pins": plan.source_pins,
    }


def _pins(
    ref: ProjectRef, sources: tuple[ContextSource, ...]
) -> tuple[tuple[str, str, str, int | None, int | None, int | None], ...]:
    rows = []
    _main_scope_guard(ref, sources)
    for source in sources:
        file = _exact_file(ref.repository, source.path, MAX_SOURCE_BYTES)
        if file is None and source.required:
            raise ValueError(f"required-context-unavailable: {source.source_id}")
        if file is None:
            rows.append((source.source_id, source.path, "", None, None, None))
        else:
            data, (device, inode, changed_at) = file
            rows.append(
                (source.source_id, source.path, _sha256(data), device, inode, changed_at)
            )
    return tuple(rows)


def preview_save_loadout(
    ref: ProjectRef,
    definition: LoadoutDefinition,
    packages: tuple[ContextPackage, ...] = (),
    *,
    expected_revision: int,
    make_default: bool = False,
    retry_key: str,
) -> LoadoutSavePreview:
    """Preview an exact selected-declaration mutation without writing anything."""
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("Invalid expected loadout revision")
    _identifier(retry_key, "retry key")
    if type(packages) is not tuple or len(packages) > MAX_PACKAGES:
        raise ValueError("Invalid context packages")
    if len({package.package_id for package in packages}) != len(packages):
        raise ValueError("Duplicate package ID")
    with project_lock(ref.repository, write=False):
        manifest = load_project_ref(ref)
        current_packages, current_loadouts, current_default = _definitions(
            ref.repository, manifest, kind=ref.kind, content_scope=ref.content_scope
        )
        current = current_loadouts.get(definition.loadout_id)
        actual_revision = current.revision if current else 0
        if actual_revision != expected_revision:
            raise RevisionConflict("stale-loadout-revision")
        if definition.revision != expected_revision + 1:
            raise ValueError("New loadout revision must advance by one")
        proposed = dict(manifest)
        raw_packages = dict(manifest.get("context_packages", {}))
        for package in packages:
            previous = current_packages.get(package.package_id)
            expected_package_revision = previous.revision + 1 if previous else 1
            if package.revision != expected_package_revision:
                raise RevisionConflict("stale-package-revision")
            raw_packages[package.package_id] = _package_dict(package)
        raw_loadouts = dict(manifest.get("loadouts", {}))
        raw_loadouts[definition.loadout_id] = _loadout_dict(definition)
        proposed["context_packages"] = raw_packages
        proposed["loadouts"] = raw_loadouts
        proposed["default_loadout_id"] = (
            definition.loadout_id if make_default else current_default
        )
        validated_packages, validated_loadouts, _ = _definitions(
            ref.repository,
            proposed,
            kind=ref.kind,
            content_scope=ref.content_scope,
        )
        selected = _selected_sources(
            validated_packages, validated_loadouts[definition.loadout_id].package_ids
        )
        pin_sources = {source.source_id: source for source in selected}
        for package in packages:
            for source in package.sources:
                pin_sources.setdefault(source.source_id, source)
        source_pins = _pins(ref, tuple(pin_sources.values()))
        declaration_relative = str(ref.declaration_path.relative_to(ref.repository))
        current_bytes = _exact_bytes(ref.repository, declaration_relative, MAX_MANIFEST_BYTES)
        if current_bytes is None:
            raise ValueError("Selected project declaration missing")
        proposed_bytes = json.dumps(proposed, ensure_ascii=False, indent=2).encode() + b"\n"
        if len(proposed_bytes) > MAX_MANIFEST_BYTES:
            raise ValueError("Proposed project declaration exceeds size limit")
        plan = LoadoutSavePreview(
            ref.project_id,
            ref.declaration_path,
            definition,
            packages,
            expected_revision,
            make_default,
            retry_key,
            _sha256(current_bytes),
            proposed_bytes,
            source_pins,
            "",
        )
        return replace(plan, digest=_sha256(_canonical(_plan_body(plan))))


def _journal_path(ref: ProjectRef, retry_key: str) -> Path:
    return ref.private_state_root / "loadout-saves" / f"{_sha256(retry_key.encode())}.json"


def _ensure_journal_directory(path: Path) -> None:
    """Publish each missing directory and sync its parent before journal writes."""
    missing = []
    current = path
    while True:
        if current.is_symlink():
            raise ValueError("Symlink loadout save journal path refused")
        if current.exists():
            if not current.is_dir():
                raise ValueError("Loadout save journal path is not a directory")
            break
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        _sync_directory(directory.parent)
    if not missing:
        # A prior attempt may have created the directory but stopped before
        # its parent fsync. A retry must establish that durability before writing.
        _sync_directory(path.parent)


def _receipt(plan: LoadoutSavePreview) -> LoadoutSaveReceipt:
    return LoadoutSaveReceipt(
        plan.project_id,
        plan.definition.loadout_id,
        plan.definition.revision,
        _sha256(plan.proposed_declaration),
        plan.digest,
        plan.retry_key,
    )


def _read_journal(path: Path) -> dict | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 20_000:
        raise ValueError("Invalid loadout save journal")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or set(value)
        != {"schema", "plan_digest", "expected_sha256", "proposed_sha256", "state"}
        or value["schema"] != "counterfoil-loadout-save-v1"
        or value["state"] not in {"planned", "applied"}
    ):
        raise ValueError("Invalid loadout save journal")
    return value


def apply_save_loadout(
    ref: ProjectRef, plan: LoadoutSavePreview, *, expected_digest: str
) -> LoadoutSaveReceipt:
    """Apply one digest-pinned save with a durable project-local retry key."""
    if type(plan) is not LoadoutSavePreview or expected_digest != plan.digest:
        raise ValueError("Loadout save digest mismatch")
    if plan.project_id != ref.project_id or plan.declaration_path != ref.declaration_path:
        raise ValueError("Loadout save selected project mismatch")
    if _sha256(_canonical(_plan_body(plan))) != plan.digest:
        raise ValueError("Loadout save digest mismatch")
    with project_lock(ref.repository):
        try:
            load_project_ref(ref)
        except ValueError as exc:
            raise RevisionConflict("stale-loadout-declaration") from exc
        relative = str(ref.declaration_path.relative_to(ref.repository))
        current = _exact_bytes(ref.repository, relative, MAX_MANIFEST_BYTES)
        if current is None:
            raise ValueError("Selected project declaration missing")
        journal_path = _journal_path(ref, plan.retry_key)
        journal = _read_journal(journal_path)
        if journal is not None and journal["plan_digest"] != plan.digest:
            raise RevisionConflict("retry-key-conflict")
        proposed_sha = _sha256(plan.proposed_declaration)
        if journal is not None and (
            journal["expected_sha256"] != plan.expected_declaration_sha256
            or journal["proposed_sha256"] != proposed_sha
        ):
            raise ValueError("Invalid loadout save journal pins")
        if journal is not None and _sha256(current) == proposed_sha:
            if journal["state"] != "applied":
                atomic_json(journal_path, dict(journal, state="applied"))
                _sync_directory(journal_path.parent)
            return _receipt(plan)
        if journal is not None and journal["state"] == "applied":
            raise RevisionConflict("stale-loadout-after-applied")
        if _sha256(current) != plan.expected_declaration_sha256:
            raise RevisionConflict("stale-loadout-declaration")
        try:
            renewed = preview_save_loadout(
                ref,
                plan.definition,
                plan.packages,
                expected_revision=plan.expected_revision,
                make_default=plan.make_default,
                retry_key=plan.retry_key,
            )
        except ValueError as exc:
            raise RevisionConflict("stale-loadout-preview") from exc
        if renewed != plan:
            raise RevisionConflict("stale-loadout-preview")
        _ensure_journal_directory(journal_path.parent)
        if journal is None:
            journal = {
                "schema": "counterfoil-loadout-save-v1",
                "plan_digest": plan.digest,
                "expected_sha256": plan.expected_declaration_sha256,
                "proposed_sha256": proposed_sha,
                "state": "planned",
            }
            atomic_json(journal_path, journal)
            _sync_directory(journal_path.parent)
        from .project import _write_text

        _write_text(ref.declaration_path, plan.proposed_declaration.decode("utf-8"))
        _sync_directory(ref.declaration_path.parent)
        atomic_json(journal_path, dict(journal, state="applied"))
        _sync_directory(journal_path.parent)
        return _receipt(plan)
