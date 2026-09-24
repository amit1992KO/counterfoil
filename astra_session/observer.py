"""Bounded, read-only projections of public provider events and project evidence.

An observed tool call proves a call was logged, not that an Astra responsibility
was satisfied. Records, reports and sign-offs remain their authors' assertions.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .project_scope import ProjectRef

Json = dict[str, Any]
MAX_LOG_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_DOCUMENT_BYTES = 1024 * 1024
MAX_LOGS = 24
MAX_EVENTS = 1800
MAX_ITEMS = 180
MAX_EXCERPT = 1800
HIDDEN_KEYS = {"thinking", "reasoning", "analysis", "encrypted_content", "signature"}
SECRET_KEY = re.compile(
    r"(?i)(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"authorization|cookie|credential|private[_-]?key)"
)
ASSIGNMENT_PREFIX = re.compile(r"""(?<![\w-])["']?([\w-]+)["']?\s*(?:=|:)\s*""")
ASSIGNMENT_VALUE = re.compile(r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s,;}]+)""")
WS = (
    ("WS00", "Information", "Source identity, declared claims and their support."),
    ("WS01", "Work", "Outcomes, delegated scope and recorded review decisions."),
    ("WS02", "Inquiry", "Questions, available observations and stated uncertainty."),
    ("WS03", "Change", "Dated comparisons reported by the work's authors."),
    ("WS04", "Continuity", "Versioned handoffs and source freshness."),
    ("WS05", "Learning", "Learning candidates, promotions and declared evidence links."),
)
BASE_GAPS = {
    "WS00": (
        "Source hashes identify bytes; they do not verify the underlying world or a "
        "claim's warrant."
    ),
    "WS01": (
        "A ledger verdict is a recorded reviewer assertion, not this observer's "
        "acceptance or execution authorization."
    ),
    "WS02": (
        "Open questions and tool calls do not establish alternative coverage, source "
        "independence or a justified stopping condition."
    ),
    "WS03": (
        "Report comparisons are not independently classified as world, visibility, "
        "measurement or interpretation changes."
    ),
    "WS04": (
        "A current disk hash is not proof of which version a worker read or that "
        "affected conclusions were reopened."
    ),
    "WS05": (
        "A cited page or learning candidate is not proof of promotion, structural fit "
        "on reuse or policy adoption."
    ),
}


def _redact_assignments(value: str) -> str:
    """Scan each whole key once, including assignments inside nonsecret values."""
    parts = []
    cursor = 0
    for assignment in ASSIGNMENT_PREFIX.finditer(value):
        if assignment.start() < cursor or not SECRET_KEY.search(assignment[1]):
            continue
        secret = ASSIGNMENT_VALUE.match(value, assignment.end())
        if secret is not None:
            parts.extend((value[cursor : assignment.end()], "[REDACTED]"))
            cursor = secret.end()
    parts.append(value[cursor:])
    return "".join(parts)


def _safe_text(value: Any, limit: int = MAX_EXCERPT) -> str:
    """Redact before truncation so a truncated value cannot evade redaction."""
    if not isinstance(value, str):
        value = json.dumps(_public(value), ensure_ascii=False)
    value = re.sub(
        r"(?is)<(?:thinking|analysis|reasoning)\b[^>]*>.*?(?:</(?:thinking|analysis|reasoning)>|$)",
        "[private reasoning omitted]",
        value,
    )
    value = re.sub(
        r"(?s)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[REDACTED PRIVATE KEY]",
        value,
    )
    value = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", value)
    value = _redact_assignments(value)
    value = re.sub(
        r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|AKIA[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b",
        "[REDACTED TOKEN]",
        value,
    )
    value = re.sub(r"(https?://)[^\s/@:]+:[^\s/@]+@", r"\1[REDACTED]@", value)
    return value[:limit] + (" … [excerpt truncated]" if len(value) > limit else "")


def _tag(value: Any, allowed: set[str]) -> bool:
    """Provider tags are scalar strings; business payload fields may be containers."""
    return isinstance(value, str) and value in allowed


def _public(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "[nested data omitted]"
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return _public(json.loads(value), depth + 1)
        except ValueError:
            return value
    if isinstance(value, dict):
        if _tag(value.get("type"), HIDDEN_KEYS) or _tag(value.get("channel"), HIDDEN_KEYS):
            return "[private reasoning omitted]"
        return {
            str(k): "[REDACTED]" if SECRET_KEY.search(str(k)) else _public(v, depth + 1)
            for k, v in list(value.items())[:80]
            if str(k).lower() not in HIDDEN_KEYS
        }
    if isinstance(value, list):
        return [_public(v, depth + 1) for v in value[:80]]
    return value


def _id(*parts: Any) -> str:
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()[:20]


def _array(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _event_time(value: str) -> float:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
    except (ValueError, OverflowError):
        return float("-inf")


def _encoded(project: Path) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", str(project))


def _safe_path(path: Path) -> bool:
    denied = {".ssh", ".aws", ".git", "node_modules", "credentials", "secrets"}
    return not any(
        part in denied or part.startswith(".env") for part in path.parts
    ) and not any(
        p.is_symlink() for p in (path, *path.parents) if str(p) not in {"/tmp", "/var"}
    )


RECORD_CAP = 80  # files read per observation; a runtime budget, not a corpus size


def _project_file(project: Path, value: Any) -> Path | None:
    from .owner_config import owner_path

    try:
        candidate = owner_path(project, value)
    except (ValueError, TypeError):
        return None
    return candidate if candidate.suffix in {".md", ".json", ".jsonl", ".txt"} else None


def discover_sources(project: Path) -> list[Json]:
    """Find recent project-matching native logs; never scan transcript bodies."""
    project = project.expanduser().resolve()
    candidates: list[Json] = []
    claude_root = Path.home() / ".claude" / "projects" / _encoded(project)
    if claude_root.is_dir() and _safe_path(claude_root):
        for path in sorted(
            claude_root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True
        )[:5]:
            if _safe_path(path):
                candidates.append({"provider": "claude", "path": str(path)})
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    if not codex_home.is_absolute():
        codex_home = project / codex_home
    codex_root = codex_home.resolve() / "sessions"
    # Bound candidate traversal as well as reads. Session files use YYYY/MM/DD.
    if codex_root.is_dir() and _safe_path(codex_root):
        paths: list[Path] = []
        for year in sorted(codex_root.glob("20[0-9][0-9]"), reverse=True)[:2]:
            for month in sorted(year.glob("[0-9][0-9]"), reverse=True)[:3]:
                for day in sorted(month.glob("[0-9][0-9]"), reverse=True)[:14]:
                    paths.extend(day.glob("rollout-*.jsonl"))
        for path in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[:120]:
            if not _safe_path(path):
                continue
            try:
                with path.open("rb") as stream:
                    first = stream.readline(65537)
                data = json.loads(first)
                if (
                    data.get("type") == "session_meta"
                    and Path(data.get("payload", {}).get("cwd", "")).resolve() == project
                ):
                    candidates.append({"provider": "codex", "path": str(path)})
            except (OSError, ValueError, TypeError):
                continue
    return candidates[:10]


class _Observer:
    def __init__(self, project: Path) -> None:
        self.project = project
        self.sources: dict[str, Json] = {}
        self.events: dict[str, Json] = {}
        self.lanes: dict[str, Json] = {}
        self.workstreams = {
            code: {
                "id": code,
                "name": name,
                "summary": summary,
                "items": [],
                "gaps": [BASE_GAPS[code]],
            }
            for code, name, summary in WS
        }
        self.errors: list[str] = []
        self.limits: list[str] = []
        self.documents: dict[str, str | None] = {}
        self.workers: dict[str, str] = {}
        self.worker_terminals: dict[str, str] = {}
        self.roles: dict[str, str] = {}
        self.session_ids: set[str] = set()
        self.tool_calls: dict[str, Json] = {}
        self.stats = {
            "malformed_lines": 0,
            "partial_lines": 0,
            "oversize_lines": 0,
            "hidden_blocks_omitted": 0,
            "events_omitted": 0,
            "items_omitted": 0,
            "linked_workers": 0,
        }

    def source(self, path: Path, provider: str = "project") -> Json:
        key = str(path)
        if key not in self.sources:
            entry: Json = {
                "provider": provider,
                "path": key,
                "exists": False,
                "mtime": None,
                "bytes": 0,
            }
            try:
                info = path.stat()
                entry.update(
                    exists=path.is_file(),
                    mtime=datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
                    bytes=info.st_size,
                )
            except OSError:
                pass
            self.sources[key] = entry
        return self.sources[key]

    def read(self, path: Path) -> str | None:
        key = str(path)
        if key in self.documents:
            return self.documents[key]
        entry = self.source(path)
        result = None
        if not _safe_path(path):
            self.errors.append(f"Unsafe document path refused: {_safe_text(path.name)}")
        elif entry["bytes"] > MAX_DOCUMENT_BYTES:
            self.limits.append(f"Document exceeds {MAX_DOCUMENT_BYTES} bytes: {path}")
        else:
            try:
                with path.open("rb") as stream:
                    raw = stream.read(MAX_DOCUMENT_BYTES + 1)
                if len(raw) > MAX_DOCUMENT_BYTES or b"\x00" in raw:
                    raise ValueError("oversize or binary document")
                result = raw.decode("utf-8")
                entry["sha256"] = hashlib.sha256(raw).hexdigest()
            except (OSError, ValueError) as exc:
                self.errors.append(f"Document unavailable: {path}: {type(exc).__name__}")
        self.documents[key] = result
        return result

    def lane(self, lane: str) -> Json:
        lane = _safe_text(lane, 80)
        if lane not in self.lanes:
            self.lanes[lane] = {
                "id": lane,
                "name": lane.replace("-", " ").title(),
                "role": "unmapped",
                "status": "no activity observed",
                "contract_status": "not observed",
                "worker_status": "not observed",
                "review_status": "not observed",
                "skills": [],
                "recall_count": 0,  # Deprecated compatibility field; no script inference.
                "source_refs": [],
                "workers": [],
            }
        return self.lanes[lane]

    def item(
        self,
        ws: str,
        path: Path,
        line: int,
        lane: str,
        label: str,
        detail: Any,
        status: str = "reported",
        basis: str = "reported",
        key: str = "",
    ) -> None:
        stream = self.workstreams[ws]
        if len(stream["items"]) >= MAX_ITEMS:
            self.stats["items_omitted"] += 1
            return
        detail = _safe_text(detail)
        stream["items"].append(
            {
                "id": _id(ws, path, line, lane, key or label),
                "label": _safe_text(label, 160),
                "status": status,
                "detail": detail,
                "source": {"path": str(path), "line": line, "excerpt": detail},
                "lane": lane,
                "evidence_basis": basis,
            }
        )

    def event(
        self,
        path: Path,
        line: int,
        time: Any,
        lane: str,
        worker: str,
        kind: str,
        label: str,
        detail: Any,
        status: str = "observed",
        ws: tuple[str, ...] = (),
        basis: str = "observed",
        key: str = "",
    ) -> None:
        eid = _id(path, key or line, kind)
        self.events[eid] = {
            "id": eid,
            "time": _safe_text(time or "", 80),
            "lane": lane,
            "worker": _safe_text(worker, 100),
            "kind": kind,
            "label": _safe_text(label, 180),
            "detail": _safe_text(detail),
            "status": status,
            "source": {"path": str(path), "line": line, "excerpt": _safe_text(detail)},
            "ws": list(ws),
            "evidence_basis": basis,
        }
        if lane != "unassigned":
            entry = self.lane(lane)
            entry["status"] = "activity observed"
            if kind != "contract" and worker not in entry["workers"]:
                entry["workers"].append(worker)

    def lines(self, path: Path, provider: str) -> Any:
        entry = self.source(path, provider)
        if not _safe_path(path) or path.suffix not in {".jsonl", ".output"}:
            self.errors.append(f"Unsafe or unsupported log refused: {_safe_text(path.name)}")
            return
        consumed = 0
        digest = hashlib.sha256()
        try:
            with path.open("rb") as stream:
                n = 0
                while consumed < MAX_LOG_BYTES:
                    raw = stream.readline(min(MAX_LINE_BYTES + 1, MAX_LOG_BYTES - consumed))
                    if not raw:
                        break
                    n += 1
                    consumed += len(raw)
                    digest.update(raw)
                    if len(raw) > MAX_LINE_BYTES or (
                        not raw.endswith(b"\n") and consumed >= MAX_LOG_BYTES
                    ):
                        self.stats["oversize_lines"] += 1
                        while raw and not raw.endswith(b"\n") and consumed < MAX_LOG_BYTES:
                            raw = stream.readline(min(MAX_LINE_BYTES, MAX_LOG_BYTES - consumed))
                            consumed += len(raw)
                            digest.update(raw)
                        continue
                    try:
                        value = json.loads(raw)
                    except (ValueError, UnicodeDecodeError):
                        self.stats[
                            "malformed_lines" if raw.endswith(b"\n") else "partial_lines"
                        ] += 1
                        continue
                    if isinstance(value, dict):
                        yield n, value
                entry["captured_bytes"] = consumed
                entry["sha256"] = digest.hexdigest()
                entry["hash_scope"] = (
                    "full captured file" if consumed == entry["bytes"] else "captured prefix"
                )
                if entry["bytes"] > consumed:
                    self.limits.append(f"Log capture capped at {consumed} bytes: {path}")
        except OSError as exc:
            self.errors.append(f"Log unavailable: {path}: {type(exc).__name__}")

    def roster(self, path: Path) -> None:
        if not path.exists():
            return
        body = self.read(path)
        try:
            data = json.loads(body or "")
        except ValueError:
            self.errors.append("Declared roster is not valid JSON")
            return
        if not isinstance(data, dict):
            self.errors.append("Declared roster must be a JSON object")
            return
        if not isinstance(data.get("roles"), list):
            self.errors.append("Declared roster requires a roles array")
            return
        for role in _array(data.get("roles"))[:50]:
            if not isinstance(role, dict) or not isinstance(role.get("lane"), str):
                continue
            lane = self.lane(role["lane"])
            lane["role"] = _safe_text(role.get("name", "unmapped"), 100)
            self.roles[str(role.get("name"))] = lane["id"]
            lane["skills"] = [
                _safe_text(s.get("id"), 100)
                for s in _array(role.get("onboarded_skills"))[:40]
                if isinstance(s, dict)
            ]
            line = _value_line(body or "", role.get("name"), "name")
            lane["source_refs"].append({"path": str(path), "line": line})
            self.item(
                "WS01",
                path,
                line,
                lane["id"],
                f"Role: {lane['role']}",
                {
                    k: role[k]
                    for k in ("purpose", "file_scope", "status", "status_note")
                    if k in role
                },
            )

    def project_primitives(self, target: Path | ProjectRef, manifest: Json) -> None:
        """Project manifest maps existing owners; only fallback rows are read here."""
        from .assessment_sources import owner_store

        store = owner_store(target)
        path = store.path
        self.source(path, "astra-primitives")
        mapping = {
            "work": ("WS01",),
            "evidence": ("WS00",),
            "claim": ("WS00", "WS02"),
            "inquiry": ("WS02",),
            "change": ("WS03",),
            "handoff": ("WS04",),
            "review": ("WS01", "WS02"),
            "learning": ("WS05",),
            "reuse": ("WS04", "WS05"),
            "resource": ("WS01", "WS04"),
        }
        records = [
            r
            for r in store.list_records()
            if manifest["bindings"][r["kind"]]["kind"] == "sqlite"
        ]
        self.stats["primitive_records"] = len(records)
        for record in records:
            kind = record["kind"]
            lane = str(record["body"].get("lane", "project"))
            self.lane(lane)["status"] = "project records observed"
            for ws in mapping.get(kind, ()):
                self.item(
                    ws,
                    path,
                    0,
                    lane,
                    f"{kind}: {record['id']} · revision {record['revision']}",
                    record,
                    basis="project-database-record",
                    key=record["id"],
                )
            self.event(
                path,
                0,
                record["created_at"],
                lane,
                "unattributed",
                "primitive-record",
                f"Recorded {kind}: {record['id']}",
                record,
                ws=mapping.get(kind, ()),
                basis="project-database-record",
                key=f"{record['id']}:{record['revision']}",
            )
        self.limits.append(
            "Primitive rows are attributed database assertions, not validated world facts. "
            "SQLite sources use record IDs/revisions, not text line numbers."
        )

    def records(self, paths: list[Path], *, priority: tuple[str, ...] = ()) -> None:
        from .owner_config import work_entries

        def rank(path: Path) -> tuple[int, float, str]:
            relative = str(path.relative_to(self.project))
            first = (
                0 if any(relative == r or relative.startswith(r + "/") for r in priority) else 1
            )
            try:
                modified = path.stat().st_mtime
            except OSError:
                modified = 0.0
            return (first, -modified, relative)

        ordered = sorted(paths, key=rank)
        if len(ordered) > RECORD_CAP:
            dropped = ordered[RECORD_CAP:]
            names = ", ".join(str(p.relative_to(self.project)) for p in dropped[:5])
            self.limits.append(
                f"Record observation capped at {RECORD_CAP} of {len(ordered)} files; "
                f"{len(dropped)} unread (work root kept, then newest first): {names}"
                + (", …" if len(dropped) > 5 else "")
            )
        paths = ordered[:RECORD_CAP]
        skipped_data: list[str] = []
        for path in paths:
            if _project_file(self.project, str(path.relative_to(self.project))) is None:
                self.errors.append(f"Unsafe record path refused: {path.name}")
                continue
            body = self.read(path)
            try:
                record = json.loads(body or "")
            except ValueError:
                self.errors.append(f"Malformed Astra record: {path}")
                continue
            try:
                entries = work_entries(record)
                if len(entries) != 1 or entries[0][0]:
                    self.limits.append(f"Step container available through work listing: {path}")
                    continue
            except ValueError as exc:
                if not path.name.endswith(".astra.json"):
                    # A JSON file under an observed root that is neither a work
                    # record nor named as one is data (a register, a dashboard, an
                    # evidence export). It is skipped and counted, never reported
                    # as a broken record.
                    skipped_data.append(str(path.relative_to(self.project)))
                    continue
                self.errors.append(f"Unsupported work record: {path}: {exc}")
                continue
            lane = str(record.get("lane", "unassigned"))
            entry = self.lane(lane)
            entry["source_refs"].append({"path": str(path), "line": 1})
            self.item(
                "WS01",
                path,
                _value_line(body or "", record.get("outcome"), "outcome"),
                lane,
                "Declared outcome",
                record.get("outcome", "No outcome recorded"),
            )
            self.item(
                "WS01",
                path,
                _value_line(body or "", record.get("interpretation"), "interpretation"),
                lane,
                "Work interpretation and boundaries",
                record.get("interpretation", "No interpretation recorded"),
            )
            self.item(
                "WS04",
                path,
                _value_line(body or "", None, "work_id"),
                lane,
                "Versioned handoff",
                {
                    k: record.get(k)
                    for k in ("work_id", "revision", "registry_ref", "next_action")
                },
                "observed",
                "observed",
            )
            for i, evidence in enumerate(_array(record.get("evidence"))[:40]):
                if not isinstance(evidence, dict):
                    continue
                ref = evidence.get("path")
                target = _project_file(self.project, ref)
                content = self.read(target) if target else None
                actual = self.sources.get(str(target), {}).get("sha256")
                expected = evidence.get("sha256")
                status = (
                    "hash matches"
                    if actual and actual == expected
                    else "hash differs"
                    if actual and expected
                    else "unavailable"
                )
                self.item(
                    "WS00",
                    path,
                    _value_line(body or "", ref, "path"),
                    lane,
                    f"Evidence: {ref}",
                    {
                        "path": ref,
                        "declared_sha256": expected,
                        "current_sha256": actual,
                        "check": status,
                        "limit": (
                            "Current bytes only; no claim truth or past "
                            "worker-read verification."
                        ),
                    },
                    status,
                    "observed",
                    str(i),
                )
                if content is None and target is None:
                    self.errors.append(
                        f"Unsafe record evidence reference refused in {path}: {_safe_text(ref)}"
                    )
            for i, claim in enumerate(_array(record.get("claims"))[:50]):
                if isinstance(claim, dict):
                    self.item(
                        "WS00",
                        path,
                        _value_line(body or "", claim.get("text"), "text"),
                        lane,
                        f"Claim {i + 1} · author labels {claim.get('kind', 'untyped')}",
                        {
                            "text": claim.get("text"),
                            "declared_kind": claim.get("kind"),
                            "evidence_paths": claim.get("evidence_paths", []),
                            "limits": claim.get("limits", "No limits recorded"),
                        },
                        "reported",
                        "reported",
                        str(i),
                    )
                    if claim.get("limits"):
                        self.item(
                            "WS02",
                            path,
                            _value_line(body or "", claim["limits"], "limits"),
                            lane,
                            f"Claim {i + 1}: warrant and limits",
                            claim["limits"],
                            "reported limits",
                            "reported",
                            str(i),
                        )
            for i, question in enumerate(_array(record.get("open_questions"))[:30]):
                self.item(
                    "WS02",
                    path,
                    _value_line(body or "", question, "open_questions"),
                    lane,
                    f"Open question {i + 1}",
                    question,
                    "open",
                    "reported",
                    str(i),
                )

        if skipped_data:
            self.limits.append(
                f"Record observation skipped {len(skipped_data)} JSON file(s) as data "
                "(valid JSON, not a work record, not *.astra.json): "
                + ", ".join(skipped_data[:5])
                + (", …" if len(skipped_data) > 5 else "")
            )

    def ledger(self, path: Path) -> None:
        if not path.exists():
            return
        latest: dict[str, Json] = {}
        latest_source: dict[str, tuple[str, str]] = {}
        for line, row in self.lines(path, "project"):
            # Pre-2026-09-17 rows carry the contract under "id"; both spellings identify it.
            contract_id = row.get("contract") or row.get("id")
            contracts = row.get("contracts")
            if (
                not contract_id
                and isinstance(contracts, list)
                and contracts
                and all(isinstance(c, str) and c for c in contracts)
            ):
                # A row about several dispatches (a note across contracts) names them
                # in "contracts"; it is one event labelled with every id.
                contract_id = ", ".join(contracts)
            if not (
                isinstance(row.get("event"), str)
                and row["event"]
                and isinstance(contract_id, str)
                and contract_id
            ):
                self.errors.append(f"Unsupported ledger event at {path}:{line}")
                continue
            if self.session_ids and row.get("session_id") not in self.session_ids:
                continue
            lane = row.get("lane") or self.roles.get(str(row.get("role")), "unassigned")
            if not isinstance(lane, str):
                continue
            kind = row.get("event", "ledger event")
            contract = _safe_text(contract_id, 130)
            status = row.get("verdict", kind)
            self.event(
                path,
                line,
                row.get("ts"),
                lane,
                row.get("worker_session_id", "orchestrator"),
                "contract",
                f"{contract} · {kind}",
                row,
                str(status),
                ("WS01",),
                "reported",
            )
            worker_session = row.get("worker_session_id", "")
            if isinstance(worker_session, str) and worker_session.startswith("inherited:"):
                self.item(
                    "WS04",
                    path,
                    line,
                    lane,
                    "Worker identity unresolved in handback",
                    {
                        "contract": contract,
                        "reported_worker_session_id": worker_session,
                        "gap": "The handback inherits the parent session ID. It does not "
                        "identify which linked worker produced this deliverable; lane "
                        "coincidence alone is not provenance verification.",
                    },
                    "identity gap",
                    "reported",
                )
            latest[lane] = row
            if kind == "signed-off":
                self.item(
                    "WS01",
                    path,
                    line,
                    lane,
                    f"Recorded review: {contract}",
                    row.get("verified", row),
                    str(status),
                )
            # A row's "source" is where the contract lived when the row was written; the
            # latest row for a contract names its current location (an archived contract
            # keeps its dispatch row pointing at the active path). Read once per contract,
            # from the latest row.
            if isinstance(row.get("source"), str) and row["source"]:
                latest_source[contract_id] = (lane, row["source"])
        for lane, ref in latest_source.values():
            target = _project_file(self.project, ref)
            if target and target not in [
                Path(s["path"]) for s in self.lane(lane)["source_refs"]
            ]:
                body = self.read(target)
                self.lane(lane)["source_refs"].append({"path": str(target), "line": 1})
                if body:
                    self.item("WS01", target, 1, lane, "Delegation contract", body[:5000])
        for lane, row in latest.items():
            if lane == "unassigned":
                continue
            entry = self.lane(lane)
            entry["contract_status"] = _safe_text(row.get("event", "recorded"), 100)
            entry["review_status"] = _safe_text(row.get("verdict", "not observed"), 100)

    def linked_path(self, value: Any, worker: Any) -> Path | None:
        if (
            not isinstance(value, str)
            or not isinstance(worker, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", worker)
        ):
            return None
        path = Path(value).expanduser()
        if not path.is_absolute() or ".." in path.parts:
            return None
        # Native Claude output links may resolve only into the matching project
        # subagent store. Both native filename shapes are checked below.
        if not _safe_path(path.parent) or not _safe_path(path.resolve()):
            return None
        root = Path("/private/tmp") / f"claude-{os.getuid()}" / _encoded(self.project)
        resolved = path.resolve()
        if resolved.is_relative_to(root):
            rel = resolved.relative_to(root)
            if (
                len(rel.parts) == 3
                and rel.parts[1] == "tasks"
                and rel.name == worker + ".output"
            ):
                return resolved
        root = Path.home() / ".claude/projects" / _encoded(self.project)
        if resolved.is_relative_to(root):
            rel = resolved.relative_to(root)
            if (
                len(rel.parts) == 3
                and rel.parts[1] == "subagents"
                and rel.name in {worker + ".jsonl", "agent-" + worker + ".jsonl"}
            ):
                return resolved
        return None

    def logs(self, sources: list[Json]) -> None:
        queue: list[tuple[Path, str, str, str]] = []
        for source in sources[:MAX_LOGS]:
            if (
                isinstance(source, dict)
                and _tag(source.get("provider"), {"claude", "codex"})
                and isinstance(source.get("path"), str)
            ):
                path = Path(source["path"]).expanduser()
                if path.is_absolute():
                    queue.append(
                        (
                            path,
                            source["provider"],
                            "program",
                            "orchestrator:" + source["provider"] + ":" + path.stem,
                        )
                    )
        seen: set[str] = set()
        while queue and len(seen) < MAX_LOGS:
            path, provider, lane, worker = queue.pop(0)
            if str(path) in seen:
                continue
            seen.add(str(path))
            for line, row in self.lines(path, provider):
                if worker.startswith("orchestrator:"):
                    session = row.get("sessionId") or row.get("session_id")
                    if isinstance(session, str):
                        self.session_ids.add(session)
                    if row.get("type") == "session_meta":
                        session = row.get("payload", {}).get("id")
                        if isinstance(session, str):
                            self.session_ids.add(session)
                if provider == "claude":
                    self.claude(row, path, line, lane, worker, queue)
                else:
                    self.codex(row, path, line, lane, worker)
        if queue or len(sources) > MAX_LOGS:
            self.limits.append(f"Log source count capped at {MAX_LOGS}.")

    def call(
        self,
        path: Path,
        line: int,
        time: Any,
        lane: str,
        worker: str,
        call_id: str,
        name: str,
        args: Any,
    ) -> None:
        args = _public(args)
        if isinstance(args, str):
            try:
                args = _public(json.loads(args))
            except ValueError:
                pass
        self.tool_calls[call_id] = {"name": name, "args": args, "lane": lane, "worker": worker}
        ws: tuple[str, ...] = ()
        label = name
        if name in {"Skill", "skill"}:
            label = (
                "Skill call: " + str(args.get("skill", "unnamed"))
                if isinstance(args, dict)
                else "Skill call"
            )
        self.event(
            path,
            line,
            time,
            lane,
            worker,
            "tool_call",
            label,
            args,
            "call observed",
            ws,
            key=call_id,
        )

    def claude(
        self,
        row: Json,
        path: Path,
        line: int,
        lane: str,
        worker: str,
        queue: list[tuple[Path, str, str, str]],
    ) -> None:
        time = row.get("timestamp")
        if row.get("type") == "result":
            status = "error" if row.get("is_error") else "finished"
            self.worker_terminals[worker] = status
            self.event(
                path,
                line,
                time,
                lane,
                worker,
                "worker_result",
                "Provider result",
                {
                    k: row[k]
                    for k in ("subtype", "is_error", "duration_ms", "num_turns")
                    if k in row
                },
                status,
            )
            return
        message = row.get("message", {})
        if not isinstance(message, dict):
            return
        content = message.get("content", [])
        if isinstance(content, str):
            # Native notifications expose worker stop state without disclosing
            # the user prompt or copying the worker's handback text.
            if content.startswith("<task-notification>"):
                task = re.search(r"<task-id>([A-Za-z0-9_-]+)</task-id>", content)
                state = re.search(
                    r"<status>(completed|failed|killed|stopped)</status>", content
                )
                if task and state and task[1] in self.workers:
                    self.worker_terminals[task[1]] = state[1] + " notification observed"
                    self.event(
                        path,
                        line,
                        time,
                        self.workers[task[1]],
                        task[1],
                        "worker_result",
                        "Worker " + state[1],
                        "Native task notification; a stopped worker can be resumed.",
                        state[1],
                        key=str(row.get("uuid", line)),
                    )
                    return
            # User prompts may contain pasted private material; log existence only.
            if message.get("role") == "user":
                self.event(
                    path,
                    line,
                    time,
                    lane,
                    worker,
                    "user_input",
                    "User input recorded",
                    "Prompt body omitted from observer",
                    key=str(row.get("uuid", line)),
                )
            return
        if not isinstance(content, list):
            return
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if _tag(kind, HIDDEN_KEYS) or _tag(block.get("channel"), HIDDEN_KEYS):
                self.stats["hidden_blocks_omitted"] += 1
                continue
            key = str(block.get("id") or f"{row.get('uuid', line)}:{index}")
            if kind == "tool_use":
                self.call(
                    path,
                    line,
                    time,
                    lane,
                    worker,
                    key,
                    str(block.get("name", "unknown")),
                    block.get("input", {}),
                )
            elif kind == "tool_result":
                call_id = str(block.get("tool_use_id", ""))
                call = self.tool_calls.get(call_id, {})
                name = call.get("name", "unmatched tool")
                output = _visible_content(block.get("content"))
                self.event(
                    path,
                    line,
                    time,
                    lane,
                    worker,
                    "tool_result",
                    f"{name} result",
                    output,
                    "error" if block.get("is_error") else "result observed",
                    key=key,
                )
                result = row.get("toolUseResult", {})
                if name in {"Agent", "Task"}:
                    if not isinstance(result, dict):
                        result = {}
                    agent = result.get("agentId")
                    target = result.get("outputFile") or result.get("output_file")
                    # Older Claude logs expose these two fields in public result text.
                    if not agent:
                        found = re.search(r"\bagentId:\s*([A-Za-z0-9_-]+)", output)
                        agent = found.group(1) if found else None
                    if not target:
                        found = re.search(r"\boutput_file:\s*(/[^\s<>]+)", output)
                        target = found.group(1) if found else None
                    if agent and target:
                        child = self.linked_path(target, agent)
                        args = call.get("args", {})
                        role = args.get("subagent_type", "") if isinstance(args, dict) else ""
                        child_lane = self.roles.get(role, "unassigned")
                        if child is None:
                            self.errors.append(
                                f"Unsafe linked worker path refused at {path}:{line}"
                            )
                        else:
                            self.workers[str(agent)] = child_lane
                            self.stats["linked_workers"] = len(self.workers)
                            queue.append((child, "claude", child_lane, str(agent)))
                            self.event(
                                path,
                                line,
                                time,
                                child_lane,
                                str(agent),
                                "worker_link",
                                "Worker launched: " + str(role or "unmapped role"),
                                {
                                    "agent_id": agent,
                                    "output_file": str(child),
                                    "role": role,
                                    "link": "Agent tool result",
                                },
                                "launch observed",
                                ("WS01",),
                                key=call_id,
                            )
                            self.lane(child_lane)["worker_status"] = "launch observed"
            elif kind == "text" and message.get("role") == "assistant":
                text = block.get("text", "")
                if text:
                    self.event(
                        path,
                        line,
                        time,
                        lane,
                        worker,
                        "assistant_text",
                        "Visible assistant response",
                        text,
                        "response observed",
                        key=key,
                    )
                    self.lane(lane)["worker_status"] = "response observed; termination unknown"

    def codex(self, row: Json, path: Path, line: int, lane: str, worker: str) -> None:
        time = row.get("timestamp")
        if _tag(row.get("type"), {"item.started", "item.completed", "item.updated"}):
            item = row.get("item", {})
            if not isinstance(item, dict):
                return
            kind = item.get("type")
            if _tag(kind, HIDDEN_KEYS):
                self.stats["hidden_blocks_omitted"] += 1
                return
            key = str(item.get("id", line))
            if _tag(kind, {"command_execution", "mcp_tool_call"}):
                name = item.get("tool", "exec_command")
                if row["type"] == "item.started":
                    self.call(
                        path,
                        line,
                        time,
                        lane,
                        worker,
                        key,
                        str(name),
                        item.get("arguments", {"command": item.get("command")}),
                    )
                elif row["type"] == "item.completed":
                    self.event(
                        path,
                        line,
                        time,
                        lane,
                        worker,
                        "tool_result",
                        str(name) + " result",
                        {
                            k: item[k]
                            for k in (
                                "command",
                                "aggregated_output",
                                "result",
                                "error",
                                "exit_code",
                            )
                            if k in item
                        },
                        "error"
                        if item.get("error") or item.get("exit_code", 0)
                        else "result observed",
                        key=key,
                    )
            elif kind == "agent_message" and row["type"] == "item.completed":
                self.event(
                    path,
                    line,
                    time,
                    lane,
                    worker,
                    "assistant_text",
                    "Visible assistant response",
                    item.get("text", ""),
                    key=key,
                )
            return
        if _tag(row.get("type"), {"turn.started", "turn.completed", "turn.failed", "error"}):
            self.event(
                path,
                line,
                time,
                lane,
                worker,
                "lifecycle",
                str(row["type"]),
                {k: row[k] for k in ("type", "error", "usage") if k in row},
                "error" if _tag(row["type"], {"turn.failed", "error"}) else "observed",
            )
            return
        payload = row.get("payload", {})
        if not isinstance(payload, dict):
            return
        kind = payload.get("type")
        if _tag(kind, HIDDEN_KEYS) or _tag(payload.get("channel"), HIDDEN_KEYS):
            self.stats["hidden_blocks_omitted"] += 1
            return
        if row.get("type") == "response_item":
            if _tag(kind, {"function_call", "custom_tool_call"}):
                self.call(
                    path,
                    line,
                    time,
                    lane,
                    worker,
                    str(payload.get("call_id", line)),
                    str(payload.get("name", "unknown")),
                    payload.get("arguments", payload.get("input", {})),
                )
            elif _tag(kind, {"function_call_output", "custom_tool_call_output"}):
                call_id = str(payload.get("call_id", ""))
                name = self.tool_calls.get(call_id, {}).get("name", "unmatched tool")
                self.event(
                    path,
                    line,
                    time,
                    lane,
                    worker,
                    "tool_result",
                    f"{name} result",
                    _visible_content(payload.get("output")),
                    "result observed",
                    key=call_id,
                )
            elif kind == "message" and payload.get("role") == "assistant":
                content = _visible_content(payload.get("content"))
                if content:
                    self.event(
                        path,
                        line,
                        time,
                        lane,
                        worker,
                        "assistant_text",
                        "Visible assistant response",
                        content,
                        "response observed",
                    )
        elif row.get("type") == "event_msg" and _tag(
            kind,
            {
                "task_started",
                "task_complete",
                "turn_aborted",
                "error",
            },
        ):
            self.event(
                path,
                line,
                time,
                lane,
                worker,
                "lifecycle",
                str(kind).replace("_", " "),
                {k: payload[k] for k in ("type", "turn_id", "reason", "error") if k in payload},
                "error" if _tag(kind, {"error", "turn_aborted"}) else "observed",
            )

    def finish(self) -> Json:
        for worker, status in self.worker_terminals.items():
            lane = self.workers.get(
                worker, "program" if worker.startswith("orchestrator:") else None
            )
            if lane:
                self.lane(lane)["worker_status"] = status
        events = sorted(
            self.events.values(),
            key=lambda e: (
                _event_time(e["time"]),
                e["source"]["path"],
                e["source"]["line"],
                e["id"],
            ),
        )
        self.stats["events_omitted"] = max(0, len(events) - MAX_EVENTS)
        events = events[-MAX_EVENTS:]
        for stream in self.workstreams.values():
            if not stream["items"]:
                stream["gaps"].insert(
                    0, "No relevant evidence observed in the selected sources."
                )
        self.stats.update(
            events=len(events),
            lanes=len(self.lanes),
            sources=len(self.sources),
            records=sum(1 for p in self.documents if p.endswith(".astra.json"))
            + self.stats.get("primitive_records", 0),
            workstream_items=sum(len(w["items"]) for w in self.workstreams.values()),
        )
        limits = [
            "Files are read sequentially; capture is not atomic across concurrent changes.",
            "Roster skills are declared capabilities; actual Skill calls "
            "appear in the timeline.",
            "Project selection: up to 80 lane records, 50 claims, 40 evidence refs and "
            "30 questions per record; 18 report sections and 12 wiki refs per report.",
            (
                "Read-only snapshot of selected local sources; no provider request or "
                "project write."
            ),
            (
                "Private reasoning, user prompt bodies, binary attachments and "
                "unknown provider schemas are excluded."
            ),
            (
                "Excerpts are bounded and common credential forms are redacted; this "
                "is not a general data-loss-prevention system."
            ),
            (
                "Worker launch/response observations do not prove the process is "
                "still running or exited. Missing logs mean unavailable observation."
            ),
            (
                "All reported claims and sign-offs remain attributed assertions; no "
                "automated semantic acceptance score."
            ),
            f"Capture bounds: {MAX_LOGS} logs, {MAX_LOG_BYTES} bytes/log, "
            f"{MAX_LINE_BYTES} bytes/line; latest {MAX_EVENTS} events; "
            f"{MAX_ITEMS} items/workstream; {MAX_EXCERPT} characters/excerpt.",
        ]
        return {
            "observed_at": datetime.now(UTC).isoformat(),
            "project": str(self.project),
            "sources": list(self.sources.values()),
            "lanes": sorted(self.lanes.values(), key=lambda item: item["id"]),
            "events": events,
            "workstreams": list(self.workstreams.values()),
            "stats": self.stats,
            "limits": limits + list(dict.fromkeys(self.limits)),
            "errors": list(dict.fromkeys(self.errors)),
        }


def _visible_content(value: Any) -> str:
    if isinstance(value, str):
        # A tool may return a JSON envelope containing reasoning fields.
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return _safe_text(value, MAX_EXCERPT * 3)
        return _safe_text(parsed, MAX_EXCERPT * 3)
    if isinstance(value, list):
        return "\n".join(
            _visible_content(block.get("text", ""))
            for block in value[:40]
            if isinstance(block, dict)
            and _tag(block.get("type"), {"text", "output_text", "input_text"})
            and not _tag(block.get("channel"), HIDDEN_KEYS)
        )
    if isinstance(value, dict):
        return _safe_text(value, MAX_EXCERPT * 3)
    return ""


def _value_line(body: str, value: Any, key: str) -> int:
    if isinstance(value, str) and value:
        for encoded in (
            json.dumps(value, ensure_ascii=False),
            json.dumps(value, ensure_ascii=True),
        ):
            offset = body.find(encoded)
            if offset >= 0:
                return body.count("\n", 0, offset) + 1
    offset = body.find(json.dumps(key) + ":")
    return body.count("\n", 0, max(0, offset)) + 1


def snapshot(project: Path | ProjectRef, sources: list[Json]) -> Json:
    """Return an attributed evidence projection without modifying any source."""
    from .assessment_sources import _internal_scopes, admitted_path, owner_manifest

    target = project
    project = (
        target.repository if isinstance(target, ProjectRef) else target.expanduser().resolve()
    )
    if isinstance(target, ProjectRef) and target.kind == "internal":
        if any(
            not isinstance(source, dict) or source.get("project_id") != target.project_id
            for source in sources
        ):
            raise ValueError("Native source is not bound to the selected project")
    observer = _Observer(project)
    manifest = None
    if isinstance(target, ProjectRef):
        # A selected internal identity must fail closed; it cannot fall back to main.
        manifest = owner_manifest(target)
    elif (project / ".astra/project.json").exists():
        try:
            manifest = owner_manifest(target)
        except (OSError, ValueError, sqlite3.Error) as exc:
            observer.errors.append(f"Project primitive observation unavailable: {exc}")
    if manifest:
        try:
            observer.project_primitives(target, manifest)
        except (OSError, ValueError, sqlite3.Error) as exc:
            observer.errors.append(f"Project primitive observation unavailable: {exc}")
    if manifest and manifest.get("observation", {}).get("roster"):
        try:
            observer.roster(admitted_path(target, manifest["observation"]["roster"]))
        except (OSError, ValueError) as exc:
            observer.errors.append(f"Declared roster unavailable: {exc}")
    observer.logs(sources)
    if manifest:
        from .owner_config import (
            declared_files,
            observation_roots,
            owner_path,
            same_scope_directory,
            scoped_owner_path,
        )

        observation = manifest.get("observation", {})
        try:
            if not observation.get("roster"):
                observer.limits.append(
                    "Roster coverage undeclared; no organizational roles inferred"
                )
            roots = observation_roots(manifest)
            for primitive, binding in manifest["bindings"].items():
                if binding["kind"] == "files" and primitive not in {
                    "graph",
                    "learning",
                    "review",
                }:
                    roots.append(binding["path"])
            excluded = (
                _internal_scopes(project)
                if not isinstance(target, ProjectRef) or target.kind == "main"
                else ()
            )
            for relative in dict.fromkeys(roots):
                if any(same_scope_directory(project, relative, scope) for scope in excluded):
                    continue
                path = (
                    scoped_owner_path(target, relative)
                    if isinstance(target, ProjectRef) and target.kind == "internal"
                    else owner_path(project, relative)
                )
                if path.is_file() and path.suffix not in {".json", ".jsonl"}:
                    observer.limits.append(
                        f"External owner format is not projected: {relative}; "
                        "use its owner workflow"
                    )
            work_binding = manifest["bindings"].get("work", {})
            priority = (work_binding["path"],) if work_binding.get("kind") == "files" else ()
            observer.records(
                [project / p for p in declared_files(project, roots, excluded=excluded)],
                priority=priority,
            )
            ledgers = list(observation.get("ledgers", []))
            review = manifest["bindings"]["review"]
            if review["kind"] == "files" and review["path"].endswith(".jsonl"):
                ledgers.append(review["path"])
            for relative in dict.fromkeys(ledgers):
                observer.ledger(admitted_path(target, relative))
        except (OSError, ValueError) as exc:
            observer.errors.append(f"Declared observation unavailable: {exc}")
    else:
        observer.limits.append(
            "Project owners and roster undeclared; select explicit work references "
            "for read-only review"
        )
    result = observer.finish()
    result["scope"] = "project"
    result["coverage"] = {
        "status": "partial",
        "label": "legacy-capped",
        "total_known": False,
        "limits": {"records": RECORD_CAP, "items_per_workstream": MAX_ITEMS},
        "reason": "Compatibility overview samples declared project owners and bounded logs",
    }
    if manifest:
        result["primitive_owners"] = manifest["bindings"]
        result["project_id"] = manifest["project_id"]
    return result
