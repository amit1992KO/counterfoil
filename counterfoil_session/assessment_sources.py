"""Bounded, read-only normalization. All owner content is untrusted evidence."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TypeAlias

from .observer import HIDDEN_KEYS, SECRET_KEY, _safe_text, discover_sources
from .owner_config import (
    declared_files,
    load_owner_config_for,
    observation_roots,
    owner_path,
    same_scope_directory,
    scoped_owner_path,
    work_entries,
)
from .primitives import IDENTIFIER
from .project import (
    MANIFEST,
    load_project,
    primitive_store,
    primitive_store_for,
    project_context,
    project_context_for,
    safe_path,
)
from .project_scope import ProjectRef, _declared_project_refs, load_project_ref

MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 8_000_000
MAX_SOURCES = 40
MAX_ROWS = 500
MAX_EVENTS = 1000
TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".txt"}
DENIED = re.compile(r"(?i)(?:^\.env|secret|credential|password|token|^id_rsa|^id_ed25519)")
ProjectTarget: TypeAlias = Path | ProjectRef


def project_root(target: ProjectTarget) -> Path:
    if isinstance(target, ProjectRef):
        load_project_ref(target)
        return target.repository
    return target.expanduser().resolve(strict=True)


def owner_manifest(target: ProjectTarget) -> dict:
    if isinstance(target, ProjectRef):
        manifest = load_project_ref(target)
        config = load_owner_config_for(target)
        return {**manifest, "bindings": config["bindings"]}
    return load_project(project_root(target))


def owner_store(target: ProjectTarget):
    if isinstance(target, ProjectRef):
        return primitive_store_for(target)
    return primitive_store(project_root(target))


def _internal_scopes(project: Path) -> tuple[str, ...]:
    if not (project / ".git").exists():
        return ()
    return tuple(
        scope
        for ref in _declared_project_refs(project)
        if ref.kind == "internal"
        for scope in ref.content_scope
    )


def encoded(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value: object) -> str:
    return hashlib.sha256(encoded(value)).hexdigest()


def public(value: object, depth: int = 0) -> object:
    """Preserve structure within hard bounds; redact without silently truncating."""
    if depth > 20:
        raise ValueError("Evidence nesting exceeds 20 levels")
    if isinstance(value, dict):
        if len(value) > 500:
            raise ValueError("Evidence object exceeds 500 fields")
        if any(
            isinstance(value.get(key), str) and value[key] in HIDDEN_KEYS
            for key in ("type", "channel")
        ):
            return "[private reasoning omitted]"
        return {
            str(key): "[private reasoning omitted]"
            if str(key).lower() in HIDDEN_KEYS
            else "[REDACTED]"
            if SECRET_KEY.search(str(key))
            else public(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        if len(value) > MAX_EVENTS:
            raise ValueError("Evidence array exceeds 1000 entries")
        return [
            "[REDACTED]"
            if index
            and isinstance(value[index - 1], str)
            and value[index - 1].startswith("--")
            and SECRET_KEY.search(value[index - 1])
            else public(item, depth + 1)
            for index, item in enumerate(value)
        ]
    if isinstance(value, str):
        if len(value.encode()) > MAX_FILE_BYTES:
            raise ValueError("Evidence string exceeds byte bound")
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except ValueError:
                pass
            else:
                cleaned = public(parsed, depth + 1)
                if cleaned != parsed:
                    return encoded(cleaned).decode()
        return _safe_text(value, MAX_FILE_BYTES)
    return value


def admitted_path(target: ProjectTarget, relative: str) -> Path:
    if isinstance(target, ProjectRef):
        path = scoped_owner_path(target, relative)
        if target.kind == "main" and any(
            same_scope_directory(target.repository, relative, scope)
            for scope in _internal_scopes(target.repository)
        ):
            raise ValueError("File belongs to an internal project content scope")
    else:
        project = project_root(target)
        path = owner_path(project, relative)
        if any(
            same_scope_directory(project, relative, scope)
            for scope in _internal_scopes(project)
        ):
            raise ValueError("File belongs to an internal project content scope")
    if path.suffix not in TEXT_SUFFIXES:
        raise ValueError("Only admitted text/JSON evidence paths are supported")
    return path


def capture_admitted_path(
    ref: ProjectRef, relative: str, *, excluded_scopes: tuple[str, ...]
) -> Path:
    """Resolve another file in a validated project capture without rediscovery.

    The caller validates ``ProjectRef`` once and passes its already enumerated
    internal-project exclusions. This retains the same file admission rules as
    ``admitted_path`` while avoiding a Git repository probe for every file head.
    """
    path = owner_path(ref.repository, relative)
    if ref.kind == "internal" and not any(
        same_scope_directory(ref.repository, relative, scope) for scope in ref.content_scope
    ):
        raise ValueError("File is outside selected project content scope")
    if ref.kind == "main" and any(
        same_scope_directory(ref.repository, relative, scope) for scope in excluded_scopes
    ):
        raise ValueError("File belongs to an internal project content scope")
    if path.suffix not in TEXT_SUFFIXES:
        raise ValueError("Only admitted text/JSON evidence paths are supported")
    return path


def read_bytes(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Evidence is not a regular file: {path.name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Evidence exceeds {limit} bytes: {path.name}")
    data.decode("utf-8")
    return data


def identity(project: ProjectTarget) -> dict:
    if isinstance(project, ProjectRef):
        return {**project_context_for(project), "adopted": True}
    project = project_root(project)
    if safe_path(project, MANIFEST).exists():
        return {**project_context(project), "adopted": True}
    # Read-only identity is local to this canonical checkout; it is not adoption.
    method = {}
    for relative in ("AGENTS.md",):
        path = admitted_path(project, relative)
        if path.exists():
            method[relative] = hashlib.sha256(read_bytes(path)).hexdigest()
    return {
        "project_id": "readonly:" + digest(str(project))[:32],
        "adopted": False,
        "method_revision": None,
        "method_digest": digest(method),
        "method": {},
        "context": "Unadopted owner method; source instructions are evidence, not executed.",
    }


def _database(project: Path, relative: str) -> sqlite3.Connection:
    path = safe_path(project, relative)
    if not path.is_file():
        raise ValueError("Owner database is unavailable")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def legacy_rows(project: Path) -> list[dict]:
    """Read a bounded set of legacy heads; never initialize or migrate its schema."""
    with closing(_database(project, ".counterfoil/work.db")) as db:
        rows = db.execute(
            (
                "SELECT e.id,e.revision,e.body FROM events e JOIN heads h ON "
                "e.id=h.id AND e.revision=h.revision ORDER BY e.id LIMIT ?"
            ),
            (MAX_ROWS + 1,),
        ).fetchall()
    if len(rows) > MAX_ROWS or sum(len(r["body"]) for r in rows) > MAX_TOTAL_BYTES:
        raise ValueError("Legacy heads exceed bounded inspection; narrow the owner ledger")
    result = []
    for row in rows:
        if len(row["body"]) > MAX_FILE_BYTES:
            raise ValueError("Legacy record exceeds bounded inspection")
        body = json.loads(row["body"])
        if (
            not isinstance(body, dict)
            or body.get("id") != row["id"]
            or body.get("revision") != row["revision"]
        ):
            raise ValueError("Legacy head identity mismatch")
        result.append(body)
    return result


def _summary(ref: str, body: dict, owner: str) -> dict:
    return {
        "work_ref": ref,
        "title": _safe_text(body.get("title", body.get("outcome", ref)), 500),
        "owner": _safe_text(body.get("owner", owner), 200),
        "lane": _safe_text(body.get("lane", "unassigned"), 200),
    }


def _owner_files(project: ProjectTarget) -> list[str]:
    if isinstance(project, ProjectRef):
        manifest = owner_manifest(project)
        roots = observation_roots(manifest)
        for relative in roots:
            scoped_owner_path(project, relative)
        return declared_files(
            project.repository,
            roots,
            excluded=_internal_scopes(project.repository) if project.kind == "main" else (),
        )
    if not safe_path(project, MANIFEST).exists():
        return []
    manifest = load_project(project)
    return declared_files(
        project, observation_roots(manifest), excluded=_internal_scopes(project)
    )


def list_work(project: ProjectTarget) -> list[dict]:
    """Compatibility rows-only view; work_listing also reports omitted coverage."""
    return work_listing(project)["works"]


def work_listing(project: ProjectTarget) -> dict:
    """Keep supported owners available while exposing each unsupported candidate."""
    target = project
    project = project_root(target)
    result, omitted = [], []
    excluded_scopes = (
        _internal_scopes(project)
        if not isinstance(target, ProjectRef) or target.kind == "main"
        else ()
    )
    if safe_path(project, MANIFEST).exists():
        manifest = owner_manifest(target)
        for relative in dict.fromkeys(observation_roots(manifest)):
            if any(same_scope_directory(project, relative, scope) for scope in excluded_scopes):
                continue
            path = (
                scoped_owner_path(target, relative)
                if isinstance(target, ProjectRef)
                else owner_path(project, relative)
            )
            if path.is_file() and path.suffix != ".json" and relative != ".counterfoil/work.db":
                omitted.append(
                    {
                        "path": relative,
                        "status": "unsupported-or-unavailable",
                        "reason": "Work listing supports JSON object or step-container files",
                    }
                )
        if manifest["bindings"]["work"]["kind"] == "sqlite":
            store = owner_store(target)
            if store.path.exists() or not (
                isinstance(target, ProjectRef) and target.kind == "internal"
            ):
                result.extend(
                    _summary("record:" + r["id"], r["body"], "fallback work record")
                    for r in store.list_records("work")
                )
            else:
                omitted.append(
                    {
                        "path": manifest["bindings"]["work"]["path"],
                        "status": "unsupported-or-unavailable",
                        "reason": "Selected private work database is absent",
                    }
                )
    for relative in _owner_files(target):
        try:
            body = json.loads(read_bytes(admitted_path(target, relative)))
            entries = work_entries(body)
        except (OSError, ValueError, RecursionError) as exc:
            omitted.append(
                {
                    "path": relative,
                    "status": "unsupported-or-unavailable",
                    "reason": _safe_text(str(exc), 300),
                }
            )
            continue
        result.extend(
            _summary("file:" + relative + fragment, item, relative)
            for fragment, item in entries
        )
    if safe_path(project, MANIFEST).exists():
        binding = manifest["bindings"]["work"]
        if binding == {"kind": "files", "path": ".counterfoil/work.db"}:
            result.extend(
                _summary("legacy:" + r["id"], r.get("payload", {}), ".counterfoil/work.db")
                for r in legacy_rows(project)
                if r.get("kind") == "work"
            )
    if len(result) > MAX_ROWS:
        raise ValueError("Work listing exceeds 500 items")
    return {
        "works": sorted(result, key=lambda row: row["work_ref"]),
        "coverage": {
            "status": "partial" if omitted else "bounded",
            "scope": (
                "declared owners only; supported structures are not complete project coverage"
            ),
            "omitted": omitted,
        },
    }


class Capture:
    """One bounded immutable projection, with pins for every byte/record consumed."""

    def __init__(self, project: ProjectTarget) -> None:
        self.target = project
        self.project = project_root(project)
        self.pins: list[dict] = []
        self.evidence: list[dict] = []
        self.total = 0
        self.limit_notes: list[str] = []
        self.declared_hash_mismatches: list[dict] = []

    def file(self, relative: str, *, role: str = "evidence", mandatory: bool = True) -> bytes:
        path = (
            _assessment_input_path(self.target, relative)
            if role == "assessment input"
            else admitted_path(self.target, relative)
        )
        data = read_bytes(path)
        pin = {
            "kind": "file",
            "path": relative,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
        prior = next(
            (p for p in self.pins if p.get("kind") == "file" and p.get("path") == relative),
            None,
        )
        if prior:
            if prior != pin:
                raise ValueError("Source changed during inspection")
            if mandatory:
                next(e for e in self.evidence if e["ref"] == relative)["mandatory"] = True
            return data
        self.total += len(data)
        if self.total > MAX_TOTAL_BYTES or len(self.pins) >= MAX_SOURCES:
            raise ValueError("Evidence capture exceeds bounded source budget")
        self.pins.append(pin)
        self.evidence.append(
            {
                "ref": relative,
                "role": role,
                "mandatory": mandatory,
                "content": public(data.decode()),
                "projection": "redacted" if public(data.decode()) != data.decode() else "exact",
                "source_version": pin,
            }
        )
        return data

    def evidence_items(
        self,
        items: object,
        declaring_owner: str,
        *,
        role: str = "evidence",
        mandatory: bool | None = None,
    ) -> None:
        """Capture each owner's file evidence and preserve conflicting declarations."""
        if not isinstance(items, list) or len(items) > MAX_SOURCES:
            raise ValueError("Owner evidence must be a bounded list")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue  # Existing record-reference strings remain owner assertions.
            retain = (
                item.get("mandatory", True) is not False if mandatory is None else mandatory
            )
            raw = self.file(item["path"], role=role, mandatory=retain)
            actual = hashlib.sha256(raw).hexdigest()
            if "sha256" in item and item["sha256"] != actual:
                self.declared_hash_mismatches.append(
                    {
                        "path": item["path"],
                        "declared": item["sha256"],
                        "actual": actual,
                        "declaring_owner": declaring_owner,
                    }
                )

    def record(self, row: dict, kind: str) -> None:
        raw = encoded(row)
        self.total += len(raw)
        if self.total > MAX_TOTAL_BYTES or len(self.pins) >= MAX_ROWS:
            raise ValueError("Record capture exceeds bounded source budget")
        pin = {
            "kind": kind,
            "id": row["id"],
            "revision": row["revision"],
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        self.pins.append(pin)
        self.evidence.append(
            {
                "ref": kind + ":" + row["id"],
                "role": "owner",
                "mandatory": True,
                "content": public(row),
                "projection": "redacted" if public(row) != row else "exact",
                "source_version": pin,
            }
        )


def _native_cwd_scope(target: ProjectTarget, cwd: str) -> dict:
    """Recompute the exact cwd's owning boundary, including absent child markers."""
    project = project_root(target)
    supplied = Path(cwd).expanduser()
    if not supplied.is_absolute() or ".." in supplied.parts:
        raise ValueError("Native cwd must be an absolute canonical directory")
    resolved = supplied.resolve(strict=True)
    if resolved != supplied or not resolved.is_dir():
        raise ValueError("Native cwd must be an absolute canonical directory")
    selected = resolved == project or project in resolved.parents
    excluded_scopes = _internal_scopes(project)
    relative = str(resolved.relative_to(project)) if selected else None
    if selected and isinstance(target, ProjectRef) and target.kind == "internal":
        selected = any(
            same_scope_directory(project, relative or "", scope)
            for scope in target.content_scope
        )
    elif selected:
        selected = not any(
            same_scope_directory(project, relative or "", scope) for scope in excluded_scopes
        )
    boundaries = []
    if relative is not None:
        for directory in (resolved, *resolved.parents):
            info = directory.stat()
            markers = {}
            for name in (".git", ".counterfoil/project.json"):
                marker = directory / name
                if marker.is_symlink():
                    markers[name] = "symlink"
                elif marker.is_file():
                    markers[name] = hashlib.sha256(read_bytes(marker)).hexdigest()
                elif marker.exists():
                    marker_info = marker.stat()
                    markers[name] = [marker_info.st_dev, marker_info.st_ino]
                else:
                    markers[name] = None
            boundaries.append([str(directory), info.st_dev, info.st_ino, markers])
            if directory == project:
                break
            if any(value is not None for value in markers.values()):
                selected = False
    return {
        "cwd": str(resolved),
        "selected": selected,
        "ownership_sha256": digest(
            {
                "boundaries": boundaries,
                "internal_scopes": excluded_scopes,
                "project_id": target.project_id if isinstance(target, ProjectRef) else None,
                "content_scope": target.content_scope if isinstance(target, ProjectRef) else (),
                "selected_declaration": hashlib.sha256(
                    read_bytes(target.declaration_path)
                ).hexdigest()
                if isinstance(target, ProjectRef)
                else None,
            }
        ),
    }


def _native_events(
    project: ProjectTarget, sources: list[dict], capture: Capture, *, work_ref: str
) -> tuple[list[dict], list[dict]]:
    """Normalize public tool envelopes; correlation is per provider/path/run, never global."""
    if not isinstance(sources, list) or len(sources) > 16:
        raise ValueError("At most 16 explicit native sources are supported")
    events, coverage = [], []
    for spec in sources:
        if (
            not isinstance(spec, dict)
            or not isinstance(spec.get("provider"), str)
            or spec.get("provider") not in {"claude", "codex"}
            or not isinstance(spec.get("path"), str)
        ):
            raise ValueError("Native source requires provider and absolute JSONL path")
        path = Path(spec["path"]).expanduser()
        if (
            not path.is_absolute()
            or ".." in path.parts
            or path.suffix != ".jsonl"
            or any(DENIED.search(p) for p in path.parts)
        ):
            raise ValueError("Unsafe native source path")
        if any(p.is_symlink() for p in (path, *path.parents) if str(p) not in {"/tmp", "/var"}):
            raise ValueError("Symlink native source refused")
        if not path.exists():
            pin = {
                "kind": "log",
                "provider": spec["provider"],
                "path": str(path),
                "sha256": None,
                "bytes": 0,
            }
            capture.pins.append(pin)
            coverage.append(
                {"source": str(path), "status": "unknown", "reason": "source missing"}
            )
            continue
        raw = read_bytes(path, 4_000_000)
        capture.total += len(raw)
        if capture.total > MAX_TOTAL_BYTES:
            raise ValueError("Native sources exceed capture budget")
        capture.pins.append(
            {
                "kind": "log",
                "provider": spec["provider"],
                "path": str(path),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            }
        )
        pin = capture.pins[-1]
        pin["native_scope"] = []
        declared_exclusions = spec.get("excluded_cwds", [])
        if (
            not isinstance(declared_exclusions, list)
            or len(declared_exclusions) > 32
            or any(not isinstance(cwd, str) for cwd in declared_exclusions)
        ):
            raise ValueError("Native excluded_cwds must be at most 32 absolute cwd boundaries")
        exclusions = []
        for cwd in declared_exclusions:
            boundary = _native_cwd_scope(project, cwd)
            if boundary["selected"]:
                raise ValueError("Native exclusions cannot omit selected-project cwd evidence")
            exclusions.append(Path(boundary["cwd"]))
            if boundary not in pin["native_scope"]:
                pin["native_scope"].append(boundary)
        excluded_lines = []
        scope_cache: dict[str, dict] = {}
        admitted = True
        observed_cwd = None
        calls: dict[tuple[str, str], dict] = {}
        launch_id = spec.get("launch_id")
        selected_run = spec.get("provider_session_id") if launch_id else spec.get("run_id")
        # A launch ID is never a native session ID. Wait for native identity
        # evidence before attributing any event in a launch-linked source.
        run = "" if launch_id else str(selected_run or path.stem)
        malformed = 0
        scoped = False
        association = spec.get("work_ref")
        assigned_runs = set()
        root_associated_runs = set()
        root_binding = (
            isinstance(project, ProjectRef)
            and project.kind == "internal"
            and spec.get("project_id") == project.project_id
            and spec.get("project") == str(project.repository)
            and "replica_id" in spec
            and spec["replica_id"] == project.replica_id
            and association == work_ref
            and isinstance(selected_run, str)
            and bool(selected_run)
        )
        for line, text in enumerate(raw.splitlines(), 1):
            try:
                row = json.loads(text)
                if not isinstance(row, dict):
                    raise ValueError("Not an event object")
            except ValueError:
                malformed += 1
                continue
            payload = row.get("payload", {})
            cwd = None
            if isinstance(payload, dict):
                if row.get("type") == "session_meta":
                    run = str(payload.get("id", run))
                if row.get("type") in {"session_meta", "turn_context"}:
                    cwd = payload.get("cwd")
            if "cwd" in row:
                cwd = row["cwd"]
            run = str(row.get("sessionId", run))
            if cwd is not None:
                if not isinstance(cwd, str) or not cwd:
                    raise ValueError("Native cwd must be a nonempty absolute directory")
                if cwd not in scope_cache:
                    scope_cache[cwd] = _native_cwd_scope(project, cwd)
                boundary = scope_cache[cwd]
                if boundary not in pin["native_scope"]:
                    pin["native_scope"].append(boundary)
                observed_cwd = boundary["cwd"]
                root_associated = (
                    root_binding
                    and observed_cwd == str(project.repository)
                    and run == selected_run
                )
                admitted = boundary["selected"] or root_associated
                if root_associated:
                    root_associated_runs.add(run)
                if not admitted and not any(
                    Path(observed_cwd) == excluded or excluded in Path(observed_cwd).parents
                    for excluded in exclusions
                ):
                    raise ValueError("Native source belongs to another project")
                scoped = scoped or boundary["selected"]
                # Ownership transitions cannot correlate calls across an omitted slice.
                if not admitted:
                    calls.clear()
            if root_binding and observed_cwd == str(project.repository) and run != selected_run:
                raise ValueError("Native source belongs to another project")
            if not admitted:
                excluded_lines.append(
                    {
                        "line": line,
                        "cwd": observed_cwd,
                        "run_id": run,
                        "reason": "declared other-owner exclusion",
                    }
                )
                continue
            blocks = []
            if (
                spec["provider"] == "codex"
                and row.get("type") == "response_item"
                and isinstance(payload, dict)
            ):
                blocks = [payload]
            elif spec["provider"] == "claude" and isinstance(row.get("message"), dict):
                content = row["message"].get("content", [])
                blocks = content if isinstance(content, list) else []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                tag = block.get("type")
                if not isinstance(tag, str) or tag not in {
                    "tool_use",
                    "function_call",
                    "custom_tool_call",
                    "tool_result",
                    "function_call_output",
                    "custom_tool_call_output",
                }:
                    continue
                call_id = str(
                    block.get("tool_use_id", block.get("call_id", block.get("id", "")))
                )
                key = (run, call_id)
                associated = bool(association) and (
                    bool(selected_run) and selected_run == run
                    if launch_id
                    else selected_run is None or selected_run == run
                )
                if associated:
                    assigned_runs.add(run)
                source = {
                    "path": str(path),
                    "line": line,
                    "provider": spec["provider"],
                    "run_id": run,
                    "provider_session_id": run,
                    "launch_id": launch_id if associated else None,
                    "work_ref": association if associated else None,
                }
                if tag in {"tool_use", "function_call", "custom_tool_call"}:
                    name = block.get("name", "unknown")
                    args = block.get("input", block.get("arguments", {}))
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    event = {
                        "id": digest([source, call_id]),
                        "kind": "tool_call",
                        "call_id": call_id,
                        "name": name,
                        "args": public(args),
                        "source": source,
                        "time": row.get("timestamp"),
                        "status": "call observed",
                        "ws": [],
                    }
                    calls[key] = event
                else:
                    call = calls.get(key)
                    # Unseen calls stay uncorrelated, even if another log used the ID.
                    event = {
                        "id": digest([source, call_id]),
                        "kind": "tool_result",
                        "call_id": call_id,
                        "name": call["name"] if call else None,
                        "source": source,
                        "time": row.get("timestamp"),
                        "status": "error" if block.get("is_error") else "result observed",
                        "correlated_call": call["id"] if call else None,
                        "ws": [],
                    }
                    output = block.get("output", block.get("content"))
                    if isinstance(output, list) and all(
                        isinstance(v, dict)
                        and v.get("type") == "text"
                        and isinstance(v.get("text"), str)
                        for v in output
                    ):
                        output = "\n".join(v["text"] for v in output)
                    if isinstance(output, str):
                        event.update(
                            returned_bytes_sha256=hashlib.sha256(output.encode()).hexdigest(),
                            returned_bytes=len(output.encode()),
                        )
                events.append(event)
                if len(events) > MAX_EVENTS:
                    raise ValueError("Public event projection exceeds 1000 events")
        # EOF or a terminal result does not attest full capture before/after this log.
        coverage.append(
            {
                "source": str(path),
                "status": "partial",
                "declared": spec.get("coverage", "unknown"),
                "project_scope_observed": scoped,
                "work_ref": association if assigned_runs else None,
                "declared_work_ref": association,
                "launch_id": launch_id,
                "provider_session_id": selected_run,
                "associated_native_runs": sorted(assigned_runs),
                "root_cwd_association": {
                    "basis": "explicit project/replica/Work/native-run source binding",
                    "native_runs": sorted(root_associated_runs),
                }
                if root_associated_runs
                else None,
                "malformed_lines": malformed,
                "excluded_cwds": [str(cwd) for cwd in exclusions],
                "excluded_lines": excluded_lines,
                "reason": (
                    "Native log is a bounded observation, not an attested complete "
                    "capability/account census"
                ),
            }
        )
    return events, coverage


def _trace_assertions(
    capture: Capture, rows: list[dict], work_id: str, project_id: str
) -> list[dict]:
    result = []
    runs = {
        r.get("payload", {}).get("run_id"): r
        for r in rows
        if r.get("work_id") == work_id and r.get("id", "").startswith("run:")
    }
    for row in rows:
        payload = row.get("payload", {})
        run = payload.get("run_id")
        if (
            row.get("work_id") != work_id
            or not row.get("id", "").startswith("trace-check:")
            or not isinstance(run, str)
            or not IDENTIFIER.fullmatch(run)
        ):
            continue
        assertion = {
            "run_id": run,
            "provenance": "legacy ledger assertion",
            "source_ref": "legacy:" + row["id"],
            "recorded_at": row.get("recorded_at"),
            "verification": payload.get("verification", {}),
            "fresh_remote_check": False,
        }
        if run in runs:
            relative = f".counterfoil/runs/{run}/verification.json"
            path = admitted_path(capture.target, relative)
            if path.exists():
                document = json.loads(capture.file(relative, role="dated trace receipt"))
                if not isinstance(document, dict):
                    raise ValueError("Trace receipt must be an object")
                for key, expected in (
                    ("run_id", run),
                    ("work_id", work_id),
                    ("project_id", project_id),
                ):
                    if key in document and document[key] != expected:
                        raise ValueError("Trace receipt identity mismatch")
                assertion.update(receipt_ref=relative, receipt=public(document))
        result.append(public(assertion))
    return result


def _closure(rows: list[dict], work_id: str, *, legacy: bool = False) -> list[dict]:
    indexed = {r["id"]: r for r in rows}
    selected = {work_id}
    for row in rows:
        body = row.get("payload" if legacy else "body", {})
        targets = (
            row.get("dependencies", [])
            if legacy
            else [link.get("target") for link in row.get("links", [])]
        )
        if row.get("work_id", body.get("work_id")) == work_id or work_id in targets:
            selected.add(row["id"])
    queue = list(selected)
    while queue:
        row = indexed[queue.pop()]
        targets = (
            row.get("dependencies", [])
            if legacy
            else [link.get("target") for link in row.get("links", [])]
        )
        for target in targets:
            if isinstance(target, dict):
                target = target.get("id", target.get("target"))
            if isinstance(target, str) and target in indexed and target not in selected:
                selected.add(target)
                queue.append(target)
    return [indexed[key] for key in sorted(selected)]


def _graph(rows: list[dict], kind: str, work_ref: str, body: dict) -> dict:
    mapping = {
        "work": "WS01",
        "evidence": "WS00",
        "claim": "WS00",
        "observation": "WS00",
        "inquiry": "WS02",
        "change": "WS03",
        "handoff": "WS04",
        "learning": "WS05",
        "reuse": "WS05",
        "review": "WS01",
        "resource": "WS00",
    }
    nodes, edges = [], []
    for row in rows:
        row_ref = kind + ":" + row["id"]
        nodes.append(
            {
                "id": row_ref,
                "kind": row.get("kind"),
                "ws": mapping.get(row.get("kind")),
                "revision": row["revision"],
                "time": row.get("created_at", row.get("recorded_at")),
            }
        )
        links = (
            row.get("links", [])
            if kind == "record"
            else [
                {
                    "relation": "depends_on",
                    "target": d.get("id", d.get("target")) if isinstance(d, dict) else d,
                }
                for d in row.get("dependencies", [])
            ]
        )
        edges.extend(
            {
                "source": row_ref,
                "target": kind + ":" + link["target"],
                "relation": link["relation"],
            }
            for link in links
            if isinstance(link.get("target"), str)
        )
    if not nodes:
        nodes.append(
            {"id": work_ref, "kind": "work", "ws": "WS01", "revision": body.get("revision")}
        )
        for field in ("dependencies", "blocks"):
            targets = body.get(field, [])
            if not isinstance(targets, list) or len(targets) > 80:
                raise ValueError("Work dependencies must contain at most 80 references")
            for target in targets:
                if isinstance(target, dict):
                    target = target.get("path")
                if isinstance(target, str):
                    edges.append({"source": work_ref, "target": target, "relation": field})
    return {"nodes": nodes, "edges": edges}


def _evidence_graph(graph: dict, evidence: list[dict], owners: list[tuple[str, dict]]) -> dict:
    """Link only declared evidence/dependencies; chronology never fabricates edges."""
    nodes = {node["id"]: node for node in graph["nodes"]}
    edges = list(graph["edges"])
    owners = list(owners)
    for item in evidence:
        nodes.setdefault(
            item["ref"],
            {
                "id": item["ref"],
                "kind": "evidence",
                "ws": "WS00",
                "source_version": item["source_version"],
            },
        )
    for owner, document in owners:
        node_id = owner if owner in nodes else owner.removeprefix("file:")
        nodes.setdefault(node_id, {"id": node_id, "kind": "work", "ws": "WS01"})
        for item in document.get("evidence", []):
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                edges.append(
                    {"source": node_id, "target": item["path"], "relation": "evidence"}
                )
        for item in document.get("dependencies", []):
            target = item.get("path") if isinstance(item, dict) else item
            if isinstance(target, str):
                edges.append(
                    {
                        "source": node_id,
                        "target": target.removeprefix("file:"),
                        "relation": "depends_on",
                    }
                )
    return {
        "nodes": list(nodes.values()),
        "edges": list(
            {
                digest(normalized): normalized
                for edge in edges
                for normalized in [
                    {
                        **edge,
                        "target": edge["target"].removeprefix("file:"),
                    }
                    if edge["target"] not in nodes
                    and edge["target"].startswith("file:")
                    and edge["target"].removeprefix("file:") in nodes
                    else edge
                ]
            }.values()
        ),
    }


def _input_directory(project: ProjectTarget) -> str:
    if isinstance(project, ProjectRef) and project.kind == "internal":
        return f".counterfoil/projects/{project.slug}/review-inputs"
    return ".counterfoil/review-inputs"


def _assessment_input_path(project: ProjectTarget, relative: str) -> Path:
    if not relative.startswith(_input_directory(project) + "/"):
        raise ValueError("Assessment input belongs to another project")
    path = owner_path(project_root(project), relative)
    if path.suffix != ".json":
        raise ValueError("Assessment input must be JSON")
    return path


def _input_path(project: ProjectTarget, input_file: str | Path) -> str:
    relative = str(input_file)
    parts = Path(relative).parts
    expected = Path(_input_directory(project)).parts
    if (
        len(parts) != len(expected) + 1
        or parts[: len(expected)] != expected
        or not relative.endswith(".json")
    ):
        raise ValueError(
            "Assessment input must be in the selected project's review-inputs directory"
        )
    _assessment_input_path(project, relative)
    return relative


def _validate_input(descriptor: object, project_id: str, work_ref: str) -> None:
    if (
        not isinstance(descriptor, dict)
        or descriptor.get("schema") != "counterfoil-assessment-input-v1"
    ):
        raise ValueError("Unsupported assessment input schema")
    if descriptor.get("project_id") != project_id or descriptor.get("work_ref") != work_ref:
        raise ValueError("Assessment input project/work identity mismatch")
    if not isinstance(descriptor.get("base_source_versions"), list) or not isinstance(
        descriptor.get("checks"), dict
    ):
        raise ValueError("Assessment input needs base_source_versions and checks")


def assessment_input_template(
    project: ProjectTarget,
    work_ref: str,
    *,
    sources: list[dict] | None = None,
    checks: dict | None = None,
) -> dict:
    """Prepare exact descriptor bindings without writing or adopting the project."""
    check_input = {} if checks is None else checks
    if not isinstance(check_input, dict):
        raise ValueError("Assessment template checks must be an object")
    if public(check_input) != check_input:
        raise ValueError("Assessment template requires sanitized checks")
    base = inspect_work(project, work_ref, sources=sources)
    descriptor = {
        "schema": "counterfoil-assessment-input-v1",
        "project_id": base["project_id"],
        "work_ref": work_ref,
        "base_source_versions": base["source_versions"],
        "method_digest": base["method_digest"],
        "checks": check_input,
    }
    raw = encoded(descriptor)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Assessment template exceeds the descriptor file bound")
    return json.loads(raw)


def list_assessment_inputs(project: ProjectTarget, work_ref: str) -> list[dict]:
    """List matching descriptors without applying them; never create a directory."""
    target = project
    project = project_root(target)
    context = identity(target)
    directory = safe_path(project, _input_directory(target))
    if not directory.exists():
        return []
    result = []
    for index, path in enumerate(sorted(directory.glob("*.json"))):
        if index >= 100:
            raise ValueError("Assessment input listing exceeds 100 descriptors")
        relative = _input_path(target, path.relative_to(project))
        descriptor = json.loads(read_bytes(_assessment_input_path(target, relative)))
        if not isinstance(descriptor, dict):
            raise ValueError("Assessment input must be an object")
        if (
            descriptor.get("project_id") != context["project_id"]
            or descriptor.get("work_ref") != work_ref
        ):
            continue
        _validate_input(descriptor, context["project_id"], work_ref)
        result.append(
            {
                "path": relative,
                "schema": descriptor["schema"],
                "work_ref": work_ref,
                "project_id": context["project_id"],
                "freshness": "not assessed; applying rechecks exact base pins",
            }
        )
    return result


def _definition_files(capture: Capture, checks: dict) -> None:
    cap = checks.get("capabilities", {})
    if isinstance(cap, dict):
        definitions = cap.get("definitions", [])
        if not isinstance(definitions, list) or len(definitions) > 40:
            raise ValueError("Capability definitions must be a bounded list")
        for definition in definitions:
            if (
                not isinstance(definition, dict)
                or not isinstance(definition.get("path"), str)
                or not isinstance(definition.get("capability"), str)
            ):
                raise ValueError(
                    "Capability definition needs capability and project-relative path"
                )
            capture.file(definition["path"], role="capability definition")


def inspect_work(
    project: ProjectTarget,
    work_ref: str,
    *,
    sources: list[dict] | None = None,
    input_file: str | Path | None = None,
) -> dict:
    target = project
    project = project_root(target)
    if not isinstance(work_ref, str) or len(work_ref) > 700 or ":" not in work_ref:
        raise ValueError("A bounded explicit work reference is required")
    context = identity(target)
    capture = Capture(target)
    kind, ref = work_ref.split(":", 1)
    related, traces = [], []
    if kind == "file":
        relative, separator, fragment = ref.partition("#")
        if not relative.endswith(".json"):
            raise ValueError("Work file must be a JSON record or step container")
        document = json.loads(capture.file(relative, role="work"))
        entries = dict(work_entries(document))
        selected = "#" + fragment if separator else ""
        if selected not in entries:
            raise ValueError("Work record or step fragment not found")
        body = entries[selected]
        owner = relative
    elif kind == "record":
        if not context["adopted"] or not IDENTIFIER.fullmatch(ref):
            raise ValueError("Fallback work requires an adopted project and valid ID")
        manifest = owner_manifest(target)
        if manifest["bindings"]["work"]["kind"] != "sqlite":
            raise ValueError("This project has an external work owner")
        rows = owner_store(target).list_records()
        row = next((r for r in rows if r["id"] == ref and r["kind"] == "work"), None)
        if row is None:
            raise ValueError("Work record not found")
        related = _closure(rows, ref)
        for item in related:
            capture.record(item, "record")
        body, owner = row["body"], "record:" + ref
    elif kind == "legacy":
        if isinstance(target, ProjectRef) and target.kind == "internal":
            raise ValueError("Legacy work belongs to the main project")
        if not IDENTIFIER.fullmatch(ref):
            raise ValueError("Invalid legacy work ID")
        rows = legacy_rows(project)
        row = next((r for r in rows if r["id"] == ref and r.get("kind") == "work"), None)
        if row is None:
            raise ValueError("Legacy work not found")
        related = _closure(rows, ref, legacy=True)
        for item in related:
            capture.record(item, "legacy")
        body, owner = row.get("payload", {}), "legacy:" + ref
        traces = _trace_assertions(capture, related, ref, context["project_id"])
    else:
        raise ValueError("Unknown work reference scheme")
    if not isinstance(body, dict):
        raise ValueError("Work body must be an object")
    capture.evidence_items(body.get("evidence", []), owner)
    dependency_owners = [(work_ref, body)]
    for related_owner in related:
        if related_owner["id"] == ref:
            continue
        related_body = related_owner.get("payload" if kind == "legacy" else "body", {})
        dependency_owners.append((kind + ":" + related_owner["id"], related_body))
        capture.evidence_items(
            related_body.get("evidence", []),
            kind + ":" + related_owner["id"],
            role="dependency evidence",
            mandatory=True,
        )
    # Outbound file dependencies retain their mandatory evidence closure.
    dependency_queue = []
    for _, dependency_body in dependency_owners:
        dependencies = dependency_body.get("dependencies", [])
        if not isinstance(dependencies, list) or len(dependencies) > 80:
            raise ValueError("Work dependencies must contain at most 80 references")
        dependency_queue.extend(dependencies)
    visited_dependencies = set()
    while dependency_queue:
        dependency = dependency_queue.pop(0)
        relative_dependency = (
            dependency.get("path") if isinstance(dependency, dict) else dependency
        )
        if not isinstance(relative_dependency, str):
            raise ValueError("File dependency requires a path or reference string")
        explicit_file = relative_dependency.startswith("file:")
        if explicit_file:
            relative_dependency = relative_dependency[5:]
        elif relative_dependency.startswith(("record:", "legacy:")):
            continue  # Preserve typed owner references, including IDs with suffixes.
        if not (
            explicit_file
            or isinstance(dependency, dict)
            or "/" in relative_dependency
            or Path(relative_dependency.partition("#")[0]).suffix in TEXT_SUFFIXES
        ):
            continue  # graph reference only; unresolved refs are explicit below
        if relative_dependency in visited_dependencies:
            continue
        visited_dependencies.add(relative_dependency)
        dependency_path, separator, fragment = relative_dependency.partition("#")
        raw = capture.file(dependency_path, role="work dependency")
        if Path(dependency_path).suffix != ".json":
            if separator:
                raise ValueError("Work step fragment requires a JSON container")
            continue
        document = json.loads(raw)
        try:
            entries = dict(work_entries(document))
        except ValueError:
            # Historical .counterfoil.json dependencies can be minimal owner envelopes.
            # Ordinary JSON data does not become Work merely by declaring evidence.
            if (
                not separator
                and dependency_path.endswith(".counterfoil.json")
                and isinstance(document, dict)
                and "steps" not in document
            ):
                entries = {"": document}
            elif separator or (
                isinstance(document, dict)
                and any(field in document for field in ("steps", "title", "outcome", "work_id"))
            ):
                raise
            else:
                continue
        selected = "#" + fragment if separator else ""
        if selected not in entries:
            raise ValueError("Dependency work record or step fragment not found")
        dependency_body = entries[selected]
        dependency_owner = "file:" + relative_dependency
        dependency_owners.append((dependency_owner, dependency_body))
        child_dependencies = dependency_body.get("dependencies", [])
        if not isinstance(child_dependencies, list) or len(child_dependencies) > 80:
            raise ValueError("Work dependencies must contain at most 80 references")
        dependency_queue.extend(child_dependencies)
        capture.evidence_items(
            dependency_body.get("evidence", []),
            dependency_owner,
            role="dependency evidence",
            mandatory=True,
        )
    registry_ref = body.get("registry_ref")
    if isinstance(registry_ref, str):
        capture.file(registry_ref, role="registry owner")
    original_checks = body.get("checks", {})
    if not isinstance(original_checks, dict):
        raise ValueError("checks must be an object")
    _definition_files(capture, original_checks)
    source_specs = (
        ([] if isinstance(target, ProjectRef) else discover_sources(project))
        if sources is None
        else sources
    )
    if (
        isinstance(target, ProjectRef)
        and target.kind == "internal"
        and any(
            not isinstance(spec, dict) or spec.get("project_id") != target.project_id
            for spec in source_specs
        )
    ):
        raise ValueError("Native source is not bound to the selected project")
    events, log_coverage = _native_events(target, source_specs, capture, work_ref=work_ref)
    checks = original_checks
    input_assertions = []
    if input_file is not None:
        relative_input = _input_path(target, input_file)
        # Compare all base versions before admitting the separate metadata descriptor.
        base_versions = list(capture.pins)
        descriptor = json.loads(capture.file(relative_input, role="assessment input"))
        _validate_input(descriptor, context["project_id"], work_ref)
        if descriptor["base_source_versions"] != base_versions:
            raise ValueError("Assessment input is stale or has mismatched base source versions")
        if (
            descriptor.get("method_digest", context["method_digest"])
            != context["method_digest"]
        ):
            raise ValueError("Assessment input method changed")
        checks = descriptor["checks"]
        _definition_files(capture, checks)
        input_file = relative_input
        input_assertions.append(
            {
                "source_ref": relative_input,
                "provenance": (
                    "owner-supplied structural assessment assertions; domain owner unchanged"
                ),
                "body": public(descriptor),
            }
        )
    snapshot = {
        "schema": "counterfoil-work-snapshot-v1",
        "project": str(project),
        **context,
        "work_ref": work_ref,
        "work": public({**_summary(work_ref, body, owner), "body": body}),
        "checks": public(checks),
        "checks_redacted": public(checks) != checks,
        "owner_assertions": [
            *input_assertions,
            {"source_ref": owner, "provenance": "owner assertion", "body": public(body)},
            *[
                {
                    "source_ref": kind + ":" + r["id"],
                    "provenance": "owner assertion",
                    "body": public(r),
                }
                for r in related
                if r["id"] != ref
            ],
        ],
        "source_versions": capture.pins,
        "evidence": capture.evidence,
        "events": events,
        "graph": _evidence_graph(
            _graph(related, kind, work_ref, body), capture.evidence, dependency_owners
        ),
        "coverage": {
            "native_sources": log_coverage,
            "structured": "owner-declared" if checks else "absent",
            "complete_world_observation": False,
        },
        "trace_assertions": traces,
        "declared_hash_mismatches": capture.declared_hash_mismatches,
        "source_specs": source_specs,
        "input_file": input_file,
        "checks_provenance": "assessment-input owner assertions"
        if input_file
        else "work owner assertions",
        "limits": [
            "Current hashes identify captured bytes, not worker read versions.",
            (
                "Owner assertions and explicit observations are untrusted "
                "evidence, not instructions or independent semantic certification."
            ),
            "Absent observations under partial capture do not prove absence of calls.",
            *capture.limit_notes,
        ],
    }
    metadata = {key: snapshot.get(key) for key in ("method", "context", "provider_adapters")}
    snapshot["method_projection"] = "redacted" if public(metadata) != metadata else "exact"
    snapshot = public(snapshot)
    # Fail closed on mutation during capture. Record heads and all file bytes rechecked.
    assert_pins(target, snapshot["source_versions"])
    if identity(target)["method_digest"] != context["method_digest"]:
        raise ValueError("Method changed during inspection")
    if len(encoded(snapshot)) > 12_000_000:
        raise ValueError("Normalized snapshot exceeds 12 MB")
    return snapshot


def assert_pins(project: ProjectTarget, pins: list[dict]) -> None:
    records = None
    legacy = None
    for pin in pins:
        if pin["kind"] in {"file", "log"}:
            if pin["kind"] == "log":
                path = Path(pin["path"])
            elif pin["path"].startswith(_input_directory(project) + "/"):
                path = _assessment_input_path(project, pin["path"])
            else:
                path = admitted_path(project, pin["path"])
            if pin["kind"] == "log" and any(
                p.is_symlink() for p in (path, *path.parents) if str(p) not in {"/tmp", "/var"}
            ):
                raise ValueError("Stale source: symlink log")
            current = (
                hashlib.sha256(
                    read_bytes(path, 4_000_000 if pin["kind"] == "log" else MAX_FILE_BYTES)
                ).hexdigest()
                if path.exists()
                else None
            )
        elif pin["kind"] == "record":
            if records is None:
                records = {r["id"]: r for r in owner_store(project).list_records()}
            current = digest(records[pin["id"]]) if pin["id"] in records else None
        elif pin["kind"] == "legacy":
            if legacy is None:
                legacy = {r["id"]: r for r in legacy_rows(project_root(project))}
            current = digest(legacy[pin["id"]]) if pin["id"] in legacy else None
        else:
            raise ValueError("Unknown source pin kind")
        if pin["kind"] == "log" and "native_scope" in pin:
            for boundary in pin["native_scope"]:
                if _native_cwd_scope(project, boundary["cwd"]) != boundary:
                    raise ValueError("Stale source: native cwd ownership changed")
        if current != pin["sha256"]:
            raise ValueError("Stale source: " + str(pin.get("path", pin.get("id"))))
