"""Claim-level grounding and host file observations for the opt-in claims-v1 contract.

The host verifies bytes, links, extraction and coverage. Assessments still contain an
identified reasoner's semantic judgment; this module does not supply a truth engine.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from .kernel import Gate, Record, Ref, Store

NEW_KINDS = {"source", "claim", "assessment", "criterion", "check", "adjudication", "delivery"}
BASES = {"observed", "reported", "computed", "inferred", "assumed"}


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def strings(value: Any, label: str, *, empty: bool = False) -> None:
    require(isinstance(value, list), f"{label} must be a list")
    require(empty or bool(value), f"{label} must not be empty")
    require(all(isinstance(x, str) and x.strip() for x in value), f"Invalid {label}")


def reference(value: Any) -> None:
    from .kernel import Ref

    require(isinstance(value, dict) and set(value) == {"id", "revision"}, "Invalid reference")
    Ref(**value)


def refs(value: Any, *, empty: bool = False) -> None:
    require(isinstance(value, list) and (empty or bool(value)), "Invalid reference list")
    for item in value:
        reference(item)
    require(len({(x["id"], x["revision"]) for x in value}) == len(value), "Duplicate reference")


def anchors(value: Any) -> None:
    require(isinstance(value, list) and bool(value), "Evidence anchors are required")
    for item in value:
        require(isinstance(item, dict), "Invalid evidence anchor")
        reference(item.get("source"))
        require(isinstance(item.get("quote"), str) and bool(item["quote"]), "Empty quotation")


def validate_shape(body: dict[str, Any], *, host_authority: bool) -> None:
    from .kernel import instant, nonempty

    kind, p = body["kind"], body["payload"]
    if kind == "work" and p.get("grounding") == "claims-v1":
        nonempty(p.get("domain_id"), "domain_id")
        require(
            isinstance(p.get("deliverables"), dict) and bool(p["deliverables"]),
            "Grounded work requires deliverable coverage contracts",
        )
        for profile in p["deliverables"].values():
            strings(profile.get("claims"), "required claims")
            strings(profile.get("criteria"), "required criteria", empty=True)
    if kind == "observation" and "source_version" in p:
        require(host_authority, "Source refresh traces must be produced by the trusted host")
        reference(p["source_version"])
    if kind in {"source", "check"} or (kind == "domain" and p.get("profile") == "claims-v1"):
        require(host_authority, f"{kind} records must be produced by the trusted host")
    if kind == "source":
        for field in ("path", "modality", "process"):
            nonempty(p.get(field), field)
        require(Path(p["path"]).is_absolute(), "Source path must be absolute")
        instant(p["observed_at"])
        require(p.get("availability") in {"available", "unavailable"}, "Invalid availability")
        if p["availability"] == "available":
            require(isinstance(p.get("text"), str), "Source text is required")
            require(digest(p["text"].encode()) == p.get("sha256"), "Source digest mismatch")
        else:
            require(
                p.get("sha256") is None and p.get("text") is None, "Failed read has no value"
            )
            nonempty(p.get("error"), "observation failure")
    if kind == "domain" and p.get("profile") == "claims-v1":
        require(
            isinstance(p.get("standards"), dict) and bool(p["standards"]), "Missing standards"
        )
        require(isinstance(p.get("owners", {}), dict), "Invalid source-owner map")
        for standard in p["standards"].values():
            strings(standard.get("uses"), "standard uses")
            require(
                set(standard["uses"]) <= {"report", "publish", "reuse", "execute"},
                "Invalid use",
            )
            strings(standard.get("bases"), "evidence bases")
            require(set(standard["bases"]) <= BASES, "Invalid evidence basis")
            strings(standard.get("modalities"), "source modalities")
            require(
                type(standard.get("max_source_age_seconds")) is int
                and standard["max_source_age_seconds"] >= 0,
                "Invalid source age policy",
            )
    if kind == "claim":
        for field in ("subject", "predicate", "statement"):
            nonempty(p.get(field), field)
        require(
            "value" in p and "valid_time" in p, "Claims require value and explicit valid_time"
        )
        if p["valid_time"] is not None:
            instant(p["valid_time"])
        require(p.get("basis") in BASES, "Invalid claim epistemic basis")
        require(
            p.get("lifecycle") in {"active", "retracted", "superseded"},
            "Invalid claim lifecycle",
        )
        anchors(p.get("evidence"))
    if kind == "assessment":
        reference(p.get("claim"))
        reference(p.get("domain"))
        for field in ("standard", "reviewer", "rationale"):
            nonempty(p.get(field), field)
        require(
            p.get("conclusion") in {"supported", "bounded", "inconclusive", "unsupported"},
            "Invalid assessment conclusion",
        )
        strings(p.get("limits"), "assessment limits", empty=p["conclusion"] == "supported")
        strings(p.get("uses"), "assessment uses")
        require(isinstance(p.get("conditions"), dict), "Assessment needs explicit conditions")
        require(isinstance(p.get("resolutions"), list), "Assessment needs conflict resolutions")
        for resolution in p["resolutions"]:
            reference(resolution.get("claim"))
            nonempty(resolution.get("reason"), "resolution reason")
    if kind == "criterion":
        for field in ("name", "scope"):
            nonempty(p.get(field), field)
        require(
            p.get("operator") == "equals" and "expected" in p,
            "Only explicit equality is supported",
        )
        anchors(p.get("evidence"))
        reference(p.get("expectation_source"))
        require(isinstance(p.get("selector"), dict), "Criterion needs an expectation selector")
        require(isinstance(p.get("measurement"), dict), "Criterion needs a measurement binding")
        nonempty(p["measurement"].get("source_id"), "measurement source identity")
        require(
            isinstance(p["measurement"].get("selector"), dict), "Missing measurement selector"
        )
    if kind == "check":
        reference(p.get("criterion"))
        reference(p.get("source"))
        require(isinstance(p.get("selector"), dict), "Check selector is required")
        require(p.get("result") in {"match", "mismatch"}, "Invalid check result")
        require("observed" in p, "Check observation is required")
    if kind == "adjudication":
        reference(p.get("check"))
        reference(p.get("alternative_assessment"))
        nonempty(p.get("reviewer"), "adjudication reviewer")
        nonempty(p.get("rationale"), "adjudication rationale")
        require(p.get("outcome") in {"accept_bounded", "reject"}, "Invalid adjudication")
        strings(p.get("limits"), "adjudication limits")
        strings(p.get("uses"), "adjudication uses")
    if kind == "artifact" and p.get("grounding") == "claims-v1":
        nonempty(p.get("path"), "artifact path")
        nonempty(p.get("sha256"), "artifact sha256")
        nonempty(p.get("deliverable"), "deliverable profile")
        require(p.get("render_contract") == "claim-report-v1", "Unsupported artifact renderer")
        refs(p.get("assessments"))
        refs(p.get("checks"), empty=True)
        refs(p.get("adjudications"), empty=True)
    if kind == "delivery":
        reference(p.get("artifact"))
        for field in ("reviewer", "rationale", "reviewed_sha256"):
            nonempty(p.get(field), field)
        strings(p.get("uses"), "delivery uses")


def get(store: Store, raw: dict[str, Any]) -> Record:
    return store.get(raw["id"], raw["revision"])


def dependency(store: Store, body: dict[str, Any], raw: dict[str, Any], kind: str) -> Record:
    require(raw in body["dependencies"], f"{kind} reference omitted from material dependencies")
    record = get(store, raw)
    require(record.kind == kind, f"Expected {kind}, received {record.kind}")
    require(record.work_id == body["work_id"], "Grounding links must remain within one work")
    return record


def check_anchors(store: Store, body: dict[str, Any], items: list[dict[str, Any]]) -> None:
    for anchor in items:
        source = dependency(store, body, anchor["source"], "source")
        require(source.payload["availability"] == "available", "Evidence source is unavailable")
        require(
            anchor["quote"] in source.payload["text"], "Evidence quotation not found in source"
        )


def extract(text: str, selector: dict[str, Any]) -> Any:
    """Small declarative extraction vocabulary; never evaluates source code."""
    if selector.get("type") == "json_pointer":
        value = json.loads(text)
        pointer = selector.get("pointer")
        require(
            isinstance(pointer, str) and (pointer == "" or pointer.startswith("/")),
            "Invalid JSON pointer",
        )
        for part in pointer.split("/")[1:]:
            token = part.replace("~1", "/").replace("~0", "~")
            value = value[int(token)] if isinstance(value, list) else value[token]
        return value
    require(selector.get("type") == "between", "Selector must be json_pointer or between")
    left, right = selector.get("left"), selector.get("right")
    require(
        isinstance(left, str) and bool(left) and isinstance(right, str) and bool(right),
        "Exact nonempty delimiters are required",
    )
    require(text.count(left) == 1, "Extraction start is absent or ambiguous")
    tail = text.split(left, 1)[1]
    require(right in tail, "Extraction end not found")
    value = tail.split(right, 1)[0]
    return json.loads(value) if selector.get("decode") == "json" else value


def validate_links(store: Store, body: dict[str, Any]) -> None:
    from .kernel import canonical

    kind, p = body["kind"], body["payload"]
    if kind == "work":
        return
    work = store.get(body["work_id"])
    if work.payload.get("grounding") == "claims-v1" and kind == "artifact":
        require(
            p.get("grounding") == "claims-v1",
            "Strict artifacts need the bound content contract",
        )
    if kind in NEW_KINDS:
        require(
            work.payload.get("grounding") == "claims-v1", "New records require claims-v1 work"
        )
    if kind == "observation" and "source_version" in p:
        source = get(store, p["source_version"])
        require(
            source.kind == "source" and source.work_id == body["work_id"],
            "Refresh trace must identify a source in this work",
        )
        require(
            source.ref == store.get(source.id).ref,
            "Refresh trace must identify current material",
        )
        require(
            p.get("availability") == source.payload["availability"]
            and p.get("value", {}).get("sha256") == source.payload["sha256"],
            "Refresh trace disagrees with source availability or digest",
        )
        expected_status = "observed" if p["availability"] == "available" else "unknown"
        require(body["status"] == expected_status, "Failed reads must remain unknown")
    if kind in {"claim", "criterion"}:
        check_anchors(store, body, p["evidence"])
    if kind == "criterion":
        source = dependency(store, body, p["expectation_source"], "source")
        require(
            canonical(extract(source.payload["text"], p["selector"]))
            == canonical(p["expected"]),
            "Criterion expectation does not match its source",
        )
        try:
            prior = store.get(body["id"])
        except KeyError:
            prior = None
        if prior:
            for field in ("operator", "expected", "scope", "selector", "measurement"):
                require(
                    canonical(prior.payload[field]) == canonical(p[field]),
                    "Criterion semantics cannot change within an identity",
                )
            require(
                prior.payload["expectation_source"]["id"] == p["expectation_source"]["id"],
                "Criterion expectation source cannot be replaced",
            )
    if kind == "claim":
        try:
            prior = store.get(body["id"])
        except KeyError:
            prior = None
        if prior:
            require(
                all(prior.payload[key] == p[key] for key in ("subject", "predicate")),
                "Claim identity cannot change subject or predicate",
            )
    if kind == "assessment":
        dependency(store, body, p["claim"], "claim")
        domain = dependency(store, body, p["domain"], "domain")
        require(
            domain.id == work.payload["domain_id"]
            and domain.payload.get("profile") == "claims-v1",
            "Assessment must use the work's registered domain",
        )
        standard = domain.payload["standards"].get(p["standard"])
        require(standard is not None, "Unknown domain standard")
        require(
            set(p["uses"]) <= set(standard["uses"]), "Assessment use exceeds domain standard"
        )
        for resolution in p["resolutions"]:
            other = dependency(store, body, resolution["claim"], "claim")
            require(other.ref.as_dict() != p["claim"], "A claim cannot resolve itself")
    if kind == "check":
        criterion = dependency(store, body, p["criterion"], "criterion")
        source = dependency(store, body, p["source"], "source")
        measurement = criterion.payload["measurement"]
        require(
            source.id == measurement["source_id"]
            and canonical(p["selector"]) == canonical(measurement["selector"]),
            "Check must use the criterion's bound measurement",
        )
        observed = extract(source.payload["text"], p["selector"])
        require(
            canonical(observed) == canonical(p["observed"]), "Check value does not match source"
        )
        result = (
            "match"
            if canonical(observed) == canonical(criterion.payload["expected"])
            else "mismatch"
        )
        require(p["result"] == result, "Check result does not match comparison")
    if kind == "adjudication":
        check = dependency(store, body, p["check"], "check")
        require(check.payload["result"] == "mismatch", "Only a mismatch needs adjudication")
        assessment = dependency(store, body, p["alternative_assessment"], "assessment")
        require(
            set(p["uses"]) <= set(assessment.payload["uses"]),
            "Adjudication use exceeds assessment",
        )
    if kind == "artifact" and p.get("grounding") == "claims-v1":
        for field, required_kind in (
            ("assessments", "assessment"),
            ("checks", "check"),
            ("adjudications", "adjudication"),
        ):
            for raw in p[field]:
                dependency(store, body, raw, required_kind)
        require(p["deliverable"] in work.payload["deliverables"], "Unknown deliverable profile")
        require(
            digest(render_report(store, p)) == p["sha256"],
            "Artifact differs from declared report",
        )
    if kind == "delivery":
        artifact = dependency(store, body, p["artifact"], "artifact")
        require(
            artifact.payload.get("grounding") == "claims-v1", "Delivery needs a bound artifact"
        )
        require(
            p["reviewed_sha256"] == artifact.payload["sha256"],
            "Review covers different artifact bytes",
        )


def conflicts(store: Store, claim: Record) -> tuple[Record, ...]:
    from .kernel import canonical, instant

    p = claim.payload
    valid_time = instant(p["valid_time"]) if p["valid_time"] is not None else None
    return tuple(
        r
        for r in store.current(claim.work_id)
        if r.kind == "claim"
        and r.id != claim.id
        and r.payload["lifecycle"] == "active"
        and set(r.scope) == set(claim.scope)
        and all(r.payload[k] == p[k] for k in ("subject", "predicate"))
        and (instant(r.payload["valid_time"]) if r.payload["valid_time"] is not None else None)
        == valid_time
        and canonical(r.payload["value"]) != canonical(p["value"])
    )


def source_problem(source: Record) -> str | None:
    p = source.payload
    if p["availability"] != "available":
        return "source observation unavailable; refresh is required"
    try:
        # Never follow a new symlink introduced after capture.
        path = Path(p["path"])
        if path.resolve() != path:
            return "source path resolution changed; refresh is required"
        if digest(path.read_bytes()) != p["sha256"]:
            return "source bytes changed; refresh and reassessment are required"
    except OSError:
        return "source cannot be read; refresh is required"
    return None


def observed_at(store: Store, source: Record) -> str:
    from .kernel import instant

    times = [source.payload["observed_at"]]
    for trace in store.current(source.work_id):
        p = trace.payload
        if trace.kind == "observation" and p.get("source_version") == source.ref.as_dict():
            if trace.status == "observed" and p.get("availability") == "available":
                times.append(p["observed_at"])
    return max(times, key=instant)


def assessment_reasons(
    store: Store, assessment: Record, use: str, now: str, context: dict[str, Any]
) -> list[str]:
    from .kernel import canonical, instant

    p = assessment.payload
    claim, domain = get(store, p["claim"]), get(store, p["domain"])
    c = claim.payload
    standard = domain.payload["standards"][p["standard"]]
    reasons = []
    if p["conclusion"] not in {"supported", "bounded"}:
        reasons.append("assessment does not support asserting this claim")
    if use not in p["uses"] or use not in standard["uses"]:
        reasons.append("intended use exceeds assessment or domain")
    if c["lifecycle"] != "active" or c["basis"] not in standard["bases"]:
        reasons.append("claim lifecycle or evidence basis fails domain standard")
    for key, value in p["conditions"].items():
        if key not in context or canonical(context[key]) != canonical(value):
            reasons.append(f"unmet assessment condition: {key}")
    sources = [get(store, a["source"]) for a in c["evidence"]]
    for source in sources:
        if source.payload["modality"] not in standard["modalities"]:
            reasons.append("evidence modality fails domain standard")
        age = (instant(now) - instant(observed_at(store, source))).total_seconds()
        if age < 0 or age > standard["max_source_age_seconds"]:
            reasons.append("source observation is outside domain freshness policy")
    owner = domain.payload.get("owners", {}).get(c["subject"] + "|" + c["predicate"])
    if owner and owner not in {s.id for s in sources}:
        reasons.append("claim omits the domain's owning source")
    resolved = {(x["claim"]["id"], x["claim"]["revision"]) for x in p["resolutions"]}
    for other in conflicts(store, claim):
        if (other.id, other.revision) not in resolved:
            reasons.append(f"unaddressed conflicting claim: {other.id}@{other.revision}")
    return reasons


def render_report(store: Store, p: dict[str, Any]) -> bytes:
    """All substantive report sentences come from assessed claims or disclosed checks."""
    lines = ["# Evidence-bound report", "", "Scope: " + p["deliverable"], ""]
    for raw in p["assessments"]:
        assessment = get(store, raw)
        a = assessment.payload
        claim = get(store, a["claim"])
        c = claim.payload
        lines.extend(
            [
                f"## {claim.id}",
                "",
                c["statement"],
                "",
                f"Basis: {c['basis']}. Assessment: {a['conclusion']}. "
                f"Reviewer: {a['reviewer']}.",
                "",
                "Assessment grounds: " + a["rationale"],
                "",
            ]
        )
        for limit in a["limits"]:
            lines.extend(["Limit: " + limit, ""])
        for anchor in c["evidence"]:
            source = get(store, anchor["source"])
            lines.extend(
                [f"Source: {source.payload['path']} ({source.id}@{source.revision}).", ""]
            )
    for raw in p["checks"]:
        check = get(store, raw)
        c = check.payload
        criterion = get(store, c["criterion"])
        lines.extend(
            [
                f"## Acceptance: {criterion.payload['name']}",
                "",
                f"Expected: {json.dumps(criterion.payload['expected'])}. "
                f"Observed: {json.dumps(c['observed'])}. Original result: {c['result']}.",
                "",
                "Scope: " + criterion.payload["scope"],
                "",
            ]
        )
        for raw_adj in p["adjudications"]:
            adj = get(store, raw_adj).payload
            if adj["check"] == raw:
                lines.extend(
                    ["Subsequent adjudication: " + adj["outcome"] + ". " + adj["rationale"], ""]
                )
                for limit in adj["limits"]:
                    lines.extend(["Limit: " + limit, ""])
    lines.extend(["Mechanical checks do not independently prove the semantic assessments.", ""])
    return "\n".join(lines).encode()


def artifact_reasons(store: Store, artifact: Record, use: str) -> list[str]:
    p = artifact.payload
    reasons = []
    try:
        raw = Path(p["path"]).read_bytes()
        if digest(raw) != p["sha256"] or raw != render_report(store, p):
            reasons.append("artifact bytes differ from the assessed and rendered version")
    except OSError:
        reasons.append("artifact content is unavailable")
    work = store.get(artifact.work_id)
    required = work.payload["deliverables"][p["deliverable"]]
    claims = {get(store, a).payload["claim"]["id"] for a in p["assessments"]}
    if not set(required["claims"]) <= claims:
        reasons.append("artifact omits required claims")
    checks = [get(store, raw) for raw in p["checks"]]
    if not set(required["criteria"]) <= {c.payload["criterion"]["id"] for c in checks}:
        reasons.append("artifact omits required acceptance criteria")
    for check in checks:
        if check.payload["result"] == "mismatch":
            decisions = [
                get(store, r)
                for r in p["adjudications"]
                if get(store, r).payload["check"] == check.ref.as_dict()
            ]
            if len(decisions) != 1 or decisions[0].payload["outcome"] != "accept_bounded":
                reasons.append(f"unresolved failed acceptance check: {check.id}")
            elif use not in decisions[0].payload["uses"]:
                reasons.append(f"acceptance adjudication does not permit {use}")
    return reasons


def evaluate(store: Store, target: Ref, use: str, now: str, context: dict[str, Any]) -> Gate:
    from .kernel import Gate

    root = store.get(target.id, target.revision)
    records = store.closure(target)
    reasons = []
    if use != "explore" and root.kind not in {"assessment", "delivery"}:
        reasons.append("Grounded use requires a claim assessment or reviewed delivery")
    for record in records:
        label = f"{record.id}@{record.revision}"
        if store.get(record.id).ref != record.ref:
            reasons.append(f"{label}: superseded material dependency requires reassessment")
        if record.status in {"contested", "superseded", "deprecated"}:
            reasons.append(f"{label}: withdrawn record")
        p = record.payload
        if record.kind == "source":
            problem = source_problem(record)
            if problem:
                reasons.append(f"{label}: {problem}")
        if use == "explore":
            continue
        if record.kind == "assessment":
            reasons.extend(
                f"{label}: {r}" for r in assessment_reasons(store, record, use, now, context)
            )
        if (
            record.kind == "uncertainty"
            and record.status != "resolved"
            and use in p.get("blocks_uses", [])
        ):
            reasons.append(f"{label}: unresolved condition blocks {use}")
        if record.kind == "artifact":
            reasons.extend(f"{label}: {r}" for r in artifact_reasons(store, record, use))
        if record.kind == "delivery" and use not in p["uses"]:
            reasons.append(f"{label}: delivery review does not permit {use}")
        if record.kind == "learning":
            reasons.append(f"{label}: learning promotion is not implemented in claims-v1")
    return Gate(not reasons, tuple(dict.fromkeys(reasons)))


def agenda_for(store: Store, work_id: str) -> list[dict[str, Any]]:
    agenda = []
    for record in store.current(work_id):
        if record.kind == "source" and source_problem(record):
            agenda.append(
                {
                    "target": record.id,
                    "operation": "refresh_source",
                    "reason": source_problem(record),
                }
            )
        if record.kind == "assessment":
            resolutions = {
                json.dumps(x["claim"], sort_keys=True) for x in record.payload["resolutions"]
            }
            for other in conflicts(store, get(store, record.payload["claim"])):
                if json.dumps(other.ref.as_dict(), sort_keys=True) not in resolutions:
                    agenda.append(
                        {
                            "target": record.id,
                            "operation": "resolve_claim_conflict",
                            "claim": other.id,
                        }
                    )
    return agenda


class Grounding:
    """Trusted local adapter. Reads allowlisted text paths; writes only outside those roots."""

    def __init__(self, store: Store, *, read_roots: tuple[Path, ...], output_root: Path):
        self.store = store
        self.read_roots = tuple(p.resolve() for p in read_roots)
        self.output_root = output_root.resolve()
        self.safe_output(self.output_root)

    def safe_output(self, path: Path) -> Path:
        target = path.resolve()
        require(
            target == self.output_root or self.output_root in target.parents,
            "Output escapes workspace",
        )
        require(
            not any(target == root or root in target.parents for root in self.read_roots),
            "Output would modify a read-only source root",
        )
        return target

    def put(
        self,
        work_id: str,
        identity: str,
        kind: str,
        payload: dict[str, Any],
        dependencies: tuple[Record, ...] = (),
        *,
        expected: int = 0,
        host: bool = False,
        now: str | None = None,
        status: str | None = None,
    ) -> Record:
        from .kernel import utc_now, validate

        time = now or utc_now()
        body = {
            "id": identity,
            "work_id": work_id,
            "kind": kind,
            "roles": ["raw_history"]
            if kind in {"source", "check", "observation"}
            else (
                ["artifact", "working_context"]
                if kind in {"artifact", "domain", "criterion"}
                else ["working_context"]
            ),
            "status": status
            or ("observed" if kind in {"source", "check", "observation"} else "bounded"),
            "provenance": ["host:local-file-adapter" if host else "agent:explicit-assessment"],
            "scope": [work_id],
            "dependencies": list({r.ref: r.ref.as_dict() for r in dependencies}.values()),
            "payload": payload,
        }
        validate(body, host_authority=host)
        if host:
            return self.store._commit(body, expected, uuid4().hex, (), time)
        return self.store.commit(body, expected=expected, key=uuid4().hex, now=time)

    def capture(
        self, work_id: str, identity: str, path: Path, *, now: str | None = None
    ) -> Record:
        from .kernel import utc_now

        time = now or utc_now()
        target = path.resolve()
        require(
            any(target == root or root in target.parents for root in self.read_roots),
            "Source path is outside the configured read roots",
        )
        require(
            target.suffix in {".md", ".json", ".jsonl", ".txt"}
            and not target.name.startswith(".env"),
            "Only allowlisted text source types are supported",
        )
        p: dict[str, Any] = {
            "path": str(target),
            "modality": "repository_text",
            "observed_at": time,
            "process": "Read UTF-8 file bytes without executing project code",
        }
        try:
            with target.open("rb") as stream:
                raw = stream.read(4_000_001)
            require(len(raw) <= 4_000_000, "Source exceeds the bounded read size")
            p.update(
                availability="available", text=raw.decode(), sha256=digest(raw), error=None
            )
        except (OSError, UnicodeError, ValueError) as error:
            p.update(
                availability="unavailable",
                text=None,
                sha256=None,
                error=type(error).__name__ + ": " + str(error),
            )
        try:
            old = self.store.get(identity)
        except KeyError:
            old = None
        if old:
            require(
                old.kind == "source"
                and old.work_id == work_id
                and old.payload["path"] == str(target),
                "Source identity cannot be rebound",
            )
        fields = ("path", "modality", "availability", "sha256")
        unchanged = old is not None and all(old.payload[k] == p[k] for k in fields)
        source = (
            old
            if unchanged
            else self.put(
                work_id,
                identity,
                "source",
                p,
                expected=old.revision if old else 0,
                host=True,
                now=time,
            )
        )
        assert source is not None
        self.put(
            work_id,
            "trace:" + uuid4().hex,
            "observation",
            {
                "observed_at": time,
                "world_time": None,
                "process": p["process"],
                "source_version": source.ref.as_dict(),
                "availability": p["availability"],
                "value": {
                    "sha256": p["sha256"],
                    "unchanged_material": unchanged,
                    "error": p["error"],
                },
            },
            host=True,
            now=time,
            status="observed" if p["availability"] == "available" else "unknown",
        )
        return source

    def refresh(self, work_id: str) -> tuple[Record, ...]:
        return tuple(
            self.capture(work_id, r.id, Path(r.payload["path"]))
            for r in self.store.current(work_id)
            if r.kind == "source"
        )

    def load_domain(self, work_id: str, source: Record) -> Record:
        p = json.loads(source.payload["text"])
        require(p.get("profile") == "claims-v1", "Domain file requires the executable profile")
        identity = self.store.get(work_id).payload["domain_id"]
        try:
            previous = self.store.get(identity)
        except KeyError:
            previous = None
        if previous and previous.payload == p and previous.dependencies == (source.ref,):
            return previous
        return self.put(
            work_id,
            identity,
            "domain",
            p,
            (source,),
            expected=previous.revision if previous else 0,
            host=True,
        )

    def check(
        self,
        work_id: str,
        identity: str,
        criterion: Record,
        source: Record,
        selector: dict[str, Any],
    ) -> Record:
        from .kernel import canonical

        value = extract(source.payload["text"], selector)
        return self.put(
            work_id,
            identity,
            "check",
            {
                "criterion": criterion.ref.as_dict(),
                "source": source.ref.as_dict(),
                "selector": selector,
                "observed": value,
                "result": "match"
                if canonical(value) == canonical(criterion.payload["expected"])
                else "mismatch",
            },
            (criterion, source),
            host=True,
        )

    def artifact(
        self,
        work_id: str,
        identity: str,
        path: Path,
        deliverable: str,
        assessments: tuple[Record, ...],
        checks: tuple[Record, ...] = (),
        adjudications: tuple[Record, ...] = (),
    ) -> Record:
        target = self.safe_output(path)
        p = {
            "grounding": "claims-v1",
            "render_contract": "claim-report-v1",
            "path": str(target),
            "deliverable": deliverable,
            "assessments": [r.ref.as_dict() for r in assessments],
            "checks": [r.ref.as_dict() for r in checks],
            "adjudications": [r.ref.as_dict() for r in adjudications],
        }
        raw = render_report(self.store, p)
        p["sha256"] = digest(raw)
        require(not target.exists(), "Preserve prior artifact files; use a new path")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return self.put(work_id, identity, "artifact", p, assessments + checks + adjudications)
