"""Exact, review-bound local transport envelopes; never external authorization."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .assessment import assert_fresh, assessment_history
from .assessment_sources import DENIED, encoded
from .project import project_lock

SCHEMA = "counterfoil-handoff-v1"
DEFAULT_BUDGET = 256_000
MAX_BUDGET = 32_000_000


def _budget(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_BUDGET:
        raise ValueError(f"Budget must be an integer from 1 to {MAX_BUDGET} bytes")


def _latest(project: Path, work_ref: str) -> dict:
    if not isinstance(work_ref, str) or not work_ref or len(work_ref) > 1000:
        raise ValueError("A bounded explicit work reference is required")
    history = assessment_history(project, work_ref)
    if not history:
        raise ValueError(
            "Run counterfoil check and explicitly review the saved assessment first"
        )
    receipt = assert_fresh(project, history[0]["id"])
    review = receipt.get("review")
    if not review or review["verdict"] not in {"accepted", "accepted-with-gaps"}:
        raise ValueError(
            "Latest assessment needs an explicit accepted or accepted-with-gaps review"
        )
    return receipt


def _seal(packet: dict) -> bytes:
    packet["digest"] = "0" * 64
    packet["declared_bytes"] = 0
    while True:
        size = len(encoded(packet))
        if packet["declared_bytes"] == size:
            break
        packet["declared_bytes"] = size
    packet["digest"] = hashlib.sha256(
        encoded({key: value for key, value in packet.items() if key != "digest"})
    ).hexdigest()
    return encoded(packet)


def _envelope(receipt: dict, budget: int) -> tuple[dict, bytes]:
    snapshot = receipt["snapshot"]
    evidence = sorted(snapshot["evidence"], key=lambda item: item["ref"])
    if snapshot.get("method_projection") != "exact" or snapshot.get("checks_redacted"):
        raise ValueError(
            "Required method/check projection is incomplete; use lossless "
            "sanitized evidence or revise the contract"
        )
    # Only actual dependency edges require closure. The evidence relation names
    # supporting material; its mandatory flag governs optional admission.
    dependencies: dict[str, set[str]] = {}
    for edge in snapshot["graph"]["edges"]:
        if edge["relation"] in {"depends_on", "dependencies", "requires"}:
            dependencies.setdefault(edge["source"].removeprefix("file:"), set()).add(
                edge["target"].removeprefix("file:")
            )
    by_ref = {item["ref"]: item for item in evidence}

    selected = receipt["work_ref"].removeprefix("file:")
    # A selected registry step is a graph identity, while its exact bytes live in
    # the captured owner file. Retain both identities during traversal; collapsing
    # the fragment before walking would skip that step's deciding dependencies.
    owner_refs = (
        {selected: selected.partition("#")[0]}
        if receipt["work_ref"].startswith("file:")
        else {}
    )

    def closure(refs: set[str]) -> set[str]:
        retained: set[str] = set()
        visited: set[str] = set()
        pending = list(refs)
        while pending:
            identity = pending.pop()
            if identity in visited:
                continue
            visited.add(identity)
            source_ref = owner_refs.get(identity, identity)
            if source_ref not in by_ref:
                raise ValueError(
                    f"Unresolved required dependency {identity}; "
                    "capture its exact owner/evidence "
                    "or explicitly revise the work contract before handoff"
                )
            retained.add(source_ref)
            pending.extend(dependencies.get(identity, set()))
            if source_ref != identity:
                pending.append(source_ref)
        return retained

    required = closure({selected} | {item["ref"] for item in evidence if item["mandatory"]})
    if any(by_ref[ref]["projection"] != "exact" for ref in required):
        raise ValueError(
            "Required deciding evidence is redacted or incomplete; an exact "
            "handoff cannot be packed"
        )
    base = {
        "schema": SCHEMA,
        "budget": budget,
        "project_id": receipt["project_id"],
        "work_ref": receipt["work_ref"],
        "assessment_id": receipt["id"],
        "assessment_digest": receipt["digest"],
        "method_digest": receipt["method_digest"],
        "method_revision": receipt["method_revision"],
        "source_versions": receipt["source_versions"],
        "review": receipt["review"],
        "limits": receipt["limits"],
        "metadata": {key: value for key, value in snapshot.items() if key != "evidence"},
        "assessment": {
            key: receipt[key]
            for key in (
                "findings",
                "states",
                "distinctions",
                "workstreams",
                "accounting_partitions",
                "learning_lineage",
            )
        },
    }

    def build(admitted: set[str]) -> tuple[dict, bytes]:
        packet = {
            **base,
            "evidence": [item for item in evidence if item["ref"] in admitted],
            "omissions": [
                {
                    "path": item["ref"],
                    "reason": "incomplete optional projection"
                    if item["projection"] != "exact"
                    else "transport budget or dependency closure",
                    "sha256": item["source_version"]["sha256"],
                    "mandatory": False,
                }
                for item in evidence
                if item["ref"] not in admitted
            ],
        }
        return packet, _seal(packet)

    admitted = set(required)
    packet, raw = build(admitted)
    minimum = len(raw)
    if minimum > budget:
        return {
            "ready": False,
            "required_bytes": minimum,
            "budget": budget,
            ("reason"): (
                "Mandatory envelope exceeds transport budget; increase budget, use"
                " lossless evidence, or explicitly revise the work contract"
            ),
        }, raw
    for item in evidence:
        if item["ref"] in admitted:
            continue
        try:
            candidate = closure(admitted | {item["ref"]})
        except ValueError:
            continue  # An optional dependency group can be omitted as a whole.
        if any(by_ref[ref]["projection"] != "exact" for ref in candidate):
            continue
        candidate_packet, candidate_raw = build(candidate)
        if len(candidate_raw) <= budget:
            admitted, packet, raw = candidate, candidate_packet, candidate_raw
    return {
        "ready": True,
        "required_bytes": minimum,
        "bytes": len(raw),
        "budget": budget,
        "packet": packet,
    }, raw


def preview_handoff(project: Path, work_ref: str, budget: int = DEFAULT_BUDGET) -> dict:
    _budget(budget)
    project = project.expanduser().resolve(strict=True)
    try:
        receipt = _latest(project, work_ref)
        result, _ = _envelope(receipt, budget)
        return result
    except ValueError as exc:
        return {"ready": False, "budget": budget, "reason": str(exc)}


def _output_path(project: Path, output: str | Path) -> Path:
    requested = Path(output).expanduser()
    path = requested if requested.is_absolute() else project / requested
    if ".." in path.parts or any(
        DENIED.search(part) or part in {".git", ".ssh", ".aws", "node_modules", ".counterfoil"}
        for part in path.parts
    ):
        raise ValueError("Secret, state or excluded output path refused")
    for ancestor in (path, *path.parents):
        if ancestor.is_symlink():
            raise ValueError("Symlink output path refused")
    if path.name in {"AGENTS.md", "CLAUDE.md", "GEMINI.md"} or path.suffix != ".json":
        raise ValueError("Choose a new JSON handoff path, not a native instruction file")
    if path.exists():
        raise ValueError("Existing destinations are preserved; choose a new handoff filename")
    if not path.parent.is_dir():
        raise ValueError("Output parent must already exist")
    return path


def pack_handoff(
    project: Path, work_ref: str, output: str | Path, budget: int = DEFAULT_BUDGET
) -> dict:
    _budget(budget)
    project = project.expanduser().resolve(strict=True)
    # Review/method changes serialize with the final source check and commit.
    with project_lock(project):
        receipt = _latest(project, work_ref)
        result, raw = _envelope(receipt, budget)
        if not result["ready"]:
            raise ValueError(result["reason"] + f" ({result['required_bytes']} bytes required)")
        path = _output_path(project, output)
        fd, temporary = tempfile.mkstemp(prefix=".counterfoil-handoff-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            assert_fresh(project, receipt["id"])
            _output_path(project, output)
            os.link(
                temporary, path
            )  # Atomic creation; concurrent destinations never overwritten.
        finally:
            os.unlink(temporary)
    return {
        "schema": SCHEMA,
        "path": str(path),
        "bytes": len(raw),
        "digest": result["packet"]["digest"],
        "assessment_id": receipt["id"],
        "review": receipt["review"],
    }


def verify_handoff(project: Path, packet_path: str | Path, work_ref: str | None = None) -> dict:
    project = project.expanduser().resolve(strict=True)
    path = Path(packet_path).expanduser()
    if not path.is_absolute():
        path = project / path
    if any(DENIED.search(part) for part in path.parts):
        raise ValueError("Secret handoff path refused")
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("Symlink handoff refused")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BUDGET + 1)
    if len(raw) > MAX_BUDGET:
        raise ValueError("Handoff exceeds maximum byte bound")
    try:
        packet = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Malformed bounded handoff JSON") from exc
    if not isinstance(packet, dict) or packet.get("schema") != SCHEMA:
        raise ValueError("Unsupported handoff envelope")
    _budget(packet.get("budget"))
    if work_ref is not None and packet.get("work_ref") != work_ref:
        raise ValueError("Handoff work identity mismatch")
    receipt = _latest(project, packet.get("work_ref"))
    result, expected = _envelope(receipt, packet["budget"])
    if not result["ready"] or raw != expected:
        raise ValueError(
            "Handoff content, exact bytes, omissions, current review or identity mismatch"
        )
    return {
        "valid": True,
        "schema": SCHEMA,
        "project_id": receipt["project_id"],
        "work_ref": receipt["work_ref"],
        "bytes": len(raw),
        "digest": packet["digest"],
        "review": receipt["review"],
    }
