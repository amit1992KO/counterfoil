"""Read-only, project-bound workstream capture with honest bounded coverage."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from .assessment_sources import (
    capture_admitted_path,
    identity,
    owner_manifest,
    owner_store,
    read_bytes,
)
from .observer import WS, _safe_path, _safe_text
from .owner_config import bounded_owner_file_heads, owner_path, same_scope_directory
from .project_scope import ProjectRef, _declared_project_refs, load_project_ref
from .workstream_adapters import AdaptedOwner, adapt_file, adapt_sqlite, direct_references

SCHEMA = "counterfoil-workstream-page-v1"
FILE_CEILING = 2048
RECORD_CEILING = 2048
MAX_CURSOR_BYTES = 4096
MAX_NATIVE_BYTES = 16 * 1024 * 1024


def _encoded(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


@dataclass(frozen=True)
class ProjectionScope:
    scope: Literal["work", "project"]
    work_ref: str | None = None
    work_session_id: str | None = None
    saved_session_id: str | None = None
    lane_ref: str | None = None
    worker_ref: str | None = None
    filters: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.scope not in {"work", "project"}:
            raise ValueError("Invalid projection scope")
        if self.scope == "work" and (
            not isinstance(self.work_ref, str)
            or not self.work_ref.startswith(("file:", "record:"))
            or len(self.work_ref) > 700
        ):
            raise ValueError("Work scope requires a bounded explicit work reference")
        if self.scope == "project" and self.work_ref is not None:
            raise ValueError("Project scope cannot carry a work reference")
        for value in (
            self.work_session_id,
            self.saved_session_id,
            self.lane_ref,
            self.worker_ref,
        ):
            if value is not None and (
                not isinstance(value, str) or not value or len(value) > 200
            ):
                raise ValueError("Invalid projection scope identity")
        if (
            not isinstance(self.filters, tuple)
            or any(
                not isinstance(value, str) or value not in {entry[0] for entry in WS}
                for value in self.filters
            )
            or len(self.filters) > 6
            or len(set(self.filters)) != len(self.filters)
        ):
            raise ValueError("Invalid projection filter")

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "filters": list(self.filters)}


@dataclass(frozen=True)
class ProjectionItem:
    id: str
    workstream: str
    type: str
    owner_ref: str
    source_pin: dict[str, Any]
    ownership: Literal["selected-work", "other-work", "project", "unknown"]
    relation: Literal[
        "root", "declared-dependency", "transitive-dependency", "shared", "unattributed"
    ]
    label: str
    summary: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Coverage:
    enumerated: int
    eligible: int
    returned: int
    omitted_by_reason: dict[str, int]
    has_more: bool
    total_known: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkstreamPage:
    project_id: str
    replica_id: str | None
    method_revision: int | None
    method_digest: str
    capture_id: str
    membership_digest: str
    scope: ProjectionScope
    workstreams: tuple[dict[str, Any], ...]
    shared_context: tuple[ProjectionItem, ...]
    unattributed: tuple[dict[str, Any], ...]
    coverage: dict[str, Any]
    source_pins: tuple[dict[str, Any], ...]
    next_cursor: str | None
    complete: bool
    limits: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "project_id": self.project_id,
            "replica_id": self.replica_id,
            "method_revision": self.method_revision,
            "method_digest": self.method_digest,
            "capture_id": self.capture_id,
            "membership_digest": self.membership_digest,
            "scope": self.scope.as_dict(),
            "workstreams": list(self.workstreams),
            "shared_context": [item.as_dict() for item in self.shared_context],
            "unattributed": list(self.unattributed),
            "coverage": self.coverage,
            "source_pins": list(self.source_pins),
            "next_cursor": self.next_cursor,
            "complete": self.complete,
            "limits": list(self.limits),
        }


class CursorCodec:
    """Opaque HMAC cursor; the key belongs to the authenticated local server."""

    def __init__(self, integrity_key: bytes):
        if not isinstance(integrity_key, bytes) or len(integrity_key) < 16:
            raise ValueError("Cursor integrity key must contain at least 16 bytes")
        self._key = integrity_key

    def encode(self, payload: dict[str, Any]) -> str:
        raw = _encoded(payload)
        if len(raw) > MAX_CURSOR_BYTES - 100:
            raise ValueError("Cursor payload exceeds bound")
        mac = hmac.new(self._key, raw, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(raw + mac).rstrip(b"=").decode("ascii")

    def decode(self, cursor: str) -> dict[str, Any]:
        if not isinstance(cursor, str) or not cursor or len(cursor) > MAX_CURSOR_BYTES:
            raise ValueError("invalid-cursor")
        try:
            raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            body, mac = raw[:-32], raw[-32:]
            if len(raw) <= 32 or not hmac.compare_digest(
                hmac.new(self._key, body, hashlib.sha256).digest(), mac
            ):
                raise ValueError("invalid-cursor")
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError("invalid-cursor")
            return payload
        except (ValueError, UnicodeError, binascii.Error):
            raise ValueError("invalid-cursor") from None


def _scope_key(ref: ProjectRef, scope: ProjectionScope, limit: int) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "repository": str(ref.repository),
        "project_id": ref.project_id,
        "replica_id": ref.replica_id,
        "scope": scope.as_dict(),
        "limit": limit,
    }


def _source_capture(
    ref: ProjectRef, sources: list[dict], scope: ProjectionScope
) -> tuple[list[dict], list[dict], dict[str, int]]:
    if not isinstance(sources, list) or len(sources) > 24:
        raise ValueError("Native source list exceeds bound")
    pins: list[dict] = []
    unattributed: list[dict] = []
    omissions: dict[str, int] = defaultdict(int)
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("Invalid native source")
        project_id = source.get("project_id")
        if project_id is not None and project_id != ref.project_id:
            raise ValueError("source-project-mismatch")
        if source.get("project") not in {None, str(ref.repository)}:
            raise ValueError("source-project-mismatch")
        if source.get("replica_id") not in {None, ref.replica_id}:
            raise ValueError("source-project-mismatch")
        associated = (
            project_id == ref.project_id
            and source.get("project") == str(ref.repository)
            and source.get("replica_id") == ref.replica_id
            and isinstance(source.get("work_ref"), str)
            and (scope.scope == "project" or source.get("work_ref") == scope.work_ref)
        )
        if not associated:
            if (
                project_id == ref.project_id
                and scope.scope == "work"
                and isinstance(source.get("work_ref"), str)
                and source["work_ref"] != scope.work_ref
            ):
                omissions["other-work-source"] += 1
            else:
                omissions["unattributed-source"] += 1
                unattributed.append(
                    {"status": "unattributed", "provider": source.get("provider")}
                )
            continue
        path_value = source.get("path")
        if source.get("provider") not in {"claude", "codex"} or not isinstance(path_value, str):
            omissions["unsupported-native-source"] += 1
            continue
        path = Path(path_value)
        if not path.is_absolute() or not _safe_path(path) or not path.is_file():
            omissions["unavailable-native-source"] += 1
            continue
        with path.open("rb") as stream:
            raw = stream.read(MAX_NATIVE_BYTES + 1)
        if len(raw) > MAX_NATIVE_BYTES:
            omissions["native-source-byte-cap"] += 1
            continue
        pins.append(
            {
                "kind": "native",
                "provider": source["provider"],
                "path": _safe_text(path_value, 700),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "work_ref": source.get("work_ref"),
                "launch_id": source.get("launch_id"),
            }
        )
    return pins, unattributed, dict(omissions)


def _excluded_scopes(ref: ProjectRef) -> tuple[str, ...]:
    if ref.kind == "internal" or not (ref.repository / ".git").exists():
        return ()
    return tuple(
        scope
        for project in _declared_project_refs(ref.repository)
        if project.kind == "internal"
        for scope in project.content_scope
    )


def _file_owner_roots(manifest: dict) -> dict[str, frozenset[str]]:
    roots: dict[str, set[str]] = defaultdict(set)
    for kind, binding in manifest["bindings"].items():
        if kind != "graph" and binding["kind"] == "files":
            roots[binding["path"]].add(kind)
    for relative in manifest.get("observation", {}).get("records", []):
        roots[relative].update(kind for kind in manifest["bindings"] if kind != "graph")
    return {root: frozenset(kinds) for root, kinds in roots.items()}


def _under_root(relative: str, root: str) -> bool:
    return relative == root or relative.startswith(root.rstrip("/") + "/")


def _file_capture(
    ref: ProjectRef,
    manifest: dict,
    selected_root: str | None,
) -> tuple[list[AdaptedOwner], list[dict], dict[str, int], bool, list[dict]]:
    roots = _file_owner_roots(manifest)
    excluded = _excluded_scopes(ref)
    for root in roots:
        capture_admitted_path(ref, root, excluded_scopes=excluded) if Path(
            root
        ).suffix else owner_path(ref.repository, root)
        if ref.kind == "internal" and not any(
            same_scope_directory(ref.repository, root, scope) for scope in ref.content_scope
        ):
            raise ValueError("File owner is outside selected project content scope")
    omissions: dict[str, int] = defaultdict(int)
    try:
        heads, overflow = (
            bounded_owner_file_heads(
                ref.repository, list(roots), excluded=excluded, ceiling=FILE_CEILING
            )
            if roots
            else ([], False)
        )
    except (OSError, ValueError):
        heads, overflow = [], False
        omissions["owner-unavailable"] += 1
    if overflow:
        omissions["owner-enumeration-cap"] += 1
    head_by_path = {head["path"]: head for head in heads}
    if selected_root and selected_root.startswith("file:"):
        relative = selected_root[5:].split("#", 1)[0]
        work_binding = manifest["bindings"]["work"]
        if work_binding["kind"] != "files" or not _under_root(relative, work_binding["path"]):
            raise ValueError("Selected work is outside its declared owner")
        if relative not in head_by_path:
            raw = read_bytes(capture_admitted_path(ref, relative, excluded_scopes=excluded))
            head_by_path[relative] = {
                "path": relative,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            }
    adapted: list[AdaptedOwner] = []
    pins: list[dict] = []
    for relative, head in sorted(head_by_path.items()):
        if head["sha256"] is None:
            omissions[head.get("reason", "owner-byte-cap")] += 1
            continue
        try:
            raw = read_bytes(capture_admitted_path(ref, relative, excluded_scopes=excluded))
        except (OSError, ValueError):
            omissions["owner-unavailable"] += 1
            continue
        if hashlib.sha256(raw).hexdigest() != head["sha256"]:
            raise ValueError("stale-capture: owner bytes changed during capture")
        pin = {"kind": "file", **head}
        pins.append(pin)
        allowed = frozenset(
            kind
            for root, kinds in roots.items()
            if _under_root(relative, root)
            for kind in kinds
        )
        rows, gaps = adapt_file(
            relative,
            raw,
            pin,
            selected_root=selected_root,
            allowed_kinds=allowed,
            project_id=ref.project_id,
        )
        adapted.extend(rows)
        for gap in gaps:
            omissions[gap] += 1
    return (
        adapted,
        pins,
        dict(omissions),
        overflow,
        sorted(head_by_path.values(), key=lambda h: h["path"]),
    )


def _sqlite_capture(
    ref: ProjectRef, manifest: dict, selected_root: str | None
) -> tuple[list[AdaptedOwner], list[dict], dict[str, int], bool, list[dict]]:
    sqlite_kinds = {
        kind
        for kind, binding in manifest["bindings"].items()
        if kind != "graph" and binding["kind"] == "sqlite"
    }
    if not sqlite_kinds:
        return [], [], {}, False, []
    store = owner_store(ref)
    if not store.path.exists():
        return [], [], {"owner-unavailable": 1}, False, []
    priority_ids = (
        (selected_root[7:],) if selected_root and selected_root.startswith("record:") else ()
    )
    rows, overflow = store.bounded_record_heads(
        ceiling=RECORD_CEILING, priority_ids=priority_ids
    )
    adapted: list[AdaptedOwner] = []
    pins: list[dict] = []
    omissions: dict[str, int] = defaultdict(int)
    if overflow:
        omissions["owner-enumeration-cap"] += 1
    heads = []
    for row in rows:
        head = {
            "id": row["id"],
            "revision": row["revision"],
            "kind": row["kind"],
            "sha256": row["sha256"],
        }
        heads.append(head)
        if row["kind"] not in sqlite_kinds:
            continue
        if row["sha256"] is None:
            omissions["owner-byte-cap"] += 1
            continue
        pin = {"kind": "record", **head}
        pins.append(pin)
        item = adapt_sqlite(row, pin)
        if item:
            adapted.append(item)
        else:
            omissions["unsupported-owner-format"] += 1
    return adapted, pins, dict(omissions), overflow, sorted(heads, key=lambda head: head["id"])


def _directly_declared(owner_ref: str, direct: set[str]) -> bool:
    return owner_ref in direct or (
        owner_ref.startswith("file:")
        and "#" in owner_ref
        and owner_ref.split("#", 1)[0] in direct
    )


def _relation(
    owner: AdaptedOwner, scope: ProjectionScope, direct: set[str]
) -> tuple[str, str] | None:
    work_ref = scope.work_ref
    declared = owner.body.get("work_ref")
    if scope.scope == "project":
        if isinstance(declared, str):
            return (
                "other-work",
                "root" if owner.owner_ref == declared else "transitive-dependency",
            )
        return "project", "shared" if owner.body.get("shared") is True else "unattributed"
    if owner.owner_ref == work_ref:
        return "selected-work", "root"
    if _directly_declared(owner.owner_ref, direct):
        if (isinstance(declared, str) and declared != work_ref) or owner.kind == "work":
            return "other-work", "declared-dependency"
        if declared == work_ref:
            return "selected-work", "declared-dependency"
        if owner.body.get("shared") is True:
            return "project", "declared-dependency"
        return "unknown", "declared-dependency"
    if isinstance(declared, str) and declared != work_ref:
        return None
    if declared == work_ref:
        return "selected-work", "transitive-dependency"
    if (
        work_ref
        and work_ref.startswith("record:")
        and owner.body.get("work_id") == work_ref[7:]
    ):
        return "selected-work", "transitive-dependency"
    return None


def _item(
    owner: AdaptedOwner,
    *,
    suffix: str,
    workstream: str,
    type_: str,
    ownership: str,
    relation: str,
    label: str,
    summary: str,
) -> ProjectionItem:
    stable = _digest((owner.owner_ref, owner.source_pin, suffix, workstream))[:24]
    return ProjectionItem(
        id=stable,
        workstream=workstream,
        type=type_,
        owner_ref=owner.owner_ref,
        source_pin=owner.source_pin,
        ownership=ownership,
        relation=relation,
        label=_safe_text(label, 500),
        summary=_safe_text(summary, 1000),
    )


def _owner_items(
    owner: AdaptedOwner, scope: ProjectionScope, direct: set[str]
) -> list[ProjectionItem]:
    assigned = _relation(owner, scope, direct)
    if assigned is None:
        return []
    ownership, relation = assigned
    result = [
        _item(
            owner,
            suffix="owner",
            workstream=owner.workstream,
            type_=owner.kind,
            ownership=ownership,
            relation=relation,
            label=owner.label,
            summary=owner.summary,
        )
    ]
    if owner.kind != "work":
        return result
    for field, ws, type_ in (
        ("evidence", "WS00", "declared-evidence"),
        ("claims", "WS00", "declared-claim"),
        ("open_questions", "WS02", "open-question"),
    ):
        values = owner.body.get(field, [])
        if not isinstance(values, list):
            continue
        for index, value in enumerate(values[:100]):
            summary = _safe_text(value, 500)
            result.append(
                _item(
                    owner,
                    suffix=f"{field}:{index}",
                    workstream=ws,
                    type_=type_,
                    ownership=ownership,
                    relation=relation,
                    label=f"{type_.replace('-', ' ').title()} {index + 1}",
                    summary=summary,
                )
            )
    return result


def _ordered_items(
    items: list[ProjectionItem], root: str | None, direct: set[str]
) -> list[ProjectionItem]:
    priority = sorted(
        (
            item
            for item in items
            if item.owner_ref == root or _directly_declared(item.owner_ref, direct)
        ),
        key=lambda item: (
            0 if item.owner_ref == root else 1,
            item.owner_ref,
            item.workstream,
            item.id,
        ),
    )
    groups: dict[tuple[str, str, str], deque[ProjectionItem]] = defaultdict(deque)
    for item in sorted(items, key=lambda item: (item.owner_ref, item.id)):
        if item.owner_ref == root or _directly_declared(item.owner_ref, direct):
            continue
        owner_group = item.source_pin.get("kind", "unknown")
        if owner_group == "file":
            owner_group = str(Path(item.source_pin["path"]).parent)
        groups[(item.workstream, str(owner_group), item.type)].append(item)
    remaining: list[ProjectionItem] = []
    while any(groups.values()):
        for key in sorted(groups):
            if groups[key]:
                remaining.append(groups[key].popleft())
    return priority + remaining


def project_workstreams(
    project_ref: ProjectRef,
    sources: list[dict],
    scope: ProjectionScope,
    *,
    cursor_codec: CursorCodec,
    cursor: str | None = None,
    limit: int = 60,
) -> dict[str, Any]:
    """Capture a scoped page without writing owner records or changing selection."""
    if not isinstance(project_ref, ProjectRef):
        raise ValueError("ProjectRef required")
    load_project_ref(project_ref)
    if (
        not isinstance(scope, ProjectionScope)
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise ValueError("Invalid projection request")
    if not isinstance(cursor_codec, CursorCodec):
        raise ValueError("CursorCodec required")
    context = identity(project_ref)
    manifest = owner_manifest(project_ref)
    source_pins, unattributed, source_omissions = _source_capture(project_ref, sources, scope)
    file_owners, file_pins, file_omissions, file_overflow, file_heads = _file_capture(
        project_ref, manifest, scope.work_ref
    )
    db_owners, db_pins, db_omissions, db_overflow, db_heads = _sqlite_capture(
        project_ref, manifest, scope.work_ref
    )
    owners = file_owners + db_owners
    selected = next(
        (
            owner
            for owner in owners
            if owner.owner_ref == scope.work_ref and owner.kind == "work"
        ),
        None,
    )
    if scope.scope == "work" and selected is None:
        raise ValueError("Selected work owner is unavailable or unsupported")
    direct = set(direct_references(selected)) if selected else set()
    omissions: dict[str, int] = defaultdict(int)
    for group in (source_omissions, file_omissions, db_omissions):
        for reason, amount in group.items():
            omissions[reason] += amount
    extra_record_ids: list[str] = []
    for reference in sorted(direct):
        if not reference.startswith("record:") or any(
            owner.owner_ref == reference for owner in owners
        ):
            continue
        row = owner_store(project_ref).record_head(reference[7:])
        if row is None or row["sha256"] is None:
            omissions["declared-dependency-unavailable"] += 1
            continue
        binding = manifest["bindings"].get(row["kind"], {})
        if binding.get("kind") != "sqlite":
            omissions["declared-dependency-unavailable"] += 1
            continue
        head = {
            "id": row["id"],
            "revision": row["revision"],
            "kind": row["kind"],
            "sha256": row["sha256"],
        }
        pin = {"kind": "record", **head}
        adapted = adapt_sqlite(row, pin)
        if adapted is None:
            omissions["unsupported-owner-format"] += 1
            continue
        extra_record_ids.append(row["id"])
        db_heads.append(head)
        db_pins.append(pin)
        owners.append(adapted)
    db_heads.sort(key=lambda head: head["id"])
    # A directly declared source beyond the enumeration ceiling still uses its
    # declared owner's typed schema. Outside a typed root it remains byte evidence.
    for reference in sorted(direct):
        if any(owner.owner_ref == reference for owner in owners):
            continue
        if not reference.startswith("file:"):
            omissions["declared-dependency-unavailable"] += 1
            continue
        relative = reference[5:].split("#", 1)[0]
        try:
            raw = read_bytes(
                capture_admitted_path(
                    project_ref, relative, excluded_scopes=_excluded_scopes(project_ref)
                )
            )
        except (OSError, ValueError):
            omissions["declared-dependency-unavailable"] += 1
            continue
        pin = {
            "kind": "file",
            "path": relative,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        }
        if pin not in file_pins:
            file_pins.append(pin)
        allowed = frozenset(
            kind
            for root, kinds in _file_owner_roots(manifest).items()
            if _under_root(relative, root)
            for kind in kinds
        )
        typed, gaps = adapt_file(
            relative,
            raw,
            pin,
            selected_root=reference if "#" in reference else None,
            allowed_kinds=allowed,
            project_id=project_ref.project_id,
        )
        if "#" in reference:
            typed = [owner for owner in typed if owner.owner_ref == reference]
            if not typed:
                omissions["invalid-direct-ref"] += 1
                continue
        if typed:
            known_refs = {owner.owner_ref for owner in owners}
            owners.extend(owner for owner in typed if owner.owner_ref not in known_refs)
            continue
        for gap in gaps:
            omissions[gap] += 1
        owners.append(
            AdaptedOwner(
                "evidence",
                reference,
                {"source": relative},
                pin,
                "Evidence source: " + _safe_text(relative, 300),
                _safe_text(relative, 300),
            )
        )
    outside_by_ws: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    if scope.scope == "work":
        for owner in owners:
            if _relation(owner, scope, direct) is not None:
                continue
            reason = (
                "other-work-owner"
                if owner.kind == "work" or isinstance(owner.body.get("work_ref"), str)
                else "unattributed-owner"
            )
            omissions[reason] += 1
            outside_by_ws[owner.workstream][reason] += 1
    enumerated_items = list(
        {
            item.id: item for owner in owners for item in _owner_items(owner, scope, direct)
        }.values()
    )
    all_items = [
        item
        for item in enumerated_items
        if not scope.filters or item.workstream in scope.filters
    ]
    if scope.filters:
        omissions["filter-excluded"] += len(enumerated_items) - len(all_items)
    # Native log association is observed provenance only; no log content is
    # promoted into typed owner evidence or assessment findings.
    shared: list[ProjectionItem] = []
    for relative in manifest.get("context", []):
        try:
            raw = read_bytes(
                capture_admitted_path(
                    project_ref, relative, excluded_scopes=_excluded_scopes(project_ref)
                ),
                limit=16_000,
            )
        except (OSError, ValueError):
            omissions["shared-context-unavailable"] += 1
            continue
        pin = {
            "kind": "file",
            "path": relative,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        }
        file_pins.append(pin)
        owner = AdaptedOwner(
            "evidence",
            "file:" + relative,
            {"source": relative},
            pin,
            "Shared context: " + _safe_text(relative, 300),
            _safe_text(relative, 300),
        )
        shared.append(
            _item(
                owner,
                suffix="shared",
                workstream="WS00",
                type_="context",
                ownership="project",
                relation="shared",
                label=owner.label,
                summary=owner.summary,
            )
        )
    membership = _digest(
        {
            "files": file_heads,
            "records": db_heads,
            "file_partial": file_overflow,
            "record_partial": db_overflow,
        }
    )
    pins = sorted(file_pins + db_pins + source_pins, key=lambda p: _encoded(p))
    capture_id = _digest(
        {
            "key": _scope_key(project_ref, scope, limit),
            "membership": membership,
            "pins": pins,
            "method_digest": context["method_digest"],
            "method_revision": context["method_revision"],
        }
    )
    ordered = _ordered_items(all_items, scope.work_ref, direct)
    request_key = _scope_key(project_ref, scope, limit)
    position = 0
    if cursor is not None:
        payload = cursor_codec.decode(cursor)
        if payload.get("key") != request_key or type(payload.get("position")) is not int:
            raise ValueError("invalid-cursor")
        if payload.get("capture_id") != capture_id:
            raise ValueError("stale-cursor")
        position = payload["position"]
        if not 0 < position < len(ordered) or ordered[position - 1].id != payload.get(
            "last_id"
        ):
            raise ValueError("invalid-cursor")
    selected_page = ordered[position : position + limit]
    next_position = position + len(selected_page)
    next_cursor = (
        cursor_codec.encode(
            {
                "key": request_key,
                "capture_id": capture_id,
                "position": next_position,
                "last_id": selected_page[-1].id,
            }
        )
        if next_position < len(ordered)
        else None
    )
    streams = []
    known = not (
        file_overflow
        or db_overflow
        or any(
            amount
            and reason
            not in {
                "filter-excluded",
                "other-work-source",
                "unattributed-source",
                "other-work-owner",
                "unattributed-owner",
            }
            for reason, amount in omissions.items()
        )
    )
    for ws, name, summary in WS:
        enumerated = sum(item.workstream == ws for item in enumerated_items) + sum(
            outside_by_ws[ws].values()
        )
        eligible = sum(item.workstream == ws for item in ordered)
        returned = [item.as_dict() for item in selected_page if item.workstream == ws]
        unseen = eligible - sum(item.workstream == ws for item in ordered[:next_position])
        stream_omissions = {}
        stream_omissions.update(outside_by_ws[ws])
        filtered = sum(item.workstream == ws for item in enumerated_items) - eligible
        if filtered:
            stream_omissions["filter-excluded"] = filtered
        if unseen:
            stream_omissions["page-not-returned"] = unseen
        coverage = Coverage(
            enumerated=enumerated,
            eligible=eligible,
            returned=len(returned),
            omitted_by_reason=stream_omissions,
            has_more=unseen > 0,
            total_known=known,
        )
        streams.append(
            {
                "id": ws,
                "name": name,
                "summary": summary,
                "items": returned,
                "coverage": coverage.as_dict(),
                "empty_label": "No scoped evidence captured" if not returned else None,
            }
        )
    # Recheck owner identities and bytes before publishing; a concurrent edit is
    # reported as stale instead of mixing rows from different moments.
    again: list[dict] = []
    if _file_owner_roots(manifest):
        again, again_partial = bounded_owner_file_heads(
            project_ref.repository,
            list(_file_owner_roots(manifest)),
            excluded=_excluded_scopes(project_ref),
            ceiling=FILE_CEILING,
        )
        original_heads = {head["path"]: head for head in file_heads}
        current_heads = {head["path"]: head for head in again}
        selected_path = (
            scope.work_ref[5:].split("#", 1)[0]
            if scope.work_ref and scope.work_ref.startswith("file:")
            else None
        )
        if (
            again_partial != file_overflow
            or any(original_heads.get(path) != head for path, head in current_heads.items())
            or any(
                path not in current_heads and path != selected_path for path in original_heads
            )
        ):
            raise ValueError("stale-capture: owner membership changed")
    enumerated_paths = {head["path"] for head in again}
    for pin in file_pins:
        if pin["path"] in enumerated_paths:
            continue
        try:
            raw = read_bytes(
                capture_admitted_path(
                    project_ref, pin["path"], excluded_scopes=_excluded_scopes(project_ref)
                )
            )
        except (OSError, ValueError) as exc:
            raise ValueError("stale-capture: directly pinned file is unavailable") from exc
        if hashlib.sha256(raw).hexdigest() != pin["sha256"]:
            raise ValueError("stale-capture: directly pinned file bytes changed")
    if any(binding["kind"] == "sqlite" for binding in manifest["bindings"].values()):
        priority_ids = (
            (scope.work_ref[7:],)
            if scope.work_ref and scope.work_ref.startswith("record:")
            else ()
        )
        again_rows, again_partial = owner_store(project_ref).bounded_record_heads(
            ceiling=RECORD_CEILING, priority_ids=priority_ids
        )
        again_heads = [
            {
                "id": row["id"],
                "revision": row["revision"],
                "kind": row["kind"],
                "sha256": row["sha256"],
            }
            for row in again_rows
        ]
        for record_id in extra_record_ids:
            row = owner_store(project_ref).record_head(record_id)
            if row is None:
                raise ValueError("stale-capture: direct record deleted")
            again_heads.append(
                {
                    "id": row["id"],
                    "revision": row["revision"],
                    "kind": row["kind"],
                    "sha256": row["sha256"],
                }
            )
        again_heads.sort(key=lambda head: head["id"])
        if again_heads != db_heads or again_partial != db_overflow:
            raise ValueError("stale-capture: record membership changed")
    current_native, _, _ = _source_capture(project_ref, sources, scope)
    if current_native != source_pins:
        raise ValueError("stale-capture: native source bytes changed")
    if owner_manifest(project_ref) != manifest or identity(project_ref) != context:
        raise ValueError("stale-capture: project method or owner declaration changed")
    return WorkstreamPage(
        project_id=project_ref.project_id,
        replica_id=project_ref.replica_id,
        method_revision=context["method_revision"],
        method_digest=context["method_digest"],
        capture_id=capture_id,
        membership_digest=membership,
        scope=scope,
        workstreams=tuple(streams),
        shared_context=tuple(shared),
        unattributed=tuple(unattributed),
        coverage={
            "status": "partial" if not known else "complete",
            "enumerated": len(file_heads) + len(db_heads),
            "eligible": len(ordered),
            "returned": len(selected_page),
            "omitted_by_reason": dict(sorted(omissions.items())),
            "file_membership_partial": file_overflow,
            "record_membership_partial": db_overflow,
            "total_known": known,
        },
        source_pins=tuple(pins),
        next_cursor=next_cursor,
        complete=next_cursor is None,
        limits=(
            f"Bounded capture: {FILE_CEILING} files and {RECORD_CEILING} record heads; "
            "totals unknown after a ceiling.",
            "Items are owner assertions and source pins, not semantic acceptance.",
        ),
    ).as_dict()
