"""Durable records and mechanical use checks, distinct from semantic judgment."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROLES = {"raw_history", "working_context", "persistent_state", "knowledge", "artifact"}
KINDS = {
    "source",
    "claim",
    "assessment",
    "criterion",
    "check",
    "adjudication",
    "delivery",
    "work",
    "domain",
    "observation",
    "warrant",
    "uncertainty",
    "artifact",
    "action",
    "frontier",
    "learning",
    "authorization",
}
STATUSES = {
    "observed",
    "reported",
    "computed",
    "derived",
    "inferred",
    "assumed",
    "grounded",
    "bounded",
    "contested",
    "superseded",
    "unknown",
    "inconclusive",
    "ungrounded",
    "candidate",
    "deprecated",
    "open",
    "resolved",
    "prepared",
    "authorized",
}
USES = {"explore", "report", "publish", "execute", "reuse"}
CONCERNS = {
    "source": ("WS00", "WS02", "WS03", "WS04"),
    "claim": ("WS00", "WS01", "WS02", "WS03", "WS04"),
    "assessment": ("WS00", "WS01", "WS02", "WS05"),
    "criterion": ("WS00", "WS01", "WS02"),
    "check": ("WS00", "WS01", "WS02", "WS03"),
    "adjudication": ("WS00", "WS01", "WS02"),
    "delivery": ("WS00", "WS01", "WS04"),
    "work": ("WS00", "WS01", "WS04"),
    "domain": ("WS00", "WS01", "WS02", "WS05"),
    "observation": ("WS00", "WS02", "WS03", "WS04"),
    "warrant": ("WS00", "WS01", "WS02", "WS03"),
    "uncertainty": ("WS00", "WS01", "WS02"),
    "artifact": ("WS00", "WS01", "WS04"),
    "action": ("WS00", "WS01", "WS04"),
    "frontier": ("WS00", "WS02", "WS04"),
    "learning": ("WS00", "WS02", "WS04", "WS05"),
    "authorization": ("WS00", "WS01"),
}


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Timestamps must include a timezone")
    return parsed.astimezone(UTC)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def nonempty(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


@dataclass(frozen=True, order=True)
class Ref:
    id: str
    revision: int

    def __post_init__(self) -> None:
        nonempty(self.id, "reference id")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("Reference revision must be a positive integer")

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "revision": self.revision}


@dataclass(frozen=True)
class Record:
    id: str
    revision: int
    work_id: str
    kind: str
    roles: tuple[str, ...]
    status: str
    provenance: tuple[str, ...]
    scope: tuple[str, ...]
    dependencies: tuple[Ref, ...]
    payload_json: str
    recorded_at: str

    @property
    def ref(self) -> Ref:
        return Ref(self.id, self.revision)

    @property
    def payload(self) -> dict[str, Any]:
        # Callers receive a copy; nested mutation cannot rewrite a frozen record.
        return json.loads(self.payload_json)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "revision": self.revision,
            "work_id": self.work_id,
            "kind": self.kind,
            "roles": list(self.roles),
            "status": self.status,
            "provenance": list(self.provenance),
            "scope": list(self.scope),
            "dependencies": [ref.as_dict() for ref in self.dependencies],
            "payload": self.payload,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, body: dict[str, Any]) -> Record:
        return cls(
            id=body["id"],
            revision=body["revision"],
            work_id=body["work_id"],
            kind=body["kind"],
            roles=tuple(body["roles"]),
            status=body["status"],
            provenance=tuple(body["provenance"]),
            scope=tuple(body["scope"]),
            dependencies=tuple(Ref(**ref) for ref in body["dependencies"]),
            payload_json=canonical(body["payload"]),
            recorded_at=body["recorded_at"],
        )


def validate(body: dict[str, Any], *, host_authority: bool = False) -> None:
    required = {
        "id",
        "work_id",
        "kind",
        "roles",
        "status",
        "provenance",
        "scope",
        "dependencies",
        "payload",
    }
    if set(body) != required:
        raise ValueError(f"Record fields must be exactly {sorted(required)}")
    for field in ("id", "work_id", "kind", "status"):
        nonempty(body[field], field)
    if body["kind"] not in KINDS or body["status"] not in STATUSES:
        raise ValueError("Unknown record kind or epistemic status")
    if body["kind"] == "authorization" and not host_authority:
        raise ValueError("Model proposals cannot mint operator authorization")
    for field in ("roles", "scope", "provenance"):
        values = body[field]
        if not isinstance(values, list) or not values:
            raise ValueError(f"{field} must be a nonempty list")
        for value in values:
            nonempty(value, field)
        if len(set(values)) != len(values):
            raise ValueError(f"Duplicate {field}")
    if not set(body["roles"]) <= ROLES:
        raise ValueError("Roles must be drawn from the five WS00 primitives")
    if not isinstance(body["dependencies"], list):
        raise ValueError("dependencies must be a list")
    refs = tuple(Ref(**ref) for ref in body["dependencies"])
    if len(set(refs)) != len(refs) or any(ref.id == body["id"] for ref in refs):
        raise ValueError("Dependencies must be distinct and cannot point to self")
    payload = body["payload"]
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    canonical(body)
    kind = body["kind"]
    if "knowledge" in body["roles"] and kind != "learning":
        raise ValueError(
            "This reference represents Knowledge through validated learning records"
        )
    if kind == "work":
        if body["id"] != body["work_id"]:
            raise ValueError("A work root must use its own work identity")
        for field in ("title", "outcome", "operative_interpretation"):
            nonempty(payload.get(field), field)
    if kind == "observation":
        if "raw_history" not in body["roles"]:
            raise ValueError("Observations must retain the raw_history role")
        if body["status"] not in {"observed", "reported", "computed", "derived", "unknown"}:
            raise ValueError("An observation cannot silently become a grounded claim")
        instant(payload["observed_at"])
        nonempty(payload.get("process"), "observation process")
        if "world_time" not in payload:
            raise ValueError("world_time must be supplied explicitly, including null")
        if payload["world_time"] is not None:
            nonempty(payload.get("world_time_basis"), "world_time_basis")
        if "max_age_seconds" in payload:
            if type(payload["max_age_seconds"]) is not int or payload["max_age_seconds"] < 0:
                raise ValueError("max_age_seconds must be a nonnegative integer")
    if kind in {"warrant", "learning"}:
        uses = payload.get("permitted_uses", [])
        if not isinstance(uses, list) or not set(uses) <= USES:
            raise ValueError("Invalid permitted_uses")
        if not isinstance(payload.get("conditions", {}), dict):
            raise ValueError("conditions must be an object")
    if kind == "warrant":
        if body["status"] not in {
            "grounded",
            "bounded",
            "inconclusive",
            "ungrounded",
            "contested",
        }:
            raise ValueError("Invalid warrant result")
        nonempty(payload.get("purpose"), "purpose of certainty")
        nonempty(payload.get("rationale"), "evidence-to-claim warrant")
        if body["status"] in {"grounded", "bounded", "inconclusive"} and not refs:
            raise ValueError("A usable warrant requires evidence dependencies")
        if body["status"] == "bounded" and not payload.get("conditions"):
            raise ValueError("A bounded warrant needs explicit conditions")
        if payload.get("claim_kind") == "causal":
            trace = payload.get("causal_trace", {})
            for field in ("mechanism", "alternatives", "discriminating_evidence", "limits"):
                if not trace.get(field):
                    raise ValueError(
                        f"Causal use needs trace.{field}; fields do not prove soundness"
                    )
    if kind == "uncertainty":
        nonempty(payload.get("purpose"), "purpose of certainty")
        if body["status"] not in {"open", "bounded", "resolved", "inconclusive"}:
            raise ValueError("Invalid uncertainty state")
        if not isinstance(payload.get("blocks_uses", []), list):
            raise ValueError("blocks_uses must be a list")
        if not set(payload.get("blocks_uses", [])) <= USES:
            raise ValueError("Unknown blocked use")
    if kind == "learning":
        if type(payload.get("promoted")) is not bool:
            raise ValueError("Learning must explicitly declare promotion status")
        if payload["promoted"]:
            if body["status"] not in {
                "grounded",
                "bounded",
                "contested",
                "deprecated",
                "superseded",
            }:
                raise ValueError(
                    "Promoted learning needs a justified or explicitly withdrawn status"
                )
            if "knowledge" not in body["roles"] or not refs or not payload.get("conditions"):
                raise ValueError(
                    "Promotion requires Knowledge role, evidence, and transfer conditions"
                )
            for field in ("validation_basis", "authority", "defeaters"):
                if not payload.get(field):
                    raise ValueError(f"Promoted learning needs {field}")
        elif "knowledge" in body["roles"]:
            raise ValueError("A learning candidate has not earned the Knowledge role")
    if kind == "action":
        shape = payload.get("shape", {})
        for field in ("operation", "target"):
            nonempty(shape.get(field), f"shape.{field}")
        if not isinstance(shape.get("parameters"), dict):
            raise ValueError("shape.parameters must specify the exact proposed payload")
        if not refs:
            raise ValueError("Action readiness requires material evidence dependencies")
    from .grounding import validate_shape

    validate_shape(body, host_authority=host_authority)


class Store:
    """Trusted local store. Application history is append-preserving, not tamper-proof."""

    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(path), isolation_level=None, timeout=5)
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS metadata(version INTEGER NOT NULL);
            INSERT INTO metadata SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM metadata);
            CREATE TABLE IF NOT EXISTS events(
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL, revision INTEGER NOT NULL,
                write_key TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL,
                body TEXT NOT NULL, UNIQUE(id, revision)
            );
            CREATE TABLE IF NOT EXISTS heads(id TEXT PRIMARY KEY, revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS simulations(
                action_hash TEXT PRIMARY KEY, receipt TEXT NOT NULL
            );
        """)
        if self.connection.execute("SELECT version FROM metadata").fetchone() != (1,):
            raise ValueError("Unsupported store version")

    def close(self) -> None:
        self.connection.close()

    def get(self, identity: str, revision: int | None = None) -> Record:
        if revision is None:
            row = self.connection.execute(
                "SELECT e.body FROM events e JOIN heads h ON e.id=h.id "
                "AND e.revision=h.revision WHERE e.id=?",
                (identity,),
            ).fetchone()
        else:
            row = self.connection.execute(
                "SELECT body FROM events WHERE id=? AND revision=?",
                (identity, revision),
            ).fetchone()
        if row is None:
            raise KeyError(f"Missing record {identity}@{revision or 'current'}")
        return Record.from_dict(json.loads(row[0]))

    def current(self, work_id: str | None = None) -> tuple[Record, ...]:
        rows = self.connection.execute(
            "SELECT e.body FROM events e JOIN heads h ON e.id=h.id "
            "AND e.revision=h.revision ORDER BY e.sequence"
        ).fetchall()
        records = tuple(Record.from_dict(json.loads(row[0])) for row in rows)
        return tuple(r for r in records if work_id is None or r.work_id == work_id)

    def history(self) -> tuple[Record, ...]:
        return tuple(
            Record.from_dict(json.loads(row[0]))
            for row in self.connection.execute("SELECT body FROM events ORDER BY sequence")
        )

    def receipts(self, work_id: str | None = None) -> tuple[dict[str, Any], ...]:
        """Read historical simulation outcomes independently of current authority."""
        values = tuple(
            json.loads(row[0])
            for row in self.connection.execute("SELECT receipt FROM simulations ORDER BY rowid")
        )
        return tuple(
            value
            for value in values
            if work_id is None
            or self.get(value["action"]["id"], value["action"]["revision"]).work_id == work_id
        )

    def closure(self, target: Ref) -> tuple[Record, ...]:
        visited: set[Ref] = set()
        pending = [target]
        records = []
        while pending:
            ref = pending.pop()
            if ref in visited:
                continue
            visited.add(ref)
            record = self.get(ref.id, ref.revision)
            records.append(record)
            pending.extend(record.dependencies)
        return tuple(records)

    def commit(
        self,
        body: dict[str, Any],
        *,
        expected: int,
        key: str,
        read_versions: tuple[Ref, ...] = (),
        now: str | None = None,
    ) -> Record:
        validate(body)
        return self._commit(body, expected, key, read_versions, now or utc_now())

    def _commit(
        self,
        body: dict[str, Any],
        expected: int,
        key: str,
        read_versions: tuple[Ref, ...],
        now: str,
    ) -> Record:
        nonempty(key, "idempotency key")
        if type(expected) is not int or expected < 0:
            raise ValueError("expected revision must be a nonnegative integer")
        instant(now)
        # Detach caller-owned input and reject non-JSON values before entering a transaction.
        body = json.loads(canonical(body))
        fingerprint = hashlib.sha256(
            canonical(
                {
                    "body": body,
                    "expected": expected,
                    "read_versions": [ref.as_dict() for ref in read_versions],
                }
            ).encode()
        ).hexdigest()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            prior = self.connection.execute(
                "SELECT request_hash, body FROM events WHERE write_key=?",
                (key,),
            ).fetchone()
            if prior:
                if prior[0] != fingerprint:
                    raise ValueError("Idempotency key reused with different content")
                self.connection.execute("COMMIT")
                return Record.from_dict(json.loads(prior[1]))
            head = self.connection.execute(
                "SELECT revision FROM heads WHERE id=?",
                (body["id"],),
            ).fetchone()
            actual = head[0] if head else 0
            if actual != expected:
                raise ValueError(f"Revision conflict: expected {expected}, current {actual}")
            if head:
                old = self.get(body["id"])
                if old.work_id != body["work_id"] or old.kind != body["kind"]:
                    raise ValueError("Revision cannot change record identity, work, or kind")
                if old.kind == "work" and (
                    (old.payload.get("grounding") == "claims-v1")
                    != (body["payload"].get("grounding") == "claims-v1")
                ):
                    raise ValueError("Work grounding mode is immutable; create successor work")
                if old.kind == "work" and old.payload.get("grounding") == "claims-v1":
                    for field in ("grounding", "domain_id", "deliverables"):
                        if body["payload"].get(field) != old.payload.get(field):
                            raise ValueError("A grounded work contract cannot be downgraded")
            if body["kind"] != "work":
                if self.get(body["work_id"]).kind != "work":
                    raise ValueError("work_id must identify a work root")
            dependencies = tuple(Ref(**ref) for ref in body["dependencies"])
            for ref in (*dependencies, *read_versions):
                if self.get(ref.id).revision != ref.revision:
                    raise ValueError(
                        f"Read conflict: {ref.id}@{ref.revision} is no longer current"
                    )
            for ref in dependencies:
                source_work = self.get(self.get(ref.id, ref.revision).work_id)
                target_work = (
                    body if body["kind"] == "work" else self.get(body["work_id"]).as_dict()
                )
                source_strict = source_work.payload.get("grounding") == "claims-v1"
                target_strict = target_work["payload"].get("grounding") == "claims-v1"
                if source_strict != target_strict:
                    raise ValueError("Material dependencies cannot cross grounding contracts")
                if any(record.id == body["id"] for record in self.closure(ref)):
                    raise ValueError("Material dependency would introduce an identity cycle")
            from .grounding import validate_links

            validate_links(self, body)
            record = Record.from_dict({**body, "revision": expected + 1, "recorded_at": now})
            encoded = canonical(record.as_dict())
            self.connection.execute(
                "INSERT INTO events(id,revision,write_key,request_hash,body) VALUES(?,?,?,?,?)",
                (record.id, record.revision, key, fingerprint, encoded),
            )
            self.connection.execute(
                "INSERT INTO heads(id,revision) VALUES(?,?) "
                "ON CONFLICT(id) DO UPDATE SET revision=excluded.revision",
                (record.id, record.revision),
            )
            self.connection.execute("COMMIT")
            return record
        except BaseException:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def impact(self, identity: str) -> tuple[str, ...]:
        self.get(identity)
        touched = {identity}
        records = self.current()
        while True:
            more = {r.id for r in records if any(d.id in touched for d in r.dependencies)}
            if more <= touched:
                return tuple(sorted(touched - {identity}))
            touched.update(more)


@dataclass(frozen=True)
class Gate:
    allowed: bool
    reasons: tuple[str, ...]
    caveat: str = (
        "Mechanical eligibility only, not authorization or proof of semantic soundness."
    )

    def as_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "reasons": list(self.reasons), "caveat": self.caveat}


def gate_v2_record(
    record: dict[str, Any],
    use: str,
    *,
    current_evidence: bool,
    context: dict[str, Any] | None = None,
) -> Gate:
    """Mechanically gate a v2 record without treating classification as authority."""
    from counterfoil_session.runtime_records import validate_v2_record

    value = validate_v2_record(record)
    if use not in USES:
        raise ValueError(f"Unknown intended use: {use}")
    reasons: list[str] = []
    if not current_evidence:
        reasons.append("Current evidence is required for this requested use")
    permitted = value["body"].get("permitted_uses", [])
    if not isinstance(permitted, list) or use not in permitted:
        reasons.append(f"Record does not permit requested use {use}")
    supplied = context or {}
    for key, required in value["applicability"].items():
        if key not in supplied or canonical(supplied[key]) != canonical(required):
            reasons.append(f"Unmet applicability condition {key}={required!r}")
    return Gate(not reasons, tuple(reasons))


def migrate_v1_record(record: Record, *, runtime_id: str) -> dict[str, Any]:
    """Map one immutable kernel v1 record without laundering its historical status."""
    from counterfoil_session.runtime_records import validate_v2_record

    if not isinstance(record, Record):
        raise ValueError("A legacy kernel Record is required")
    return validate_v2_record(
        {
            "id": record.id,
            "revision": record.revision,
            "recorded_at": record.recorded_at,
            "runtime_id": runtime_id,
            "scope": "project-common",
            "semantic_class": "knowledge" if record.kind == "learning" else "information",
            "provenance": list(record.provenance),
            "applicability": {},
            "uncertainty": ["Legacy status did not establish current truth or authority"],
            "corrections": [],
            "legacy": {
                "schema": "counterfoil-kernel-record-v1",
                "status": record.status,
                "body": record.as_dict(),
            },
            "body": {
                "kind": record.kind,
                "source_record": f"{record.id}@{record.revision}",
            },
        }
    )


class Harness:
    def __init__(self, store: Store):
        self.store = store

    def gate(
        self,
        target: Ref,
        use: str,
        *,
        now: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> Gate:
        if use not in USES:
            raise ValueError(f"Unknown intended use: {use}")
        current_time = instant(now or utc_now())
        context = context or {}
        reasons: list[str] = []
        records = self.store.closure(target)
        work = self.store.get(self.store.get(target.id, target.revision).work_id)
        if work.payload.get("grounding") == "claims-v1":
            from .grounding import evaluate

            return evaluate(self.store, target, use, now or utc_now(), context)
        has_warrant = False
        for record in records:
            label = f"{record.id}@{record.revision}"
            p = record.payload
            if self.store.get(record.id).revision != record.revision:
                reasons.append(f"{label}: superseded material dependency requires reassessment")
            if record.status in {"contested", "superseded", "deprecated"}:
                reasons.append(f"{label}: {record.status}")
            if record.kind == "observation":
                observed = instant(p["observed_at"])
                if observed > current_time:
                    reasons.append(f"{label}: observation time lies in the future")
                age_limit = p.get("max_age_seconds")
                if (
                    age_limit is not None
                    and (current_time - observed).total_seconds() > age_limit
                ):
                    reasons.append(
                        f"{label}: re-observation required for the declared freshness policy"
                    )
            if record.kind == "uncertainty" and record.status != "resolved":
                if use in p.get("blocks_uses", []):
                    reasons.append(f"{label}: unresolved condition blocks {use}")
            if record.kind in {"warrant", "learning"}:
                if record.kind == "warrant":
                    has_warrant = True
                    if record.status not in {"grounded", "bounded", "inconclusive"}:
                        reasons.append(f"{label}: warrant is {record.status}")
                if record.kind == "learning":
                    if not p.get("promoted"):
                        reasons.append(f"{label}: learning candidate has no reusable authority")
                    if record.status not in {"grounded", "bounded"}:
                        reasons.append(f"{label}: learning status does not permit reuse")
                if use not in p.get("permitted_uses", []):
                    reasons.append(f"{label}: evidence does not permit {use}")
                for key, required in p.get("conditions", {}).items():
                    if key not in context or canonical(context[key]) != canonical(required):
                        reasons.append(
                            f"{label}: unmet applicability condition {key}={required!r}"
                        )
        if use != "explore" and not has_warrant:
            reasons.append("This intended use needs an explicit evidence-to-claim warrant")
        return Gate(not reasons, tuple(dict.fromkeys(reasons)))

    def stability(self, earlier: Ref, later: Ref) -> str:
        a, b = (
            self.store.get(earlier.id, earlier.revision),
            self.store.get(later.id, later.revision),
        )
        if a.kind != "observation" or b.kind != "observation":
            return "not_comparable"
        x, y = a.payload, b.payload
        key = x.get("comparability_key")
        if not key or key != y.get("comparability_key"):
            return "not_comparable"
        if instant(y["observed_at"]) <= instant(x["observed_at"]):
            return "not_reobserved"
        if (
            "value" not in x
            or "value" not in y
            or a.status == "unknown"
            or b.status == "unknown"
        ):
            return "not_comparable"
        return (
            "observed_no_change"
            if canonical(x["value"]) == canonical(y["value"])
            else "observed_change"
        )

    def capsule(self, work_id: str, *, now: str | None = None) -> dict[str, Any]:
        now = now or utc_now()
        instant(now)
        # A consistent snapshot even if another process commits while this view is compiled.
        self.store.connection.execute("BEGIN")
        try:
            work = self.store.get(work_id)
            if work.kind != "work":
                raise ValueError("Not a work identity")
            local = self.store.current(work_id)
            all_records = {r.ref: r for r in local}
            pending = list(local)
            visited: set[Ref] = set()
            while pending:
                record = pending.pop()
                if record.ref in visited:
                    continue
                visited.add(record.ref)
                all_records[record.ref] = record
                head = self.store.get(record.id)
                if head.ref != record.ref:
                    pending.append(head)
                pending.extend(
                    self.store.get(ref.id, ref.revision) for ref in record.dependencies
                )
            agenda: list[dict[str, Any]] = []
            for record in local:
                p = record.payload
                stale = [
                    r.id
                    for r in self.store.closure(record.ref)
                    if self.store.get(r.id).revision != r.revision
                ]
                if stale:
                    agenda.append(
                        {
                            "target": record.id,
                            "operation": "reassess_dependencies",
                            "because": sorted(set(stale)),
                        }
                    )
                if record.kind == "uncertainty" and record.status != "resolved":
                    agenda.append(
                        {
                            "target": record.id,
                            "operation": "inquire_or_bound",
                            "purpose": p["purpose"],
                            "blocks_uses": p.get("blocks_uses", []),
                        }
                    )
                if record.kind == "frontier" and record.status not in {
                    "resolved",
                    "deprecated",
                }:
                    agenda.append(
                        {
                            "target": record.id,
                            "operation": "assess_plausible_relevance",
                            "cue": p.get("cue"),
                            "next_inquiry": p.get("next_inquiry"),
                        }
                    )
                if record.kind == "observation" and "max_age_seconds" in p:
                    if (instant(now) - instant(p["observed_at"])).total_seconds() > p[
                        "max_age_seconds"
                    ]:
                        agenda.append({"target": record.id, "operation": "reobserve"})
            if work.payload.get("grounding") == "claims-v1":
                from .grounding import agenda_for

                agenda.extend(agenda_for(self.store, work_id))
            elif work.payload.get("domain_adequacy") != "assessed":
                agenda.append({"target": work_id, "operation": "assess_required_domains"})
            count = self.store.connection.execute(
                "SELECT COALESCE(MAX(sequence),0) FROM events"
            ).fetchone()[0]
            return {
                "contract_version": "0.1",
                "store_watermark": count,
                "reconstructed_at": now,
                "work": work.as_dict(),
                "records": [r.as_dict() for r in all_records.values()],
                "agenda": agenda,
                "capabilities": {"live_observation": False, "live_execution": False},
                "simulation_receipts": list(self.store.receipts(work_id)),
                "coverage": (
                    "All local records and explicit material dependencies; "
                    "external changes unobserved."
                ),
                "concerns": {r.id: list(CONCERNS[r.kind]) for r in local},
            }
        finally:
            self.store.connection.execute("COMMIT")

    @staticmethod
    def action_hash(action: Record) -> str:
        return hashlib.sha256(
            canonical(
                {
                    "action": action.ref.as_dict(),
                    "work": action.work_id,
                    "shape": action.payload["shape"],
                }
            ).encode()
        ).hexdigest()

    def authorize(
        self,
        target: Ref,
        *,
        actor: str,
        expires_at: str,
        key: str,
        now: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> Record:
        """Trusted-host input only. Caller authentication is outside this reference."""
        now = now or utc_now()
        nonempty(actor, "operator identity")
        if instant(expires_at) <= instant(now):
            raise ValueError("Authorization expiry must be in the future")
        action = self.store.get(target.id, target.revision)
        if action.kind != "action":
            raise ValueError("Authorization must name an action")
        result = self.gate(target, "execute", now=now, context=context)
        if not result.allowed:
            raise ValueError("Action is not execution-ready: " + "; ".join(result.reasons))
        body = {
            "id": "authorization:" + key,
            "work_id": action.work_id,
            "kind": "authorization",
            "roles": ["raw_history", "persistent_state"],
            "status": "authorized",
            "provenance": ["trusted-host-operator:" + actor],
            "scope": list(action.scope),
            "dependencies": [target.as_dict()],
            "payload": {
                "action_hash": self.action_hash(action),
                "expires_at": expires_at,
                "actor": actor,
                "context": context or {},
            },
        }
        validate(body, host_authority=True)
        reads = tuple(record.ref for record in self.store.closure(target))
        return self.store._commit(body, 0, key, reads, now)

    def simulate(
        self,
        target: Ref,
        authorization: Ref,
        *,
        now: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Exactly one local simulation receipt per action shape; no external side effect."""
        now = now or utc_now()
        self.store.connection.execute("BEGIN IMMEDIATE")
        try:
            action = self.store.get(target.id, target.revision)
            grant = self.store.get(authorization.id, authorization.revision)
            if action.kind != "action" or grant.kind != "authorization":
                raise ValueError("Action and trusted-host authorization are required")
            digest = self.action_hash(action)
            if (
                grant.status != "authorized"
                or self.store.get(grant.id).revision != grant.revision
            ):
                raise ValueError("Authorization is not current")
            if grant.payload["action_hash"] != digest or grant.dependencies != (target,):
                raise ValueError("Authorization does not cover this material action shape")
            if instant(grant.payload["expires_at"]) <= instant(now):
                raise ValueError("Authorization expired")
            if canonical(context or {}) != canonical(grant.payload["context"]):
                raise ValueError("Authorization context changed")
            gate = self.gate(target, "execute", now=now, context=context)
            if not gate.allowed:
                raise ValueError("Execution readiness revoked: " + "; ".join(gate.reasons))
            row = self.store.connection.execute(
                "SELECT receipt FROM simulations WHERE action_hash=?",
                (digest,),
            ).fetchone()
            if row:
                return json.loads(row[0])
            receipt = {
                "status": "simulated",
                "action_hash": digest,
                "action": target.as_dict(),
                "authorization": authorization.as_dict(),
                "recorded_at": now,
                "external_effect": False,
            }
            self.store.connection.execute(
                "INSERT INTO simulations(action_hash,receipt) VALUES(?,?)",
                (digest, canonical(receipt)),
            )
            return receipt
        except BaseException:
            self.store.connection.execute("ROLLBACK")
            raise
        else:
            self.store.connection.execute("COMMIT")
        finally:
            # Returning from the try still commits the one local receipt transaction.
            if self.store.connection.in_transaction:
                self.store.connection.execute("COMMIT")
