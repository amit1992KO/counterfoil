"""Exact, model-independent measurement of Counterfoil's rendered launch prompt."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .loadouts import LoadoutResolution

EXCLUDED_SURFACES = (
    "provider system instructions",
    "tool schemas/results",
    "skill catalogs and bodies",
    "conversation history",
    "later repository reads",
    "output reserve",
)
PREFLIGHT_ATTACHMENT_ID = "00000000-0000-0000-0000-000000000000"
_CAPABILITY_STATES = (
    "available",
    "selected",
    "required",
    "declared",
    "loaded",
    "called",
    "applied",
    "outcome-observed",
    "validated",
)


@dataclass(frozen=True)
class TokenEstimate:
    value: int
    method: str = "ceil-utf8-bytes-divided-by-4"
    exact: bool = False


@dataclass(frozen=True)
class RenderedLoadoutInput:
    text: str
    utf8_bytes: int
    sha256: str


def render_loadout_input(resolution: LoadoutResolution) -> RenderedLoadoutInput:
    """Render pinned supplied source text without rereading source files."""
    pieces = []
    for source in resolution.sources:
        if source.transport != "supplied":
            if source.supplied_text is not None:
                raise ValueError("Non-supplied source unexpectedly carries copied text")
            continue
        if source.supplied_text is None:
            raise ValueError("Supplied source is missing pinned text")
        raw = source.supplied_text.encode("utf-8")
        if len(raw) != source.utf8_bytes or hashlib.sha256(raw).hexdigest() != source.sha256:
            raise ValueError("Supplied source text no longer matches its pin")
        label = json.dumps(
            {
                "source_id": source.source_id,
                "path": source.path,
                "utf8_bytes": source.utf8_bytes,
                "sha256": source.sha256,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        pieces.append(f"Source {label}\n{source.supplied_text}\nEnd source\n")
    text = "".join(pieces)
    data = text.encode("utf-8")
    return RenderedLoadoutInput(text, len(data), hashlib.sha256(data).hexdigest())


def estimate_tokens(utf8_bytes: int) -> TokenEstimate:
    if type(utf8_bytes) is not int or utf8_bytes < 0:
        raise ValueError("UTF-8 byte count must be a non-negative integer")
    return TokenEstimate((utf8_bytes + 3) // 4)


def source_transport(path: Path, manifest: dict) -> str:
    """Classify one source from an unmodified project manifest and its real path."""
    root = _manifest_root(path, manifest)
    if root is None:
        return "not-available"
    relative = path.expanduser().relative_to(root).as_posix()
    if relative in {"AGENTS.md", "CLAUDE.md", "GEMINI.md"}:
        return "provider-discovery"
    if relative in {".counterfoil/project.json", str(manifest.get("method_file", ""))}:
        return "represented"
    if relative == str(manifest.get("guide_file", "")):
        return "embedded"
    if relative in {str(item) for item in manifest.get("context", [])}:
        return "embedded"
    return "not-available"


def _manifest_root(path: Path, manifest: dict) -> Path | None:
    """Find the source's real project root without extending the manifest contract."""
    for candidate in path.expanduser().parents:
        manifest_path = candidate / ".counterfoil/project.json"
        if manifest_path.is_symlink():
            continue
        try:
            observed = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if observed == manifest:
            return candidate
    return None


def _identity(value: Mapping[str, object]) -> dict:
    return {
        "id": value["id"],
        "project": value["project"],
        "project_id": value.get("project_id"),
        "method_revision": value["method_revision"],
        "method_digest": value.get("method_digest"),
    }


def _capabilities(value: Mapping[str, object] | None) -> dict:
    supplied = dict(value or {})
    return {state: supplied.get(state, "unknown") for state in _CAPABILITY_STATES}


def measure_launch_context(
    session: dict,
    prompt: str,
    inventory: dict,
    *,
    allocated_input_tokens: int | None = None,
    capability_lifecycle: dict | None = None,
) -> dict:
    """Report the exact Counterfoil prompt, never an assumed provider context window."""
    if not isinstance(prompt, str):
        raise ValueError("Launch prompt must be text")
    if allocated_input_tokens is not None and (
        type(allocated_input_tokens) is not int or allocated_input_tokens <= 0
    ):
        raise ValueError("Input allocation must be a positive integer")
    session_identity = _identity(session)
    if any(
        inventory.get(key) != session_identity[key]
        for key in ("project", "project_id", "method_revision", "method_digest")
    ):
        raise ValueError("Session and inventory identity must match exactly")
    manifest = dict(inventory["manifest"])
    sources = []
    warnings = [
        "Counterfoil measures only its rendered prompt; "
        "provider-owned context surfaces remain unknown."
    ]
    for source in inventory.get("sources", []):
        row = dict(source)
        row["transport"] = (
            "embedded"
            if row.get("declared_context")
            else source_transport(Path(row["path"]), manifest)
        )
        sources.append(row)
        if row.get("availability") in {"refused", "unavailable"}:
            warnings.append(
                f"Source {row['path']} is {row['availability']} and was not measured "
                "as prompt content."
            )
    prompt_bytes = len(prompt.encode("utf-8"))
    estimate = estimate_tokens(prompt_bytes)
    prompt_report = {
        "utf8_bytes": prompt_bytes,
        "token_estimate": asdict(estimate),
        "allocation_status": "not-evaluated",
    }
    if allocated_input_tokens is not None:
        prompt_report["allocation_tokens"] = allocated_input_tokens
        prompt_report["allocation_status"] = (
            "within-estimate"
            if estimate.value <= allocated_input_tokens
            else "exceeds-estimate"
        )
    return {
        "schema": "counterfoil-context-budget-v1",
        "session": session_identity,
        "prompt": prompt_report,
        "sources": sources,
        "capability_lifecycle": _capabilities(capability_lifecycle),
        "excluded_surfaces": list(EXCLUDED_SURFACES),
        "warnings": warnings,
    }
