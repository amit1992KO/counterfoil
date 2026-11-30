"""Read-only identity and path resolution for projects inside one Git repository."""

from __future__ import annotations

import json
import os
import re
import stat
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from .primitives import FIELDS, IDENTIFIER
from .project import MAX_MANIFEST_BYTES, directory_identity, load_project, safe_path

_INTERNAL_SCHEMA = "counterfoil-internal-project-v1"
_INTERNAL_FIELDS = {
    "schema",
    "project_id",
    "slug",
    "display_name",
    "content_scope",
    "method_file",
    "guide_file",
    "bindings",
    "context_packages",
    "loadouts",
    "default_loadout_id",
}
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
_MAX_PROJECTS = 128
_MAX_SCOPES = 16


@dataclass(frozen=True)
class ProjectRef:
    repository: Path
    project_id: str
    kind: Literal["main", "internal"]
    slug: str | None
    declaration_path: Path
    method_path: Path
    content_scope: tuple[str, ...]
    replica_id: str | None
    private_state_root: Path

    def require_replica(self) -> str:
        if self.replica_id is None:
            raise ValueError("replica-required: this project has no private replica")
        return self.replica_id


def _repository_root(repository: Path) -> Path:
    from .git_workspace import git_command

    supplied = repository.expanduser().absolute()
    try:
        directory_identity(supplied)
        canonical = supplied.resolve(strict=True)
        if canonical != supplied or (canonical / ".git").is_symlink():
            raise ValueError("repository-root-required: symlink checkout refused")
        if git_command(canonical, "rev-parse", "--show-toplevel", allow_failure=True) != str(
            canonical
        ):
            raise ValueError("repository-root-required: select the Git top level")
    except (OSError, ValueError) as exc:
        if isinstance(exc, ValueError) and "repository-root-required" in str(exc):
            raise
        raise ValueError("repository-root-required: select an exact Git top level") from exc
    return canonical


def _state_root(repository: Path, supplied: Path | None) -> Path:
    if supplied is None:
        return safe_path(repository, ".counterfoil/state")
    root = supplied.expanduser().absolute()
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("Symlink private state root refused")
    if root.exists() and not root.is_dir():
        raise ValueError("Private state root must be a directory")
    return root


def _private_root(repository: Path, base: Path, project_id: str, kind: str) -> Path:
    root = base if kind == "main" else base / "projects" / project_id
    if base == repository / ".counterfoil/state":
        relative = str(root.relative_to(repository))
        safe_path(repository, relative)
    else:
        for path in (root, *root.parents):
            if path == base.parent:
                break
            if path.is_symlink():
                raise ValueError("Symlink private state path refused")
    return root


def _replica_id(repository: Path, private_root: Path, project_id: str) -> str | None:
    from .replica import _read_identity

    path = private_root / "replica.json"
    if path.is_symlink():
        raise ValueError("Symlink replica identity refused")
    if not path.exists():
        return None
    identity = _read_identity(path, project_id)
    if (identity.device, identity.inode) != directory_identity(repository):
        raise ValueError("Copied private replica identity refused; run explicit replica rebind")
    return identity.replica_id


def _read_internal(path: Path) -> dict:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Internal project declaration must be a regular file")
        if metadata.st_size > MAX_MANIFEST_BYTES:
            raise ValueError("Internal project declaration is too large")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            data = handle.read(MAX_MANIFEST_BYTES + 1)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("Internal project declaration is too large")

    def unique(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate internal project field")
            result[key] = value
        return result

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid internal project JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("Internal project declaration must be an object")
    return value


def _scope(repository: Path, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > _MAX_SCOPES:
        raise ValueError("Invalid internal project content scope")
    scopes = []
    for relative in value:
        if not isinstance(relative, str) or len(relative) > 500:
            raise ValueError("Invalid internal project content scope")
        if any(
            part in {".counterfoil", ".git", ".ssh", ".aws", "node_modules"}
            for part in _path_key(relative)
        ):
            raise ValueError("Unsafe internal project content scope")
        path = safe_path(repository, relative)
        if not path.is_dir():
            raise ValueError("Internal project content scope must be an existing directory")
        if relative in scopes:
            raise ValueError("Duplicate internal project content scope")
        if any(_overlap(relative, existing) for existing in scopes):
            raise ValueError("Internal project content scopes overlap")
        scopes.append(relative)
    return tuple(scopes)


def _overlap(left: str, right: str) -> bool:
    a, b = _path_key(left), _path_key(right)
    return a[: len(b)] == b or b[: len(a)] == a


def _path_key(relative: str) -> tuple[str, ...]:
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in Path(relative).parts)


def _validate_internal(repository: Path, slug: str, manifest: dict) -> tuple[str, ...]:
    if set(manifest) != _INTERNAL_FIELDS:
        raise ValueError("Internal project has unknown or missing fields")
    if manifest["schema"] != _INTERNAL_SCHEMA:
        raise ValueError("Unsupported internal project schema")
    project_id = manifest["project_id"]
    if not isinstance(project_id, str) or IDENTIFIER.fullmatch(project_id) is None:
        raise ValueError("Invalid internal project identity")
    if _SLUG.fullmatch(slug) is None or manifest["slug"] != slug:
        raise ValueError("Internal project slug does not match its directory")
    label = manifest["display_name"]
    if (
        not isinstance(label, str)
        or not label.strip()
        or label != label.strip()
        or len(label) > 160
        or any(ord(character) < 32 for character in label)
    ):
        raise ValueError("Invalid internal project display name")
    directory = f".counterfoil/projects/{slug}"
    if manifest["method_file"] != f"{directory}/method.json":
        raise ValueError("Internal project method path must stay in its declaration directory")
    if manifest["guide_file"] != f"{directory}/METHOD.md":
        raise ValueError("Internal project guide path must stay in its declaration directory")
    for relative in (manifest["method_file"], manifest["guide_file"]):
        path = safe_path(repository, relative)
        if not path.is_file():
            raise ValueError("Internal project method file is missing")
    bindings = manifest["bindings"]
    if not isinstance(bindings, dict) or set(bindings) - {*FIELDS, "graph"}:
        raise ValueError("Unknown internal project owner binding")
    for binding in bindings.values():
        if (
            not isinstance(binding, dict)
            or set(binding) != {"kind", "path"}
            or not isinstance(binding["kind"], str)
            or binding["kind"] not in {"files", "sqlite"}
            or not isinstance(binding["path"], str)
        ):
            raise ValueError("Invalid internal project owner binding")
        safe_path(repository, binding["path"])
    packages = manifest["context_packages"]
    loadouts = manifest["loadouts"]
    default = manifest["default_loadout_id"]
    if not isinstance(packages, dict) or not isinstance(loadouts, dict):
        raise ValueError("Invalid internal project loadout declarations")
    if default is not None and (not isinstance(default, str) or default not in loadouts):
        raise ValueError("Invalid internal project default loadout")
    if loadouts and default is None:
        raise ValueError("Internal project default loadout is required")
    scopes = _scope(repository, manifest["content_scope"])
    from .loadouts import validate_loadout_declarations

    validate_loadout_declarations(repository, manifest, kind="internal", content_scope=scopes)
    return scopes


def _declared_project_refs(
    repository: Path, *, state_root: Path | None = None
) -> tuple[ProjectRef, ...]:
    """Validate all declarations without reading any project's private replica."""
    repository = _repository_root(repository)
    base = _state_root(repository, state_root)
    main = load_project(repository)
    main_id = main["project_id"]
    refs = [
        ProjectRef(
            repository=repository,
            project_id=main_id,
            kind="main",
            slug=None,
            declaration_path=safe_path(repository, ".counterfoil/project.json"),
            method_path=safe_path(repository, main["guide_file"]),
            content_scope=(),
            replica_id=None,
            private_state_root=base,
        )
    ]
    declarations = safe_path(repository, ".counterfoil/projects")
    if not declarations.exists():
        return tuple(refs)
    if not declarations.is_dir():
        raise ValueError("Internal projects path must be a directory")
    children = sorted(declarations.iterdir(), key=lambda path: path.name)
    if len(children) > _MAX_PROJECTS:
        raise ValueError("Too many internal projects")
    ids = {main_id}
    private_ids: set[str] = set()
    private_roots: list[Path] = []
    slugs = set()
    all_scopes: list[str] = []
    for child in children:
        if child.is_symlink():
            raise ValueError("Symlink internal project directory refused")
        if not child.is_dir():
            continue
        declaration = safe_path(repository, f".counterfoil/projects/{child.name}/project.json")
        if not declaration.exists():
            continue
        slug = child.name
        if slug.casefold() in slugs:
            raise ValueError("duplicate-project-slug")
        slugs.add(slug.casefold())
        manifest = _read_internal(declaration)
        scopes = _validate_internal(repository, slug, manifest)
        project_id = manifest["project_id"]
        if project_id in ids:
            raise ValueError("duplicate-project-id")
        ids.add(project_id)
        if project_id.casefold() in private_ids:
            raise ValueError("private-state-path-collision")
        if any(_overlap(scope, existing) for scope in scopes for existing in all_scopes):
            raise ValueError("Internal project content scopes overlap")
        all_scopes.extend(scopes)
        private_root = _private_root(repository, base, project_id, "internal")
        if private_root.exists() and any(
            previous.exists() and private_root.samefile(previous) for previous in private_roots
        ):
            raise ValueError("private-state-path-collision")
        private_ids.add(project_id.casefold())
        private_roots.append(private_root)
        refs.append(
            ProjectRef(
                repository=repository,
                project_id=project_id,
                kind="internal",
                slug=slug,
                declaration_path=declaration,
                method_path=safe_path(repository, manifest["guide_file"]),
                content_scope=scopes,
                replica_id=None,
                private_state_root=private_root,
            )
        )
    return tuple(refs)


def _main_ref_without_siblings(
    repository: Path, *, state_root: Path | None = None
) -> ProjectRef:
    repository = _repository_root(repository)
    base = _state_root(repository, state_root)
    manifest = load_project(repository)
    return ProjectRef(
        repository=repository,
        project_id=manifest["project_id"],
        kind="main",
        slug=None,
        declaration_path=safe_path(repository, ".counterfoil/project.json"),
        method_path=safe_path(repository, manifest["guide_file"]),
        content_scope=(),
        replica_id=None,
        private_state_root=base,
    )


def declared_internal_content_scopes(repository: Path) -> tuple[str, ...]:
    """Guard main sources with valid sibling scopes, ignoring invalid siblings."""
    repository = _repository_root(repository)
    declarations = safe_path(repository, ".counterfoil/projects")
    if not declarations.is_dir():
        return ()
    scopes: list[str] = []
    for child in sorted(declarations.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            continue
        declaration = child / "project.json"
        if not declaration.exists() or declaration.is_symlink():
            continue
        try:
            manifest = _read_internal(declaration)
            if manifest.get("schema") != _INTERNAL_SCHEMA:
                continue
            scopes.extend(_scope(repository, manifest.get("content_scope")))
        except (OSError, ValueError):
            # An invalid sibling is not an authority over main project entry.
            continue
    return tuple(scopes)


def _with_replica(ref: ProjectRef) -> ProjectRef:
    return replace(
        ref,
        replica_id=_replica_id(ref.repository, ref.private_state_root, ref.project_id),
    )


def list_project_refs(
    repository: Path, *, state_root: Path | None = None
) -> tuple[ProjectRef, ...]:
    """List the main and direct internal projects with their replica identities."""
    return tuple(
        _with_replica(ref) for ref in _declared_project_refs(repository, state_root=state_root)
    )


def resolve_project(
    repository: Path,
    project_id: str | None = None,
    *,
    state_root: Path | None = None,
) -> ProjectRef:
    """Resolve one explicit project ID; an omitted ID selects the main project."""
    refs = _declared_project_refs(repository, state_root=state_root)
    if project_id is None:
        return _with_replica(refs[0])
    if not isinstance(project_id, str) or IDENTIFIER.fullmatch(project_id) is None:
        raise ValueError("Invalid project identity")
    for ref in refs:
        if ref.project_id == project_id:
            return _with_replica(ref)
    raise ValueError("project-not-found")


def main_project_ref(repository: Path) -> ProjectRef:
    return _with_replica(_main_ref_without_siblings(repository))


def project_state_root(repository: Path, project_id: str) -> Path:
    """Return the selected internal project's checkout-local private state path."""
    ref = resolve_project(repository, project_id)
    if ref.kind != "internal":
        raise ValueError("Internal project identity required")
    return ref.private_state_root


def load_project_ref(ref: ProjectRef) -> dict:
    """Load only the selected declaration after rechecking its resolved identity."""
    if ref.kind == "main":
        selected = _with_replica(
            _main_ref_without_siblings(ref.repository, state_root=ref.private_state_root)
        )
        if selected != ref:
            raise ValueError("project-ref-stale")
        return load_project(selected.repository)
    base = (
        ref.private_state_root if ref.kind == "main" else ref.private_state_root.parent.parent
    )
    selected = resolve_project(ref.repository, ref.project_id, state_root=base)
    if selected != ref:
        raise ValueError("project-ref-stale")
    if selected.kind == "main":
        return load_project(selected.repository)
    manifest = _read_internal(selected.declaration_path)
    _validate_internal(selected.repository, selected.slug or "", manifest)
    return manifest
