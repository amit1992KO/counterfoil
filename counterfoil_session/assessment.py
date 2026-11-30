"""Shared evidence assessments and explicit version-bound review receipts.

These tables hold Counterfoil metadata only. Domain owners, legacy reviews and primitive
schema version 1 are preserved. A local reviewer name is an assertion, not auth.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .assessment_rules import evaluate
from .assessment_sources import (
    ProjectTarget,
    assessment_input_template,
    digest,
    encoded,
    identity,
    inspect_work,
    list_assessment_inputs,
    list_work,
    owner_manifest,
    owner_store,
    project_root,
    work_listing,
)
from .project import project_lock
from .store import now

__all__ = [
    "assessment_input_template",
    "list_work",
    "work_listing",
    "list_assessment_inputs",
    "inspect_work",
    "assess",
    "assessment_history",
    "read_assessment",
    "review_assessment",
    "assert_fresh",
]
SCHEMA = "counterfoil-assessment-v1"
MAX_RECEIPT_BYTES = 14_000_000
VERDICTS = {"accepted", "accepted-with-gaps", "returned", "rejected"}
ID = re.compile(r"assessment:[a-f0-9]{32}")
DYNAMIC = {"review", "stale", "stale_reasons", "persisted"}


def receipt_digest(receipt: dict) -> str:
    return digest({k: v for k, v in receipt.items() if k not in DYNAMIC | {"digest"}})


@contextmanager
def _connection(project: ProjectTarget, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    manifest = owner_manifest(project)
    # The assessment database must always be Counterfoil's metadata DB, never a bound owner.
    if manifest.get("database", ".counterfoil/state/work.db") != ".counterfoil/state/work.db":
        raise ValueError(
            "Assessment persistence requires the dedicated .counterfoil/state/work.db"
        )
    store = owner_store(project)
    with store._connect(readonly=not write) as db:
        if write:
            db.execute("BEGIN IMMEDIATE")
        store._identity(db)
        if write:
            db.execute(
                "CREATE TABLE IF NOT EXISTS counterfoil_assessments (id TEXT PRIMARY "
                "KEY, project_id TEXT NOT NULL, work_ref TEXT NOT NULL, "
                "created_at TEXT NOT NULL, digest TEXT NOT NULL, receipt TEXT NOT "
                "NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS counterfoil_assessment_reviews "
                "(assessment_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
                "digest TEXT NOT NULL, receipt TEXT NOT NULL)"
            )
        yield db


def _has_tables(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='counterfoil_assessments'"
        ).fetchone()
        is not None
    )


def _load(db: sqlite3.Connection, project_id: str, assessment_id: str) -> dict:
    if not isinstance(assessment_id, str) or not ID.fullmatch(assessment_id):
        raise ValueError("Invalid assessment ID")
    row = (
        db.execute(
            "SELECT project_id,digest,receipt FROM counterfoil_assessments WHERE id=?",
            (assessment_id,),
        ).fetchone()
        if _has_tables(db)
        else None
    )
    if row is None or row["project_id"] != project_id:
        raise ValueError("Assessment not found in this project")
    if len(row["receipt"].encode()) > MAX_RECEIPT_BYTES:
        raise ValueError("Saved assessment exceeds receipt bound")
    receipt = json.loads(row["receipt"])
    if (
        receipt.get("project_id") != project_id
        or receipt.get("id") != assessment_id
        or receipt.get("digest") != row["digest"]
        or receipt_digest(receipt) != row["digest"]
    ):
        raise ValueError("Assessment receipt integrity or project identity mismatch")
    receipt.update(persisted=True, review=None)
    has_reviews = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='counterfoil_assessment_reviews'"
    ).fetchone()
    review_row = (
        db.execute(
            (
                "SELECT project_id,digest,receipt FROM counterfoil_assessment_reviews "
                "WHERE assessment_id=?"
            ),
            (assessment_id,),
        ).fetchone()
        if has_reviews
        else None
    )
    if review_row:
        if len(review_row["receipt"].encode()) > MAX_RECEIPT_BYTES:
            raise ValueError("Saved review exceeds receipt bound")
        review = json.loads(review_row["receipt"])
        if (
            review_row["project_id"] != project_id
            or digest(review) != review_row["digest"]
            or review.get("assessment_digest") != receipt["digest"]
            or review.get("assessment_id") != assessment_id
            or review.get("project_id") != project_id
            or review.get("source_versions") != receipt["source_versions"]
            or review.get("method_digest") != receipt["method_digest"]
        ):
            raise ValueError("Review integrity or assessment binding mismatch")
        receipt["review"] = review
    return receipt


def _freshness(project: ProjectTarget, receipt: dict) -> list[str]:
    try:
        current = identity(project)
        if current["project_id"] != receipt["project_id"]:
            return ["Project identity changed"]
        if (
            current["method_digest"] != receipt["method_digest"]
            or current["method_revision"] != receipt["method_revision"]
        ):
            return ["Project method or mappings changed"]
        inspected = inspect_work(
            project,
            receipt["work_ref"],
            sources=receipt["snapshot"]["source_specs"],
            input_file=receipt["snapshot"].get("input_file"),
        )
        if inspected["source_versions"] != receipt["source_versions"]:
            return ["Work evidence, related record membership, or source versions changed"]
    except (ValueError, OSError, sqlite3.DatabaseError) as exc:
        return [str(exc)]
    return []


def assert_fresh(project: ProjectTarget, receipt_or_id: dict | str) -> dict:
    """Return an integrity-checked fresh receipt, or raise before review/handoff reuse."""
    if isinstance(project, Path):
        project = project_root(project)
    receipt = (
        read_assessment(project, receipt_or_id)
        if isinstance(receipt_or_id, str)
        else receipt_or_id
    )
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != SCHEMA
        or receipt_digest(receipt) != receipt.get("digest")
    ):
        raise ValueError("Assessment integrity mismatch")
    if receipt.get("review") is not None:
        with _connection(project) as db:
            saved = _load(db, receipt["project_id"], receipt["id"])
        if saved["review"] != receipt["review"]:
            raise ValueError("Review does not match the persisted explicit decision")
    reasons = _freshness(project, receipt)
    if reasons:
        raise ValueError("Stale assessment: " + "; ".join(reasons))
    return {**receipt, "stale": False, "stale_reasons": []}


def assess(
    project: ProjectTarget,
    work_ref: str,
    *,
    sources: list[dict] | None = None,
    persist: bool = True,
    input_file: str | Path | None = None,
) -> dict:
    if isinstance(project, Path):
        project = project_root(project)
    snapshot = inspect_work(project, work_ref, sources=sources, input_file=input_file)
    result = evaluate(snapshot)
    receipt = {
        "schema": SCHEMA,
        "id": "assessment:" + uuid.uuid4().hex,
        "created_at": now(),
        "project_id": snapshot["project_id"],
        "work_ref": work_ref,
        "method_digest": snapshot["method_digest"],
        "method_revision": snapshot["method_revision"],
        "source_versions": snapshot["source_versions"],
        "coverage": snapshot["coverage"],
        **result,
        "limits": [
            *snapshot["limits"],
            (
                "Structural checks do not establish six-workstream semantic "
                "certification or authorize external actions."
            ),
            (
                "A dated trace verification assertion is not a new remote check "
                "or artifact acceptance."
            ),
        ],
        "snapshot": snapshot,
    }
    receipt["digest"] = receipt_digest(receipt)
    raw = encoded(receipt)
    if len(raw) > MAX_RECEIPT_BYTES:
        raise ValueError("Assessment exceeds 14 MB receipt bound")
    if persist:
        if not snapshot["adopted"]:
            raise ValueError(
                "Assessment persistence requires explicit project adoption; use "
                "persist=False for a read-only pilot"
            )
        with project_lock(project_root(project)), _connection(project, write=True) as db:
            assert_fresh(project, receipt)
            db.execute(
                "INSERT INTO counterfoil_assessments VALUES (?, ?, ?, ?, ?, ?)",
                (
                    receipt["id"],
                    receipt["project_id"],
                    work_ref,
                    receipt["created_at"],
                    receipt["digest"],
                    raw.decode(),
                ),
            )
    return {
        **receipt,
        "persisted": persist,
        "review": None,
        "stale": False,
        "stale_reasons": [],
    }


def assessment_history(project: ProjectTarget, work_ref: str) -> list[dict]:
    if isinstance(project, Path):
        project = project_root(project)
    # Validate the work ref even if no receipt database exists; reads never adopt.
    snapshot = inspect_work(project, work_ref, sources=[])
    if not snapshot["adopted"] or not owner_store(project).path.exists():
        return []
    with _connection(project) as db:
        if not _has_tables(db):
            return []
        rows = db.execute(
            (
                "SELECT id FROM counterfoil_assessments WHERE project_id=? AND "
                "work_ref=? ORDER BY created_at DESC,id DESC LIMIT 101"
            ),
            (snapshot["project_id"], work_ref),
        ).fetchall()
        if len(rows) > 100:
            raise ValueError("History exceeds 100 assessments; explicit archival is required")
        receipts = [_load(db, snapshot["project_id"], row["id"]) for row in rows]
    result = []
    for receipt in receipts:
        reasons = _freshness(project, receipt)
        result.append(
            {
                k: receipt[k]
                for k in (
                    "id",
                    "created_at",
                    "digest",
                    "project_id",
                    "work_ref",
                    "method_revision",
                    "review",
                    "findings",
                )
            }
            | {"stale": bool(reasons), "stale_reasons": reasons}
        )
    return result


def read_assessment(project: ProjectTarget, assessment_id: str) -> dict:
    if isinstance(project, Path):
        project = project_root(project)
    context = identity(project)
    if not context["adopted"]:
        raise ValueError("No persisted assessments in an unadopted project")
    with _connection(project) as db:
        receipt = _load(db, context["project_id"], assessment_id)
    reasons = _freshness(project, receipt)
    return {**receipt, "stale": bool(reasons), "stale_reasons": reasons}


def review_assessment(
    project: ProjectTarget,
    assessment_id: str,
    verdict: str,
    reviewer: str,
    rationale: str,
    *,
    expected_digest: str,
) -> dict:
    if isinstance(project, Path):
        project = project_root(project)
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        raise ValueError("Invalid explicit review verdict")
    for label, value, limit in (("reviewer", reviewer, 200), ("rationale", rationale, 8000)):
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"A nonblank bounded {label} is required")
    if not isinstance(expected_digest, str) or not re.fullmatch(
        r"[a-f0-9]{64}", expected_digest
    ):
        raise ValueError("The exact expected assessment digest is required")
    # Explicit adoption is checked before a lock can create any directories.
    context = identity(project)
    if not context["adopted"]:
        raise ValueError("Review persistence requires explicit project adoption")
    with project_lock(project_root(project)), _connection(project, write=True) as db:
        receipt = _load(db, context["project_id"], assessment_id)
        if receipt["digest"] != expected_digest:
            raise ValueError(
                "Expected assessment digest mismatch; reload the selected assessment"
            )
        assert_fresh(project, receipt)
        if receipt["review"] is not None:
            raise ValueError(
                "Assessment already reviewed; create a new assessment for a subsequent decision"
            )
        unresolved = [f for f in receipt["findings"] if f["severity"] in {"error", "question"}]
        if verdict == "accepted" and unresolved:
            raise ValueError(
                "Unqualified acceptance is blocked by contradictions or material "
                "unknown questions"
            )
        limits = []
        if verdict == "accepted-with-gaps":
            # Nonblank rationale names the qualification, while exact findings survive intact.
            limits = [
                rationale.strip(),
                *[f["message"] for f in unresolved],
                *receipt["limits"],
            ]
        review = {
            "schema": "counterfoil-assessment-review-v1",
            "id": "review:" + uuid.uuid4().hex,
            "assessment_id": assessment_id,
            "assessment_digest": expected_digest,
            "project_id": receipt["project_id"],
            "work_ref": receipt["work_ref"],
            "method_digest": receipt["method_digest"],
            "method_revision": receipt["method_revision"],
            "source_versions": receipt["source_versions"],
            "verdict": verdict,
            "reviewer": reviewer.strip(),
            "rationale": rationale.strip(),
            "created_at": now(),
            "limits": limits,
            "unresolved_findings": unresolved,
            "authorization": "Review assertion only; no external-action permission granted",
        }
        raw = encoded(review)
        if len(raw) > MAX_RECEIPT_BYTES:
            raise ValueError("Review exceeds receipt bound")
        db.execute(
            "INSERT INTO counterfoil_assessment_reviews VALUES (?, ?, ?, ?)",
            (assessment_id, receipt["project_id"], digest(review), raw.decode()),
        )
    return review
