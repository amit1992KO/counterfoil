"""Structural reconciliation of explicit evidence. Prose never supplies machine facts."""

from __future__ import annotations

from datetime import datetime

from .assessment_sources import digest

FAMILIES = {
    "capabilities": "WS01",
    "comparisons": "WS03",
    "accounting": "WS00",
    "learning": "WS05",
}


def _objects(value: object, field: str) -> list[dict]:
    if (
        not isinstance(value, list)
        or len(value) > 80
        or any(not isinstance(v, dict) for v in value)
    ):
        raise ValueError(f"{field} must contain at most 80 objects")
    return value


def _strings(value: object, field: str) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > 80
        or any(not isinstance(v, str) or not v.strip() or len(v) > 500 for v in value)
    ):
        raise ValueError(f"{field} must contain at most 80 nonempty strings")
    return value


def evaluate(snapshot: dict) -> dict:
    checks = snapshot["checks"]
    findings: list[dict] = []
    owner = snapshot["work"]["owner"]
    ref = snapshot.get("input_file") or snapshot["work_ref"]
    distinctions = {
        "declared": {},
        "observed": {},
        "assessed": "structural checks",
        "reviewed": "not reviewed",
    }

    def finding(
        rule: str,
        ws: str,
        severity: str,
        message: str,
        action: str,
        evidence: list[str] | None = None,
        *,
        declaring_owner: str | None = None,
    ) -> None:
        fields = {
            "rule": rule,
            "ws": ws,
            "severity": severity,
            "message": message,
            "evidence_refs": evidence or [ref],
            "owner": declaring_owner or owner,
            "next_action": action,
        }
        findings.append({"id": "finding:" + digest(fields)[:20], **fields})

    if snapshot.get("method_projection") == "redacted":
        finding(
            "method.redacted",
            "WS04",
            "question",
            "Method/context metadata required redaction; retained instructions are incomplete.",
            "Provide sanitized required instructions before handoff reuse.",
        )
    if snapshot.get("checks_redacted"):
        finding(
            "checks.redacted",
            "WS00",
            "question",
            "Structured check inputs required redaction; machine comparison is unavailable.",
            "Supply a sanitized check record without secret/private values.",
        )
        checks = {}
    if any(e.get("projection") == "redacted" for e in snapshot["evidence"]):
        finding(
            "evidence.redacted",
            "WS00",
            "question",
            (
                "An evidence projection was redacted; its source hash identifies "
                "full bytes but the projection is incomplete."
            ),
            (
                "Prepare a sanitized evidence artifact and explicitly review the "
                "omitted content boundary."
            ),
        )
    excluded_sources = [
        source
        for source in snapshot["coverage"]["native_sources"]
        if source.get("excluded_lines")
    ]
    if excluded_sources:
        distinctions["observed"]["native_source_exclusions"] = [
            {
                "source": source["source"],
                "excluded_cwds": source["excluded_cwds"],
                "excluded_lines": source["excluded_lines"],
            }
            for source in excluded_sources
        ]
        finding(
            "native.source-exclusions",
            "WS00",
            "question",
            (
                "Declared other-owner native event slices were omitted; "
                "deciding coverage remains scoped."
            ),
            (
                "Review the exact excluded lines against the Work contract and retain "
                "required deciding evidence through an owner-scoped packet or a "
                "qualified review."
            ),
            [source["source"] for source in excluded_sources],
        )
    for mismatch in snapshot["declared_hash_mismatches"]:
        finding(
            "evidence.hash-mismatch",
            "WS00",
            "error",
            "The owner-declared evidence hash differs from current bytes.",
            "Reconcile the source and update the owning record after review.",
            [mismatch["declaring_owner"], mismatch["path"]],
            declaring_owner=mismatch["declaring_owner"],
        )
    applicable = _strings(checks.get("applicable", []), "checks.applicable")
    if len(set(applicable)) != len(applicable):
        raise ValueError("Applicable check families must be distinct")
    if set(applicable) - set(FAMILIES):
        raise ValueError("Unknown applicable check family")
    if set(checks) - {*FAMILIES, "applicable"}:
        raise ValueError("Unknown check family")
    active = {}
    for family, ws in FAMILIES.items():
        if family not in checks and family not in applicable:
            continue
        value = checks.get(family)
        if isinstance(value, dict) and value.get("not_applicable") is True:
            if not isinstance(value.get("reason"), str) or not value["reason"].strip():
                raise ValueError(f"{family} not_applicable requires a reason")
            finding(
                family + ".not-applicable",
                ws,
                "info",
                "Owner declares this check inapplicable: " + value["reason"],
                "Review applicability when the work scope changes.",
            )
        elif value is None:
            finding(
                family + ".missing",
                ws,
                "question",
                "No structured " + family + " evidence was supplied.",
                (
                    "Supply deciding evidence or explicitly justify why this check is "
                    "inapplicable."
                ),
            )
        else:
            active[family] = value

    if "capabilities" in active:
        cap = active["capabilities"]
        if not isinstance(cap, dict):
            raise ValueError("capabilities must be an object")
        required = _strings(cap.get("required", []), "capabilities.required")
        declared = _strings(cap.get("declared", []), "capabilities.declared")
        observed = _objects(cap.get("observed", []), "capabilities.observed")
        if cap.get("capture", "unknown") not in {"complete", "partial", "unknown"}:
            raise ValueError("Invalid capability capture status")
        loaded, called = set(), set()
        for event in observed:
            if (
                not isinstance(event.get("capability"), str)
                or event.get("stage") not in {"loaded", "called"}
                or not isinstance(event.get("evidence_ref"), str)
                or not event["evidence_ref"].strip()
            ):
                raise ValueError(
                    "Structured capability observation needs capability, "
                    "loaded/called stage and evidence_ref"
                )
            # These are direct structured observations, explicitly attributed to the owner.
            (loaded if event["stage"] == "loaded" else called).add(event["capability"])
        definitions = {
            d["capability"]: d
            for d in _objects(cap.get("definitions", []), "capabilities.definitions")
        }
        pins = {p.get("path"): p for p in snapshot["source_versions"] if p["kind"] == "file"}
        calls = {e["id"]: e for e in snapshot["events"] if e["kind"] == "tool_call"}
        native_evidence = []
        for event in snapshot["events"]:
            if event["source"].get("work_ref") != snapshot["work_ref"]:
                continue
            call = (
                event
                if event["kind"] == "tool_call"
                else calls.get(event.get("correlated_call"))
            )
            if call is None:
                continue
            args = call.get("args", {})
            if not isinstance(args, dict):
                continue
            capability = args.get("skill") if call.get("name") in {"Skill", "skill"} else None
            if call.get("name") in {"Read", "read_file"}:
                path = args.get("file_path", args.get("path"))
                capability = next(
                    (
                        name
                        for name, d in definitions.items()
                        if path in {d["path"], snapshot["project"] + "/" + d["path"]}
                    ),
                    None,
                )
            if not isinstance(capability, str):
                continue
            called.add(capability)
            definition = definitions.get(capability)
            pin = pins.get(definition["path"]) if definition else None
            exact_bytes = (
                event["kind"] == "tool_result"
                and event["status"] != "error"
                and pin
                and event.get("returned_bytes_sha256") == pin["sha256"]
                and event.get("returned_bytes", 0) > 0
            )
            if exact_bytes:
                loaded.add(capability)
            native_evidence.append(
                {
                    "capability": capability,
                    "stage": "loaded" if exact_bytes else "called",
                    "evidence_ref": event["id"],
                    "provenance": (
                        "explicitly work-associated public event; loaded requires exact "
                        "returned definition bytes"
                    ),
                }
            )
        if any(
            c.get("work_ref") != snapshot["work_ref"]
            for c in snapshot["coverage"]["native_sources"]
        ):
            finding(
                "capabilities.source-association",
                "WS01",
                "question",
                "Native source evidence lacks an explicit association to this work.",
                (
                    "Provide work_ref with the selected source/run before reconciling "
                    "capability loads."
                ),
            )
        distinctions["declared"]["capabilities"] = declared
        distinctions["observed"]["capabilities"] = {
            "loaded": sorted(loaded),
            "called": sorted(called),
            "provenance": (
                "structured owner observations and explicitly associated native events"
            ),
            "evidence": observed + native_evidence,
        }
        for capability in sorted(set(required + declared) - loaded):
            severity = "error" if cap.get("capture") == "complete" else "question"
            finding(
                "capabilities.missing-load",
                "WS01",
                severity,
                f"Capability {capability} is required/declared but its load is not "
                f"observed ({cap.get('capture', 'unknown')} capture).",
                (
                    "Provide load evidence and capture scope, or correct the "
                    "capability declaration."
                ),
            )
        if (
            "required" not in cap
            or "declared" not in cap
            or "observed" not in cap
            or "capture" not in cap
        ):
            finding(
                "capabilities.coverage-gap",
                "WS01",
                "question",
                "Capability declaration or capture fields are missing.",
                "Name required, declared, observed and capture fields explicitly.",
            )

    if "comparisons" in active:
        comparisons = _objects(active["comparisons"], "comparisons")
        if not comparisons:
            finding(
                "comparisons.empty",
                "WS03",
                "question",
                "No comparisons were supplied.",
                "Supply comparison evidence or justify inapplicability.",
            )
        for comparison in comparisons:
            name = str(comparison.get("id", "unnamed"))
            control, treatment = comparison.get("control"), comparison.get("treatment")
            if not isinstance(control, dict) or not isinstance(treatment, dict):
                finding(
                    "comparison.settings-missing",
                    "WS03",
                    "question",
                    name + ": canonical treatment/control settings are missing.",
                    "Record exact settings for both legs.",
                )
            elif digest(control) == digest(treatment):
                finding(
                    "comparison.identical-inputs",
                    "WS03",
                    "error",
                    name + ": treatment and control have identical canonical settings.",
                    "Design a discriminating control and preserve this failed comparison.",
                )
            baseline, event = comparison.get("baseline_at"), comparison.get("event_at")
            try:
                if not isinstance(baseline, str) or not isinstance(event, str):
                    raise ValueError("Missing time")
                before = datetime.fromisoformat(baseline.replace("Z", "+00:00"))
                after = datetime.fromisoformat(event.replace("Z", "+00:00"))
                if before.tzinfo is None or after.tzinfo is None:
                    raise ValueError("Missing timezone")
            except ValueError:
                finding(
                    "comparison.chronology-unknown",
                    "WS03",
                    "question",
                    name + ": baseline/event chronology or timezone is ambiguous.",
                    "Supply exact timezone-aware baseline and event timestamps.",
                )
            else:
                if before >= after:
                    finding(
                        "comparison.baseline-not-before",
                        "WS03",
                        "error",
                        name + ": baseline does not precede the event.",
                        (
                            "Replace the baseline with a valid pre-event observation and "
                            "preserve the prior attempt."
                        ),
                    )

    partitions: dict[tuple[str, str, str], dict] = {}
    if "accounting" in active:
        accounting = active["accounting"]
        if not isinstance(accounting, dict):
            raise ValueError("accounting must be an object")
        coverage = accounting.get("coverage", "unknown")
        if coverage not in {"complete", "partial", "unknown"}:
            raise ValueError("Invalid accounting coverage")
        if "calls" not in accounting:
            finding(
                "accounting.calls-missing",
                "WS00",
                "question",
                "The accounting call collection is absent; missing evidence does not "
                "declare zero calls.",
                "Supply the observed calls or an explicit empty list with its capture basis.",
            )
        calls = _objects(accounting.get("calls", []), "accounting.calls")
        unpartitioned = []
        for index, call in enumerate(calls):
            basis = call.get("basis", "missing")
            if basis not in {"free", "billed", "unknown", "missing"}:
                raise ValueError("Accounting basis must be free, billed, unknown or missing")
            identity_fields = ("connector", "account", "period", "lane", "evidence_ref")
            invalid_fields = [
                field
                for field in identity_fields
                if (
                    not isinstance(call.get(field), str)
                    or not call[field].strip()
                    or len(call[field]) > 500
                    or call[field].strip().lower() == "unknown"
                )
            ]
            if invalid_fields:
                finding(
                    "accounting.identity-gap",
                    "WS00",
                    "question",
                    "Resource call "
                    + str(index)
                    + " has missing or invalid fields: "
                    + ", ".join(invalid_fields)
                    + ". It cannot form an account partition.",
                    "Supply bounded, nonblank connector/account/period/lane and "
                    "evidence references.",
                )
                unpartitioned.append({"call_index": index, "invalid_fields": invalid_fields})
                continue
            key = tuple(call[field] for field in ("connector", "account", "period"))
            group = partitions.setdefault(
                key,
                {
                    "connector": key[0],
                    "account": key[1],
                    "period": key[2],
                    "lanes": {},
                    "basis_counts": {"free": 0, "billed": 0, "unknown": 0, "missing": 0},
                    "billed_units": 0,
                    "free_units": 0,
                },
            )
            lane = call["lane"]
            group["lanes"][lane] = group["lanes"].get(lane, 0) + 1
            group["basis_counts"][basis] += 1
            units = call.get("units")
            if units is not None and (type(units) not in {int, float} or units < 0):
                raise ValueError("Accounting units must be nonnegative numbers")
            if basis in {"billed", "free"} and units is not None:
                group[basis + "_units"] += units
            if basis in {"unknown", "missing"} or units is None:
                finding(
                    "accounting.basis-gap",
                    "WS00",
                    "question",
                    (
                        "A resource call lacks a connector/account/period/lane, quantity, "
                        "billing basis or evidence reference."
                    ),
                    (
                        "Reconcile billing-cycle and free/billed evidence in the owning "
                        "connector account."
                    ),
                )
        if coverage != "complete":
            finding(
                "accounting.partial-coverage",
                "WS00",
                "question",
                (
                    "Accounting capture is incomplete; it cannot establish that no "
                    "calls occurred outside this capture."
                ),
                (
                    "Name coverage boundaries and reconcile other lanes for this "
                    "account and period."
                ),
            )
        if "calls" in accounting and not calls and coverage == "complete":
            finding(
                "accounting.zero-assertion",
                "WS00",
                "info",
                (
                    "The owner explicitly declares complete capture and zero calls; "
                    "this remains an owner assertion."
                ),
                "Retain the capture basis for review.",
            )
        distinctions["declared"]["accounting_coverage"] = coverage
        distinctions["observed"]["accounting_partitions"] = list(partitions.values())
        distinctions["observed"]["accounting_unpartitioned_calls"] = unpartitioned

    learning_state = {"lessons": [], "reuse": []}
    if "learning" in active:
        learning = active["learning"]
        if not isinstance(learning, dict):
            raise ValueError("learning must be an object")
        lessons = _objects(learning.get("lessons", []), "learning.lessons")
        reviews = _objects(learning.get("reviews", []), "learning.reviews")
        reuse = _objects(learning.get("reuse", []), "learning.reuse")
        ids = [lesson.get("id") for lesson in lessons]
        if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("Learning lessons need unique nonempty IDs")
        superseded = {}
        for lesson in lessons:
            prior = lesson.get("supersedes")
            if prior:
                if not isinstance(prior, str) or prior not in ids or prior == lesson["id"]:
                    finding(
                        "learning.correction-lineage",
                        "WS05",
                        "question",
                        "Correction references an absent or invalid earlier lesson.",
                        "Preserve and link the earlier causal claim.",
                    )
                else:
                    superseded[prior] = lesson["id"]
        for start in superseded:
            seen = set()
            node = start
            while node in superseded:
                if node in seen:
                    raise ValueError("Learning correction lineage contains a cycle")
                seen.add(node)
                node = superseded[node]
        review_map = {r.get("id"): r for r in reviews if isinstance(r.get("id"), str)}
        for lesson in lessons:
            item = {
                **lesson,
                "effective_status": "superseded"
                if lesson["id"] in superseded
                else lesson.get("status", "candidate"),
                "superseded_by": superseded.get(lesson["id"]),
            }
            learning_state["lessons"].append(item)
            if lesson["id"] in superseded:
                finding(
                    "learning.superseded",
                    "WS05",
                    "info",
                    "Earlier causal claim "
                    + lesson["id"]
                    + " is superseded by "
                    + superseded[lesson["id"]]
                    + ".",
                    "Use the corrected lesson while preserving prior evidence.",
                )
            if lesson.get("status") == "promoted":
                review = review_map.get(lesson.get("review_ref"))
                if (
                    not review
                    or review.get("verdict") not in {"accepted", "accepted-with-gaps"}
                    or not review.get("reviewer")
                    or not review.get("evidence")
                    or review.get("target") != lesson["id"]
                ):
                    finding(
                        "learning.promotion-review-gap",
                        "WS05",
                        "question",
                        (
                            "Promoted learning lacks an actual accepting review bound to that "
                            "lesson."
                        ),
                        "Link the owning review with target, reviewer, verdict and evidence.",
                    )
        for use in reuse:
            applied = bool(
                use.get("learning_id") in ids
                and use.get("fit")
                and use.get("result")
                and use.get("evidence")
                and use.get("learning_id") not in superseded
            )
            learning_state["reuse"].append({**use, "application_evidenced": applied})
            if not applied:
                finding(
                    "learning.reuse-gap",
                    "WS05",
                    "question",
                    "A citation alone does not demonstrate application of the current lesson.",
                    (
                        "Record structural fit, observed result and evidence for the "
                        "unsuperseded lesson."
                    ),
                )
        if any(key not in learning for key in ("lessons", "reviews", "reuse")):
            finding(
                "learning.lineage-gap",
                "WS05",
                "question",
                "Learning candidate/review/reuse lineage is incomplete.",
                "Record all three lineage collections or justify inapplicability.",
            )

    open_questions = snapshot["work"]["body"].get("open_questions", [])
    if not isinstance(open_questions, list) or len(open_questions) > 80:
        raise ValueError("Work open_questions must be a bounded array")
    for question in open_questions:
        if isinstance(question, str):
            finding(
                "work.open-question",
                "WS02",
                "question",
                question,
                (
                    "Resolve this question in the owning work record or carry it as "
                    "an explicit review limit."
                ),
            )
    known_refs = {node["id"] for node in snapshot["graph"]["nodes"]} | {
        item["ref"] for item in snapshot["evidence"]
    }
    for edge in snapshot["graph"]["edges"]:
        target = edge["target"]
        if target not in known_refs and target.removeprefix("file:") not in known_refs:
            finding(
                "continuity.unresolved-dependency",
                "WS04",
                "question",
                "Dependency " + target + " has no captured source/record.",
                "Resolve and retain this dependency before relying on the handoff.",
            )
    states = {
        "execution": {"status": "unknown", "provenance": "no structured execution status"},
        "capture": {
            "status": "partial" if snapshot["events"] else "unknown",
            "provenance": "bounded local public events",
        },
        "remote_verification": {
            "status": "unknown",
            "fresh_remote_check": False,
            "assertions": snapshot["trace_assertions"],
        },
        "artifact_acceptance": {
            "status": "unknown",
            "provenance": "no explicit domain review assertion",
        },
    }
    body = snapshot["work"]["body"]
    declared_states = body.get("states", {})
    if not isinstance(declared_states, dict):
        raise ValueError("states must be an object")
    for key in ("execution", "capture", "artifact_acceptance"):
        if key in declared_states:
            if not isinstance(declared_states[key], dict) or not isinstance(
                declared_states[key].get("status"), str
            ):
                raise ValueError("Declared states need status objects")
            states[key] = {**declared_states[key], "provenance": "owner assertion"}
    executions = []
    for assertion in snapshot["owner_assertions"]:
        owner_body = assertion["body"]
        payload = owner_body.get("payload", {})
        if isinstance(payload, dict) and "execution_status" in payload:
            executions.append(
                {
                    "status": payload["execution_status"],
                    "source_ref": assertion["source_ref"],
                    "run_id": payload.get("run_id"),
                }
            )
    if executions:
        states["execution"] = {
            "status": "recorded",
            "runs": executions,
            "provenance": "legacy owner assertions",
        }
    if snapshot["trace_assertions"]:
        states["remote_verification"]["status"] = "dated assertion"
    acceptance = states["artifact_acceptance"]
    if acceptance["status"] != "accepted" or not acceptance.get("review_ref"):
        finding(
            "acceptance.not-observed",
            "WS01",
            "question",
            "Artifact semantic acceptance is not evidenced by execution or trace completion.",
            "Obtain the deciding artifact review from its domain owner.",
        )
    workstreams = []
    for ws in ("WS00", "WS01", "WS02", "WS03", "WS04", "WS05"):
        own = [f for f in findings if f["ws"] == ws]
        status = (
            "error"
            if any(f["severity"] == "error" for f in own)
            else "question"
            if any(f["severity"] == "question" for f in own)
            else "no structural contradiction observed"
        )
        workstreams.append(
            {
                "id": ws,
                "status": status,
                "finding_ids": [f["id"] for f in own],
                "reviewed": False,
            }
        )
    return {
        "findings": findings,
        "workstreams": workstreams,
        "distinctions": distinctions,
        "states": states,
        "accounting_partitions": list(partitions.values()),
        "learning_lineage": learning_state,
    }
