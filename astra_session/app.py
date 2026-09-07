"""Authenticated local inspection, explicit assessments/reviews and method drafts."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, assessment, handoff
from .assessment_sources import identity
from .launch import observed_launch
from .review_cli import selected_sources
from .store import RevisionConflict, Store, atomic_json, now

WEB = Path(__file__).parent / "web"


class Inspector:
    def __init__(self, store: Store, session_id: str):
        self.store = store
        self.session_id = session_id
        self.lock = threading.Lock()

    def context(self) -> tuple[dict, Path, dict]:
        session = self.store.for_launch(self.session_id)
        project = Path(session["project"])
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

    def work_detail(self, work_ref: str) -> dict:
        session, project, context = self.context()
        snapshot = assessment.inspect_work(
            project, work_ref, sources=selected_sources(session, work_ref)
        )
        return {
            "project_id": context["project_id"],
            "writable": context["writable"],
            "snapshot": snapshot,
            "inputs": assessment.list_assessment_inputs(project, work_ref),
            "history": assessment.assessment_history(project, work_ref),
            "input_template": {
                "resume_command": shlex.join(
                    ["astra", "--state-dir", str(self.store.root), "resume", self.session_id]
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
                    sources=selected_sources(session, work_ref),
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
            return handoff.preview_handoff(project, work_ref, budget=data["budget"])

    def state(self) -> dict:
        from .observer import snapshot

        with self.lock:
            session = self.store.for_launch(self.session_id)
            data = snapshot(Path(session["project"]), session["sources"])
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

                project = Path(session["project"])
                manifest = load_project(project)
                data["revisions"] = read_json(
                    safe_path(project, manifest["method_file"]), 2_000_000
                )["history"]
                data["session"].update(
                    {
                        key: session[key]
                        for key in ("method_source", "project_id", "method_digest")
                    }
                )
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


def make_server(store: Store, session_id: str, port: int = 0) -> ThreadingHTTPServer:
    inspector = Inspector(store, session_id)
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        server_version = "Astra"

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

        def allowed(self, api: bool = False) -> bool:
            expected = f"127.0.0.1:{self.server.server_address[1]}"
            if self.headers.get("Host") != expected:
                self.json_reply(403, {"error": "Invalid local host"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin != f"http://{expected}":
                self.json_reply(403, {"error": "Cross-origin request rejected"})
                return False
            supplied = self.headers.get("X-Astra-Token", "")
            if api and not secrets.compare_digest(supplied, token):
                self.json_reply(
                    401,
                    {"error": "Open the inspector from astra inspect to authorize this tab"},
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
            elif path in ("/", "/index.html", "/app.js", "/review.js", "/style.css"):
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
            }:
                self.json_reply(404, {"error": "Not found"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < size <= 64000
                    or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
                ):
                    raise ValueError("Expected bounded application/json body")
                self.connection.settimeout(5)
                data = json.loads(
                    self.rfile.read(size),
                    object_pairs_hook=_json_object,
                    parse_constant=_invalid_constant,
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

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.astra_token = token
    return server


def serve(store: Store, session_id: str, port: int = 0) -> None:
    store.read(session_id)
    server = make_server(store, session_id, port)
    info = {
        "port": server.server_address[1],
        "token": server.astra_token,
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
