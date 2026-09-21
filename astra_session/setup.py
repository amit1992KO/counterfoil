"""Strict proposal validation and no-write previews for local Astra setup."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

from .assessment_sources import DENIED
from .project import ENTRY_FILES, MANIFEST, load_project, project_context, safe_path

SETUP_START = "<!-- ASTRA LOCAL SETUP START -->"
SETUP_END = "<!-- ASTRA LOCAL SETUP END -->"
PROPOSAL_SCHEMA = "astra-setup-proposal-v1"
PLAN_SCHEMA = "astra-project-setup-plan-v1"
SETUP_GUIDE = ".astra/SETUP.md"
TARGETS = (*ENTRY_FILES, SETUP_GUIDE)
MAX_CARD_BYTES = 16_000
MAX_GUIDE_BYTES = 16_000
MAX_SOURCE_BYTES = 1_000_000
MAX_TARGET_BYTES = 300_000
MAX_SOURCES = 32
MAX_RECOMMENDATIONS = 16
MAX_LIMITS = 16


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _bounded_text(value: object, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    if len(value.encode("utf-8")) > limit:
        raise ValueError(f"{label} exceeds {limit} UTF-8 bytes")
    return value


def _managed_body(value: object, label: str, limit: int) -> str:
    body = _bounded_text(value, label, limit)
    if SETUP_START in body or SETUP_END in body:
        raise ValueError(f"{label} cannot embed local setup markers")
    return body


def _project(project: Path) -> Path:
    resolved = project.expanduser().resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("Setup project must be a directory")
    return resolved


def _source_path(project: Path, relative: object) -> Path:
    if not isinstance(relative, str):
        raise ValueError("Setup source path must be text")
    path = safe_path(project, relative)
    if any(DENIED.search(part) for part in Path(relative).parts):
        raise ValueError("Secret setup source path refused")
    if path.is_symlink():
        raise ValueError("Symlink setup source refused")
    try:
        metadata = path.stat()
    except OSError as exc:
        raise ValueError(f"Setup source unavailable: {relative}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"Setup source is not a regular file: {relative}")
    if metadata.st_size > MAX_SOURCE_BYTES:
        raise ValueError(f"Setup source exceeds {MAX_SOURCE_BYTES} bytes: {relative}")
    try:
        path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Setup source is not UTF-8: {relative}") from exc
    return path


def validate_setup_proposal(project: Path, value: object) -> dict:
    """Validate untrusted model data against the small, allowlisted proposal schema."""
    project = _project(project)
    manifest = load_project(project)
    if not isinstance(value, dict):
        raise ValueError("Setup proposal must be an object")
    fields = {
        "schema",
        "project_id",
        "cards",
        "setup_guide",
        "sources",
        "owner_recommendations",
        "limits",
    }
    optional = {"setup_guide"}
    actual = set(value)
    if actual - fields or fields - optional - actual:
        raise ValueError("Setup proposal has unknown or missing fields")
    if value.get("schema") != PROPOSAL_SCHEMA:
        raise ValueError("Unsupported setup proposal schema")
    if value.get("project_id") != manifest["project_id"]:
        raise ValueError("Setup proposal project identity does not match")

    cards = value.get("cards")
    if not isinstance(cards, dict) or set(cards) != set(ENTRY_FILES):
        raise ValueError("Setup proposal cards must contain exactly the entry cards")
    normalized_cards = {
        name: _managed_body(cards[name], f"Setup card {name}", MAX_CARD_BYTES)
        for name in ENTRY_FILES
    }
    guide = value.get("setup_guide")
    if guide is not None:
        guide = _managed_body(guide, "Setup guide", MAX_GUIDE_BYTES)

    sources = value.get("sources")
    if not isinstance(sources, list):
        raise ValueError("Setup sources must be a list")
    if len(sources) > MAX_SOURCES:
        raise ValueError("Setup proposal has more than 32 source refs")
    normalized_sources = []
    for source in sources:
        path = _source_path(project, source)
        relative = path.relative_to(project).as_posix()
        if relative in normalized_sources:
            raise ValueError("Setup proposal sources must be unique")
        normalized_sources.append(relative)

    recommendations = value.get("owner_recommendations")
    if not isinstance(recommendations, list):
        raise ValueError("Owner recommendations must be a list")
    if len(recommendations) > MAX_RECOMMENDATIONS:
        raise ValueError("Setup proposal has more than 16 owner recommendations")
    normalized_recommendations = []
    for recommendation in recommendations:
        if not isinstance(recommendation, dict) or set(recommendation) != {
            "owner",
            "recommendation",
        }:
            raise ValueError("Owner recommendation has unknown or missing fields")
        normalized_recommendations.append(
            {
                "owner": _bounded_text(recommendation["owner"], "Recommendation owner", 200),
                "recommendation": _bounded_text(
                    recommendation["recommendation"], "Owner recommendation", 4_000
                ),
            }
        )

    limits = value.get("limits")
    if not isinstance(limits, list) or len(limits) > MAX_LIMITS:
        raise ValueError("Setup limits must be a bounded list")
    normalized_limits = [_bounded_text(limit, "Setup limit", 2_000) for limit in limits]
    normalized = {
        "schema": PROPOSAL_SCHEMA,
        "project_id": manifest["project_id"],
        "cards": normalized_cards,
        "sources": normalized_sources,
        "owner_recommendations": normalized_recommendations,
        "limits": normalized_limits,
    }
    if guide is not None:
        normalized["setup_guide"] = guide
    return normalized


def deterministic_setup_proposal(project: Path, budget: dict) -> dict:
    """Return the provider-off proposal without inventing provider capability evidence."""
    project = _project(project)
    manifest = load_project(project)
    if not isinstance(budget, dict) or budget.get("schema") != "astra-context-budget-v1":
        raise ValueError("Setup requires an Astra context-budget report")
    session = budget.get("session")
    if not isinstance(session, dict) or session.get("project_id") != manifest["project_id"]:
        raise ValueError("Setup budget project identity does not match")
    sources = []
    for row in budget.get("sources", []):
        if not isinstance(row, dict) or row.get("availability") != "available":
            continue
        raw_path = row.get("path")
        if not isinstance(raw_path, str):
            continue
        try:
            path = Path(raw_path).resolve(strict=True)
            relative = path.relative_to(project).as_posix()
            _source_path(project, relative)
        except (OSError, ValueError):
            continue
        if relative not in sources and len(sources) < MAX_SOURCES:
            sources.append(relative)
    card = "Project-local Astra setup is proposed for review before any apply action."
    proposal = {
        "schema": PROPOSAL_SCHEMA,
        "project_id": manifest["project_id"],
        "cards": {
            "AGENTS.md": card,
            "CLAUDE.md": card,
            "GEMINI.md": card,
        },
        "setup_guide": (
            "This local setup is a proposal preview. Apply requires a separate operator action "
            "with the exact plan digest."
        ),
        "sources": sources,
        "owner_recommendations": [],
        "limits": [
            "capability availability is unknown",
            "whole-repository coverage is unknown",
            "Provider-off setup is local and does not authorize external action.",
        ],
    }
    return validate_setup_proposal(project, proposal)


def _target_bytes(project: Path, relative: str) -> bytes | None:
    path = safe_path(project, relative)
    if not path.exists():
        return None
    if path.is_symlink():
        raise ValueError(f"Symlink setup target refused: {relative}")
    try:
        metadata = path.stat()
    except OSError as exc:
        raise ValueError(f"Setup target unavailable: {relative}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"Setup target is not a regular file: {relative}")
    if metadata.st_size > MAX_TARGET_BYTES:
        raise ValueError(f"Setup target exceeds {MAX_TARGET_BYTES} bytes: {relative}")
    data = path.read_bytes()
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Setup target is not UTF-8: {relative}") from exc
    return data


def _line_ending(data: bytes) -> bytes:
    return b"\r\n" if b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"") else b"\n"


def _managed_bytes(body: str, ending: bytes) -> bytes:
    logical_body = body.replace("\r\n", "\n").replace("\r", "\n")
    normalized_body = logical_body.encode("utf-8").replace(b"\n", ending)
    return ending.join((SETUP_START.encode(), normalized_body, SETUP_END.encode()))


def _preview_target(
    relative: str, body: str | None, before: bytes | None
) -> tuple[dict, str | None]:
    """Return one exact target row and a conflict rather than changing project bytes."""
    if body is None:
        after = before
    elif before is None:
        ending = b"\n"
        after = _managed_bytes(body, ending) + ending
    else:
        start = SETUP_START.encode("utf-8")
        end = SETUP_END.encode("utf-8")
        starts, ends = before.count(start), before.count(end)
        if starts != 0 or ends != 0:
            if starts != 1 or ends != 1:
                return _target_row(relative, before, before), (
                    f"{relative} has unmatched or duplicate local setup markers"
                )
            beginning, finish = before.find(start), before.find(end)
            if finish < beginning:
                return _target_row(relative, before, before), (
                    f"{relative} has unordered local setup markers"
                )
            after = (
                before[:beginning]
                + _managed_bytes(body, _line_ending(before))
                + before[finish + len(end) :]
            )
        elif relative == SETUP_GUIDE:
            raise ValueError(
                "Unmanaged .astra/SETUP.md exists; preserve it and recover explicitly"
            )
        else:
            ending = _line_ending(before)
            prefix = b"" if not before or before.endswith((b"\n", b"\r")) else ending
            after = before + prefix + _managed_bytes(body, ending) + ending
    return _target_row(relative, before, after), None


def _target_row(relative: str, before: bytes | None, after: bytes | None) -> dict:
    if after is None:
        raise ValueError("Setup preview cannot remove a target")
    return {
        "path": relative,
        "action": "create" if before is None else "no-op" if before == after else "replace",
        "before_sha256": None if before is None else _sha256(before),
        "after_sha256": _sha256(after),
        "after": after.decode("utf-8"),
    }


def _source_pins(project: Path, sources: list[str]) -> list[dict]:
    pins = []
    for source in sources:
        path = _source_path(project, source)
        data = path.read_bytes()
        pins.append({"path": source, "sha256": _sha256(data), "bytes": len(data)})
    return pins


def preview_setup(project: Path, proposal: dict) -> dict:
    """Build a digest-pinned plan without creating, replacing, or modifying any file."""
    project = _project(project)
    value = validate_setup_proposal(project, proposal)
    manifest = load_project(project)
    context = project_context(project)
    manifest_bytes = safe_path(project, MANIFEST).read_bytes()
    method_path = safe_path(project, manifest["method_file"])
    method_bytes = method_path.read_bytes()
    target_bodies = dict(value["cards"])
    if "setup_guide" in value:
        target_bodies[SETUP_GUIDE] = value["setup_guide"]
    targets, conflicts = [], []
    for relative in target_bodies:
        row, conflict = _preview_target(
            relative, target_bodies[relative], _target_bytes(project, relative)
        )
        targets.append(row)
        if conflict is not None:
            conflicts.append(conflict)
    plan = {
        "schema": PLAN_SCHEMA,
        "project": str(project),
        "project_id": manifest["project_id"],
        "manifest_sha256": _sha256(manifest_bytes),
        "method": {
            "path": manifest["method_file"],
            "revision": context["method_revision"],
            "digest": context["method_digest"],
            "sha256": _sha256(method_bytes),
        },
        "targets": targets,
        "sources": _source_pins(project, value["sources"]),
        "owner_recommendations": value["owner_recommendations"],
        "limits": value["limits"],
        "omissions": [],
        "conflicts": conflicts,
        "ready": not conflicts,
    }
    plan["plan_digest"] = _sha256(_canonical(plan))
    return plan
