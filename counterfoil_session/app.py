"""Authenticated local inspection, explicit assessments/reviews and method drafts."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import socketserver
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, assessment, handoff
from .assessment_sources import ProjectTarget, admitted_path, identity, owner_manifest
from .git_workspace import inspect_git_identity
from .launch import observed_launch
from .loadouts import _definitions, resolve_loadout
from .primitives import IDENTIFIER
from .project_scope import ProjectRef, load_project_ref, main_project_ref, resolve_project
from .review_cli import selected_sources
from .runtime_facade import (
    FacadeError,
    InvocationFocusRequest,
    MessageSubmission,
    OpaqueCursor,
    PageRequest,
    ProjectionLookupRequest,
    RuntimeFacade,
    StrictJson,
    map_facade_error,
)
from .store import RevisionConflict, Store, atomic_json, now
from .work_session_store import WorkSessionStore
from .workspace_registry import _identity_row
from .workspace_status import _checkout_id, selected_workspace_status
from .workstream_projection import (
    CursorCodec,
    ProjectionScope,
    _scope_key,
    project_workstreams,
)

WEB = Path(__file__).parent / "web"


def _session_sources_for_project(sources: list[dict], project: ProjectTarget) -> list[dict]:
    """Bind saved internal-session logs without rewriting an explicit other-project ID."""
    if not isinstance(project, ProjectRef) or project.kind != "internal":
        return sources
    bound = []
    for source in sources:
        if (
            not isinstance(source, dict)
            or source.get("project_id", project.project_id) != project.project_id
        ):
            raise ValueError("Native source is not bound to the selected project")
        if source.get("project", str(project.repository)) != str(project.repository):
            raise ValueError("Native source is not bound to the selected project")
        if source.get("replica_id", project.replica_id) != project.replica_id:
            raise ValueError("Native source is not bound to the selected project replica")
        bound.append(
            {
                **source,
                "project_id": project.project_id,
                "project": str(project.repository),
                "replica_id": project.replica_id,
            }
        )
    return bound


class Inspector:
    def __init__(self, store: Store, session_id: str):
        self.store = store
        self.session_id = session_id
        self.lock = threading.Lock()

    def context(self) -> tuple[dict, ProjectTarget, dict]:
        session = self.store.for_launch(self.session_id)
        project = self.store.project_ref_for_session(self.session_id) or Path(
            session["project"]
        )
        context = identity(project)
        context["writable"] = bool(
            context["adopted"] and session.get("method_source") == "project"
        )
        return session, project, context

    def work_list(self) -> dict:
        session, project, context = self.context()
        return {
            "project_id": context["project_id"],
            "adopted": context["adopted"],
            "writable": context["writable"],
            **assessment.work_listing(project),
            "limit": 500,
            "assignment": {
                key: session.get(key) for key in ("work_ref", "lane_ref", "worker_ref")
            },
        }

    def scoped_project(self, params: dict[str, str]) -> tuple[ProjectRef, dict, dict]:
        """Bind a browser read to the exact saved project and current checkout."""
        saved = self.store.read(self.session_id)
        if saved.get("method_source") != "project":
            raise FacadeError("identity-mismatch", 400, "Project-bound session required")
        try:
            ref = self.store.project_ref_for_session(self.session_id)
            if ref is None:
                ref = (
                    main_project_ref(Path(saved["project"]))
                    if saved.get("project_manifest") == ".counterfoil/project.json"
                    else resolve_project(Path(saved["project"]), saved["project_id"])
                )
            manifest = load_project_ref(ref)
            identity = inspect_git_identity(ref.repository)
            key = {
                "repository_id": str(_identity_row(identity)["repository_id"]),
                "project_id": ref.project_id,
                "checkout_id": _checkout_id(identity),
            }
            if ref.replica_id is not None:
                key["replica_id"] = ref.replica_id
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise FacadeError("identity-mismatch", 400, "Saved project unavailable") from exc
        if (
            saved.get("project") != str(ref.repository)
            or saved.get("project_id") != ref.project_id
            or saved.get("project_manifest")
            != str(ref.declaration_path.relative_to(ref.repository))
            or (
                ref.kind == "internal"
                and (
                    saved.get("private_state_root") != str(ref.private_state_root)
                    or saved.get("replica_id") != ref.replica_id
                )
            )
            or any(params.get(name) != value for name, value in key.items())
            or ("replica_id" in params and ref.replica_id is None)
        ):
            raise FacadeError("identity-mismatch", 400, "Selected project key changed")
        return ref, manifest, key

    def scoped_workspace_status(self, ref: ProjectRef, key: dict) -> tuple[dict, dict]:
        """Return only the selected row, even when the registry has other projects."""
        view = selected_workspace_status(self.store.root, ref.repository)
        matches = [
            (repository, project)
            for repository in view.repositories
            if repository.path == ref.repository
            for project in repository.projects
            if asdict(project.key) == {**key, "replica_id": ref.replica_id}
        ]
        if len(matches) != 1:
            raise FacadeError("workspace-unavailable", 503, "Selected status unavailable")
        repository, project = matches[0]
        repository_row = {
            "repository_id": repository.repository_id,
            "display_label": ref.repository.name,
            "availability": repository.availability,
            "reasons": [asdict(reason) for reason in repository.reasons],
            "projects": [asdict(project)],
        }
        return repository_row, asdict(project)

    def project_read(self, path: str, params: dict[str, str]) -> dict:
        ref, manifest, key = self.scoped_project(params)
        if path in {"/api/workspace", "/api/project"}:
            repository, project = self.scoped_workspace_status(ref, key)
            if path == "/api/workspace":
                return {
                    "schema": "counterfoil-workspace-view-v1",
                    "result": {"repositories": [repository], "reasons": []},
                }
            return {
                "schema": "counterfoil-project-detail-v1",
                "project": project,
                "declaration": {
                    "kind": ref.kind,
                    "slug": ref.slug,
                    "display_name": manifest.get("display_name", "Main"),
                    "content_scope": list(ref.content_scope),
                    "default_loadout_id": manifest.get("default_loadout_id"),
                },
            }
        if path == "/api/loadouts":
            _, loadouts, default = _definitions(
                ref.repository, manifest, kind=ref.kind, content_scope=ref.content_scope
            )
            rows = [asdict(item) for item in loadouts.values()]
            if ref.kind == "main" and not rows:
                rows = [{"loadout_id": "default", "revision": None, "virtual": True}]
                default = "default"
            return {
                "schema": "counterfoil-loadout-list-v1",
                "result": {
                    "project_id": ref.project_id,
                    "replica_id": ref.replica_id,
                    "default_loadout_id": default,
                    "loadouts": rows,
                },
            }
        loadout_id = params["loadout_id"]
        if IDENTIFIER.fullmatch(loadout_id) is None:
            raise FacadeError("invalid-request", 400, "Invalid loadout ID")
        try:
            resolution = resolve_loadout(ref, loadout_id, byte_limit=256_000)
        except ValueError as exc:
            if str(exc) == "Unknown loadout ID":
                raise FacadeError("loadout-not-found", 404, "Unknown loadout") from exc
            raise FacadeError("loadout-unavailable", 503, "Loadout unavailable") from exc
        result = asdict(resolution)
        for source in result["sources"]:
            source.pop("supplied_text", None)
        result["fully_loaded"] = resolution.fully_loaded
        return {"schema": "counterfoil-loadout-resolution-v1", "result": result}

    def workstreams(self, params: dict[str, str], codec: CursorCodec) -> dict:
        """Read one authenticated projection without refreshing the mutable observer."""
        saved = self.store.read(self.session_id)
        if saved.get("method_source") != "project":
            raise FacadeError("identity-mismatch", 400, "Project-bound session required")
        try:
            ref = self.store.project_ref_for_session(self.session_id)
            if ref is None:
                ref = resolve_project(Path(saved["project"]), saved["project_id"])
            load_project_ref(ref)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise FacadeError("identity-mismatch", 400, "Saved project route changed") from exc
        if (
            saved.get("project") != str(ref.repository)
            or saved.get("project_id") != ref.project_id
            or saved.get("project_manifest")
            != str(ref.declaration_path.relative_to(ref.repository))
            or (
                ref.kind == "internal"
                and (
                    saved.get("private_state_root") != str(ref.private_state_root)
                    or saved.get("replica_id") != ref.replica_id
                )
            )
            or params["project_id"] != ref.project_id
            or params.get("replica_id") != ref.replica_id
            or (
                "work_session_id" in params
                and params["work_session_id"] != saved.get("work_session_id")
            )
        ):
            raise FacadeError("identity-mismatch", 400, "Project or session identity mismatch")
        if saved.get("work_session_id") is not None:
            try:
                lifecycle = WorkSessionStore(self.store.root).read(saved["work_session_id"])
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise FacadeError(
                    "identity-mismatch", 400, "Saved work session unavailable"
                ) from exc
            if (
                lifecycle.identity.project_id != ref.project_id
                or lifecycle.identity.project_path != str(ref.repository)
                or lifecycle.identity.work_ref != saved.get("work_ref")
            ):
                raise FacadeError("identity-mismatch", 400, "Saved work session changed")
        scope_name = params["scope"]
        if (
            scope_name not in {"work", "project"}
            or (scope_name == "work" and "work_ref" not in params)
            or (scope_name == "project" and "work_ref" in params)
        ):
            raise FacadeError("invalid-request", 400, "Explicit work or project scope required")
        work_ref = params.get("work_ref")
        if work_ref is not None:
            try:
                manifest = owner_manifest(ref)
                binding = manifest["bindings"]["work"]
                if work_ref.startswith("file:"):
                    if binding["kind"] != "files":
                        raise ValueError("Work is not file-owned")
                    relative = work_ref[5:].split("#", 1)[0]
                    owner = admitted_path(ref, relative)
                    root = ref.repository / binding["path"]
                    if owner != root and not owner.is_relative_to(root):
                        raise ValueError("Work is outside its declared owner")
                elif work_ref.startswith("record:"):
                    if binding["kind"] != "sqlite":
                        raise ValueError("Work is not record-owned")
                else:
                    raise ValueError("Unsupported work reference")
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise FacadeError(
                    "identity-mismatch", 400, "Work is outside selected project"
                ) from exc
        try:
            scope = ProjectionScope(
                scope=scope_name,
                work_ref=work_ref,
                work_session_id=saved.get("work_session_id"),
                saved_session_id=self.session_id,
                filters=(params["ws"],) if "ws" in params else (),
            )
        except ValueError as exc:
            raise FacadeError("invalid-request", 400, "Invalid workstream scope") from exc
        limit = _runtime_limit(params.get("limit"))
        cursor = params.get("cursor")
        if cursor is not None:
            if len(cursor) > 8000:
                raise FacadeError("invalid-request", 400, "Cursor exceeds 8000 characters")
            try:
                payload = codec.decode(cursor)
            except ValueError as exc:
                raise FacadeError("invalid-cursor", 400, "Invalid cursor") from exc
            if payload.get("key") != _scope_key(ref, scope, limit):
                raise FacadeError("invalid-cursor", 400, "Cursor scope mismatch")
        raw_sources = saved.get("sources", [])
        launches = saved.get("launches", [])
        if (
            not isinstance(raw_sources, list)
            or len(raw_sources) > 4096
            or any(not isinstance(source, dict) for source in raw_sources)
            or not isinstance(launches, list)
            or len(launches) > 4096
            or any(not isinstance(launch, dict) for launch in launches)
        ):
            raise FacadeError("identity-mismatch", 400, "Saved source association is invalid")
        for source in raw_sources:
            if (
                source.get("project_id") not in (None, ref.project_id)
                or source.get("project") not in (None, str(ref.repository))
                or source.get("replica_id") not in (None, ref.replica_id)
            ):
                raise FacadeError("identity-mismatch", 400, "Native source identity mismatch")
        # selected_sources may try to recover a historical Codex native ID from
        # log bytes. The projection needs only the saved Counterfoil receipt ID here,
        # so supply that alias before filtering and keep this preflight read-only.
        prepared = [
            {**source, "launch_id": source.get("launch_id") or source.get("run_id")}
            for source in raw_sources
        ]
        candidates = (
            prepared
            if scope_name == "project"
            else selected_sources(
                {**saved, "sources": prepared}, work_ref or "", project_ref=ref
            )
            + [source for source in prepared if source.get("work_ref") is None]
        )
        overflow = max(0, len(candidates) - 24)
        sources = []
        for source in candidates[:24]:
            # An exact saved launch receipt, not today's selected Work, authorizes
            # attaching missing project/replica fields before native byte reads.
            receipt = next(
                (
                    launch
                    for launch in launches
                    if launch.get("id") == source.get("launch_id")
                    and launch.get("provider") == source.get("provider")
                    and launch.get("work_ref") == source.get("work_ref")
                    and (scope_name == "project" or source.get("work_ref") == work_ref)
                    and launch.get("project_id", ref.project_id) == ref.project_id
                    and launch.get("log_path") == source.get("path")
                ),
                None,
            )
            if receipt is None:
                sources.append({"provider": source.get("provider"), "work_ref": None})
            else:
                sources.append(
                    {
                        **source,
                        "project_id": ref.project_id,
                        "project": str(ref.repository),
                        "replica_id": ref.replica_id,
                    }
                )
        page = project_workstreams(
            ref, sources, scope, cursor_codec=codec, cursor=cursor, limit=limit
        )
        if overflow:
            page["coverage"]["status"] = "partial"
            page["coverage"]["total_known"] = False
            page["coverage"]["omitted_by_reason"]["native-source-cap"] = overflow
            page["limits"].append(
                "Native source candidate cap: 24; omitted candidates were not read."
            )
        return page

    def work_detail(self, work_ref: str) -> dict:
        session, project, context = self.context()
        snapshot = assessment.inspect_work(
            project,
            work_ref,
            sources=_session_sources_for_project(
                selected_sources(
                    session,
                    work_ref,
                    project_ref=project if isinstance(project, ProjectRef) else None,
                ),
                project,
            ),
        )
        return {
            "project_id": context["project_id"],
            "writable": context["writable"],
            "snapshot": snapshot,
            "inputs": assessment.list_assessment_inputs(project, work_ref),
            "history": assessment.assessment_history(project, work_ref),
            "input_template": {
                "resume_command": shlex.join(
                    [
                        "counterfoil",
                        "--state-dir",
                        str(self.store.root),
                        "resume",
                        self.session_id,
                    ]
                ),
                "shell_command": shlex.join(
                    ["check", "--work", work_ref, "--input-template", "--json"]
                ),
            },
        }

    def receipt(self, work_ref: str, assessment_id: str) -> dict:
        _, project, _ = self.context()
        receipt = assessment.read_assessment(project, assessment_id)
        if receipt["work_ref"] != work_ref:
            raise ValueError("Assessment belongs to another work")
        return receipt

    def action(self, path: str, data: dict) -> dict:
        fields = {
            "/api/check": {"project_id", "work_ref", "persist", "input_file"},
            "/api/review": {
                "project_id",
                "work_ref",
                "assessment_id",
                "expected_digest",
                "verdict",
                "reviewer",
                "rationale",
            },
            "/api/handoff/preview": {"project_id", "work_ref", "budget"},
        }
        if not isinstance(data, dict) or set(data) != fields[path]:
            raise ValueError("Expected exactly: " + ", ".join(sorted(fields[path])))
        with self.lock:
            session, project, context = self.context()
            if data["project_id"] != context["project_id"]:
                raise ValueError("Project identity mismatch; reopen the inspector")
            work_ref = required_text(data["work_ref"], "work_ref")
            if path == "/api/check":
                if type(data["persist"]) is not bool:
                    raise ValueError("persist must be an explicit boolean")
                if data["persist"] and not context["writable"]:
                    raise ValueError(
                        "Read-only inspector; explicit project-bound adoption required"
                    )
                if data["input_file"] is not None:
                    required_text(data["input_file"], "input_file")
                return assessment.assess(
                    project,
                    work_ref,
                    sources=_session_sources_for_project(
                        selected_sources(
                            session,
                            work_ref,
                            project_ref=project if isinstance(project, ProjectRef) else None,
                        ),
                        project,
                    ),
                    persist=data["persist"],
                    input_file=data["input_file"],
                )
            if path == "/api/review":
                if not context["writable"]:
                    raise ValueError("Read-only inspector cannot record a review")
                receipt = self.receipt(work_ref, data["assessment_id"])
                if receipt["digest"] != data["expected_digest"] or receipt["stale"]:
                    raise RevisionConflict(
                        "Assessment changed or is stale; reload and check current work"
                    )
                return assessment.review_assessment(
                    project,
                    receipt["id"],
                    data["verdict"],
                    data["reviewer"],
                    data["rationale"],
                    expected_digest=data["expected_digest"],
                )
            if not isinstance(project, Path):
                raise ValueError("Internal handoff requires a project-scoped handoff service")
            return handoff.preview_handoff(project, work_ref, budget=data["budget"])

    def state(self) -> dict:
        from .observer import snapshot

        with self.lock:
            session, project, _ = self.context()
            data = snapshot(project, _session_sources_for_project(session["sources"], project))
            versions = {}
            for source in data.get("sources", []):
                path = source.get("path")
                if not path:
                    continue
                # The observer owns read scope. Hash only bytes already admitted by it.
                versions[path] = {
                    key: source.get(key) for key in ("exists", "mtime", "bytes", "sha256")
                }

            def capture(value: dict) -> None:
                prior = value.get("source_versions", {})
                for path, after in versions.items():
                    before = prior.get(path)
                    if before and before != after:
                        value["source_changes"].append(
                            {
                                "path": path,
                                "before": before,
                                "after": after,
                                "observed_at": now(),
                                "kind": "source-version-change",
                                "meaning": (
                                    "Observed source bytes/metadata changed; "
                                    "world change is not established."
                                ),
                            }
                        )
                value["source_changes"] = value["source_changes"][-300:]
                value["source_versions"] = versions

            self.store.update(self.session_id, capture)
            session = self.store.for_launch(self.session_id)
            data["session"] = {
                key: session[key]
                for key in (
                    "id",
                    "project",
                    "purpose",
                    "created_at",
                    "method_revision",
                    "method",
                )
            }
            data["revisions"] = session["revisions"]
            data["session"].update(
                {key: session.get(key) for key in ("work_ref", "lane_ref", "worker_ref")}
            )
            if session.get("method_source") == "project":
                from .project import load_project, read_json, safe_path
                from .project_scope import load_project_ref

                project = Path(session["project"])
                selected_ref = self.store.project_ref_for_session(self.session_id)
                manifest = (
                    load_project_ref(selected_ref) if selected_ref else load_project(project)
                )
                data["revisions"] = read_json(
                    safe_path(project, manifest["method_file"]), 2_000_000
                )["history"]
                data["session"].update(
                    {
                        key: session[key]
                        for key in ("method_source", "project_id", "method_digest")
                    }
                )
                try:
                    current_ref = selected_ref or resolve_project(
                        project, session["project_id"]
                    )
                    data["session"]["replica_id"] = current_ref.replica_id
                except (OSError, ValueError):
                    data["session"]["replica_id"] = None
                data["session"]["work_session_id"] = session.get("work_session_id")
                data["session"]["has_method_draft"] = bool(session.get("method_draft"))
            data["launches"] = [observed_launch(entry) for entry in session["launches"]]
            data["source_changes"] = session["source_changes"]
            data.setdefault("limits", []).extend(
                [
                    (
                        "The inspector reads visible provider logs and project "
                        "records; hidden reasoning and unrecorded decisions are "
                        "unavailable."
                    ),
                    (
                        "Project methods are loaded on the next launch; inspector edits "
                        "are drafts requiring local application. Legacy unbound sessions "
                        "keep session-only revisions. Running workers keep their snapshot."
                    ),
                    (
                        "Observed calls, record assertions and source changes do "
                        "not establish semantic acceptance or current connector "
                        "health."
                    ),
                ]
            )
            return data


def required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise ValueError(f"Expected a nonblank bounded {label}")
    return value


def _json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError("Nonfinite JSON number refused")


def _runtime_query(
    raw: str,
    *,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> dict[str, str]:
    if len(raw) > 8192:
        raise FacadeError("invalid-request", 400, "Query exceeds 8192 characters")
    index = 0
    while True:
        index = raw.find("%", index)
        if index < 0:
            break
        if index + 2 >= len(raw) or any(
            character not in "0123456789abcdefABCDEF"
            for character in raw[index + 1 : index + 3]
        ):
            raise FacadeError("invalid-request", 400, "Malformed query encoding")
        index += 3
    try:
        fields = parse_qs(
            raw,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=len(required | optional),
        )
    except ValueError as exc:
        raise FacadeError("invalid-request", 400, "Malformed runtime query") from exc
    if (
        not required.issubset(fields)
        or not set(fields).issubset(required | optional)
        or any(len(values) != 1 or not values[0] for values in fields.values())
    ):
        raise FacadeError("invalid-request", 400, "Unexpected runtime query fields")
    return {key: values[0] for key, values in fields.items()}


def _runtime_limit(value: str | None) -> int:
    if value is None:
        return 100
    if not value.isdecimal():
        raise FacadeError("invalid-request", 400, "limit must be a decimal integer")
    if len(value) > 3:
        raise FacadeError("invalid-request", 400, "limit must be between 1 and 100")
    parsed = int(value)
    if not 1 <= parsed <= 100:
        raise FacadeError("invalid-request", 400, "limit must be between 1 and 100")
    return parsed


def make_server(
    store: Store,
    session_id: str,
    port: int = 0,
    *,
    runtime_facade_factory: Callable[[bool], RuntimeFacade] | None = None,
) -> ThreadingHTTPServer:
    inspector = Inspector(store, session_id)
    token = secrets.token_urlsafe(32)
    workstream_codec = CursorCodec(secrets.token_bytes(32))
    if runtime_facade_factory is None:
        runtime_facades: dict[bool, RuntimeFacade] = {}

        def runtime_facade_factory(mutation: bool) -> RuntimeFacade:
            from .runtime_facade import open_runtime_facade

            if mutation not in runtime_facades:
                runtime_facades[mutation] = open_runtime_facade(
                    store, session_id, mutation=mutation
                )
            return runtime_facades[mutation]

    class Handler(BaseHTTPRequestHandler):
        server_version = "Counterfoil"

        def log_message(self, format: str, *args: object) -> None:
            pass  # Never persist auth tokens, source paths or HTTP query strings in logs.

        def reply(self, status: int, body: bytes, mime: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                (
                    "default-src 'self'; script-src 'self'; style-src 'self'; "
                    "img-src 'self' data:; connect-src 'self'; frame-ancestors "
                    "'none'; base-uri 'none'; form-action 'none'"
                ),
            )
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def json_reply(self, status: int, data: dict) -> None:
            self.reply(status, json.dumps(data, ensure_ascii=False).encode())

        def runtime_error(self, error: Exception) -> None:
            mapped = map_facade_error(error)
            status = mapped["status"]
            body = mapped["body"]
            assert isinstance(status, int) and isinstance(body, dict)
            self.json_reply(status, body)

        def allowed(self, api: bool = False) -> bool:
            expected = f"127.0.0.1:{self.server.server_address[1]}"
            if self.headers.get("Host") != expected:
                self.json_reply(403, {"error": "Invalid local host"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin != f"http://{expected}":
                self.json_reply(403, {"error": "Cross-origin request rejected"})
                return False
            supplied = self.headers.get("X-Counterfoil-Token", "")
            if api and not secrets.compare_digest(supplied, token):
                self.json_reply(
                    401,
                    {
                        "error": "Open the inspector from counterfoil inspect "
                        "to authorize this tab"
                    },
                )
                return False
            return True

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if not self.allowed(path.startswith("/api/")):
                return
            if path == "/api/health":
                self.json_reply(
                    200, {"session": session_id, "status": "ready", "app_version": __version__}
                )
            elif path in {"/api/workspace", "/api/project", "/api/loadouts", "/api/loadout"}:
                try:
                    required = {"repository_id", "project_id", "checkout_id"}
                    if path == "/api/loadout":
                        required.add("loadout_id")
                    params = _runtime_query(
                        urlsplit(self.path).query,
                        required=frozenset(required),
                        optional=frozenset({"replica_id"}),
                    )
                    self.json_reply(200, inspector.project_read(path, params))
                except FacadeError as exc:
                    self.json_reply(exc.status_code, {"error": exc.code})
                except (OSError, ValueError, KeyError, TypeError, sqlite3.DatabaseError):
                    self.json_reply(503, {"error": "local-operation-failed"})
            elif path in {"/api/runtimes", "/api/runtime", "/api/messages", "/api/projection"}:
                try:
                    query = urlsplit(self.path).query
                    if path == "/api/runtimes":
                        params = _runtime_query(
                            query,
                            required=frozenset({"parent_runtime_id"}),
                            optional=frozenset({"cursor", "limit"}),
                        )
                        facade = runtime_facade_factory(False)
                        result = facade.entity_children(
                            PageRequest(
                                facade.address(params["parent_runtime_id"]),
                                None
                                if "cursor" not in params
                                else OpaqueCursor(params["cursor"]),
                                _runtime_limit(params.get("limit")),
                            )
                        )
                    elif path == "/api/runtime":
                        params = _runtime_query(query, required=frozenset({"runtime_id"}))
                        facade = runtime_facade_factory(False)
                        result = facade.runtime_status(facade.address(params["runtime_id"]))
                    elif path == "/api/messages":
                        params = _runtime_query(
                            query,
                            required=frozenset({"runtime_id"}),
                            optional=frozenset({"cursor", "limit"}),
                        )
                        facade = runtime_facade_factory(False)
                        result = facade.message_page(
                            PageRequest(
                                facade.address(params["runtime_id"]),
                                None
                                if "cursor" not in params
                                else OpaqueCursor(params["cursor"]),
                                _runtime_limit(params.get("limit")),
                            )
                        )
                    else:
                        params = _runtime_query(
                            query,
                            required=frozenset(
                                {"invocation_id", "projection_id", "expected_digest"}
                            ),
                            optional=frozenset({"cursor", "limit"}),
                        )
                        facade = runtime_facade_factory(False)
                        result = facade.projection_retrieve(
                            ProjectionLookupRequest(
                                params["invocation_id"],
                                params["projection_id"],
                                params["expected_digest"],
                                None
                                if "cursor" not in params
                                else OpaqueCursor(params["cursor"]),
                                _runtime_limit(params.get("limit")),
                            )
                        )
                    self.json_reply(result.status_code, result.as_dict())
                except Exception as exc:
                    self.runtime_error(exc)
            elif path in {"/api/works", "/api/work", "/api/assessments", "/api/assessment"}:
                try:
                    query = urlsplit(self.path).query
                    if len(query) > 8192:
                        raise ValueError("Query exceeds 8192 characters")
                    fields = parse_qs(
                        query, keep_blank_values=True, strict_parsing=True, max_num_fields=3
                    )
                    expected = set() if path == "/api/works" else {"work_ref"}
                    if path == "/api/assessment":
                        expected.add("assessment_id")
                    if set(fields) != expected or any(len(v) != 1 for v in fields.values()):
                        raise ValueError("Unexpected or repeated query fields")
                    params = {
                        key: required_text(value[0], key) for key, value in fields.items()
                    }
                    if path == "/api/works":
                        result = inspector.work_list()
                    elif path == "/api/work":
                        result = inspector.work_detail(params["work_ref"])
                    elif path == "/api/assessment":
                        result = inspector.receipt(params["work_ref"], params["assessment_id"])
                    else:
                        _, project, _ = inspector.context()
                        result = {
                            "history": assessment.assessment_history(
                                project, params["work_ref"]
                            )
                        }
                    self.json_reply(200, result)
                except (ValueError, TypeError, KeyError) as exc:
                    self.json_reply(
                        400,
                        {
                            "error": str(exc)
                            if isinstance(exc, ValueError)
                            else "Invalid work request"
                        },
                    )
                except (OSError, sqlite3.DatabaseError):
                    self.json_reply(
                        500,
                        {
                            "error": (
                                "Work evidence unavailable; no replacement result was created"
                            )
                        },
                    )
            elif path == "/api/workstreams":
                try:
                    params = _runtime_query(
                        urlsplit(self.path).query,
                        required=frozenset({"project_id", "scope"}),
                        optional=frozenset(
                            {
                                "replica_id",
                                "work_ref",
                                "work_session_id",
                                "ws",
                                "cursor",
                                "limit",
                            }
                        ),
                    )
                    self.json_reply(200, inspector.workstreams(params, workstream_codec))
                except FacadeError as exc:
                    self.json_reply(exc.status_code, {"error": exc.code})
                except ValueError as exc:
                    reason = str(exc)
                    if reason == "invalid-cursor":
                        self.json_reply(400, {"error": "invalid-cursor"})
                    elif reason.startswith(("stale-cursor", "stale-capture")):
                        self.json_reply(409, {"error": "stale-cursor"})
                    elif reason == "Selected work owner is unavailable or unsupported":
                        self.json_reply(404, {"error": "work-not-found"})
                    elif reason == "source-project-mismatch":
                        self.json_reply(400, {"error": "identity-mismatch"})
                    else:
                        self.json_reply(500, {"error": "local-operation-failed"})
                except (OSError, sqlite3.DatabaseError, KeyError, TypeError):
                    self.json_reply(500, {"error": "local-operation-failed"})
            elif path == "/api/state":
                try:
                    self.json_reply(200, inspector.state())
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    self.json_reply(
                        500,
                        {
                            "error": (
                                f"Observation unavailable ({type(exc).__name__}). "
                                "Source state was not replaced."
                            )
                        },
                    )
            elif path in (
                "/",
                "/index.html",
                "/app.js",
                "/review.js",
                "/workstream_state.js",
                "/style.css",
            ):
                file = WEB / ("index.html" if path == "/" else path[1:])
                mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}[
                    file.suffix
                ]
                self.reply(200, file.read_bytes(), mime)
            else:
                self.json_reply(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self.allowed(api=True):
                return
            path = urlsplit(self.path).path
            if path not in {
                "/api/revision",
                "/api/stop",
                "/api/check",
                "/api/review",
                "/api/handoff/preview",
                "/api/message",
                "/api/edit-request",
                "/api/runtime/focus",
            }:
                self.json_reply(404, {"error": "Not found"})
                return
            try:
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) != 1 or not lengths[0].isdecimal():
                    raise ValueError("Expected one decimal Content-Length")
                size = int(lengths[0])
                if (
                    not 0 < size <= 64000
                    or self.headers.get("Transfer-Encoding") is not None
                    or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
                ):
                    raise ValueError("Expected bounded application/json body")
                self.connection.settimeout(5)
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError("Truncated request body")
                if path in {"/api/message", "/api/edit-request", "/api/runtime/focus"}:
                    try:
                        data = StrictJson.object(raw)
                        facade = runtime_facade_factory(True)
                        if path == "/api/runtime/focus":
                            result = facade.invocation_focus(
                                InvocationFocusRequest.from_dict(facade.auth, data)
                            )
                        else:
                            allowed = (
                                frozenset({"edit-request"})
                                if path == "/api/edit-request"
                                else frozenset({"event", "query", "command", "response"})
                            )
                            result = facade.message_enqueue(
                                MessageSubmission.from_dict(
                                    facade.auth, data, allowed_kinds=allowed
                                )
                            )
                        self.json_reply(result.status_code, result.as_dict())
                    except Exception as exc:
                        self.runtime_error(exc)
                    return
                data = json.loads(
                    raw, object_pairs_hook=_json_object, parse_constant=_invalid_constant
                )
                if path in {"/api/check", "/api/review", "/api/handoff/preview"}:
                    self.json_reply(200, inspector.action(path, data))
                    return
                if path == "/api/stop":
                    if data != {}:
                        raise ValueError("Expected an empty object")
                    self.json_reply(200, {"status": "stopping"})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if not isinstance(data, dict) or set(data) != {
                    "expected_revision",
                    "method",
                    "reason",
                }:
                    raise ValueError("Expected revision, method and reason")
                result = store.revise(
                    session_id, data["expected_revision"], data["method"], data["reason"]
                )
                self.json_reply(200, result)
            except RevisionConflict as exc:
                self.json_reply(409, {"error": str(exc)})
            except (ValueError, TypeError, TimeoutError, RecursionError) as exc:
                self.json_reply(
                    400,
                    {"error": str(exc) if isinstance(exc, ValueError) else "Invalid request"},
                )
            except (OSError, sqlite3.DatabaseError):
                self.json_reply(
                    500,
                    {
                        "error": (
                            "Local operation could not finish; "
                            "refresh to inspect current state before retrying"
                        )
                    },
                )

    server = _LoopbackServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.counterfoil_token = token
    return server


class _LoopbackServer(ThreadingHTTPServer):
    """The inspector's loopback server, bound without asking DNS for its own name.

    ``HTTPServer.server_bind`` calls ``socket.getfqdn``. A reverse lookup of 127.0.0.1 can
    stall for seconds on a host with a slow or absent resolver, which is longer than the
    readiness wait in ``ensure_server``. The name is never used for a loopback-only server.
    """

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


def serve(store: Store, session_id: str, port: int = 0) -> None:
    store.read(session_id)
    server = make_server(store, session_id, port)
    info = {
        "port": server.server_address[1],
        "token": server.counterfoil_token,
        "session": session_id,
        "started_at": now(),
        "pid": os.getpid(),
    }
    path = store.directory(session_id) / "server.json"
    atomic_json(path, info)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        try:
            current = json.loads(path.read_text())
            if (
                hashlib.sha256(current["token"].encode()).digest()
                == hashlib.sha256(info["token"].encode()).digest()
            ):
                path.unlink()
        except (OSError, ValueError, KeyError):
            pass
