"""Fictional scenarios exercising the reference without live models or tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .kernel import Harness, Record, Ref, Store

NOW = "2026-09-05T12:00:00+00:00"
LATER = "2026-09-05T12:10:00+00:00"


def body(
    identity: str,
    kind: str,
    *,
    work: str = "research-001",
    status: str = "reported",
    roles: tuple[str, ...] = ("working_context",),
    refs: tuple[Ref, ...] = (),
    **payload: Any,
) -> dict[str, Any]:
    return {
        "id": identity,
        "work_id": work,
        "kind": kind,
        "roles": list(roles),
        "status": status,
        "provenance": ["fictional-fixture:demo-v1"],
        "scope": ["fictional-reference-only"],
        "dependencies": [ref.as_dict() for ref in refs],
        "payload": payload,
    }


def write(store: Store, value: dict[str, Any], *, expected: int = 0) -> Record:
    return store.commit(
        value, expected=expected, key=f"demo:{value['id']}:{expected + 1}", now=NOW
    )


def seed(store: Store) -> dict[str, Record]:
    work = write(
        store,
        body(
            "research-001",
            "work",
            status="grounded",
            title="Fictional competitor landscape",
            outcome="A qualified comparison brief for internal exploration",
            operative_interpretation=(
                "Classify possible substitutes without claiming launch dates or causality"
            ),
            alternatives=[
                "An exact product substitute",
                "An adjacent product with shared ingredients",
            ],
            domain_adequacy="assessed",
            domain_basis="Fictional domain fixture; no real market research",
        ),
    )
    observation = write(
        store,
        body(
            "source-claim",
            "observation",
            roles=("raw_history",),
            observed_at=NOW,
            world_time=None,
            value="Source S says product X launched in March",
            process="Fictional ingredient lookup exposed source S",
            max_age_seconds=3600,
            comparability_key="fictional-source-S:launch-assertion:v1",
        ),
    )
    warrant = write(
        store,
        body(
            "landscape-warrant",
            "warrant",
            refs=(observation.ref,),
            status="bounded",
            purpose="Use a possible substitute as an internal research lead",
            rationale=(
                "A shared ingredient supports investigation; "
                "it does not establish direct competition"
            ),
            claim_kind="classification",
            permitted_uses=["explore", "report", "execute", "reuse"],
            conditions={"use_mode": "qualified_internal_lead"},
            alternatives=["Different use case", "Different market"],
            defeaters=["No overlap in customer need"],
        ),
    )
    artifact = write(
        store,
        body(
            "comparison-brief",
            "artifact",
            refs=(warrant.ref,),
            status="bounded",
            roles=("artifact", "working_context"),
            text=(
                "Product X is a possible substitute to investigate; "
                "its launch date is unverified."
            ),
            acceptance="Qualified internal landscape only",
            historical_completion={"at": NOW, "scope": "qualified internal research lead"},
        ),
    )
    unaffected = write(
        store,
        body(
            "research-format",
            "artifact",
            status="grounded",
            roles=("artifact",),
            text="Formatting template independent of the competitor claim",
        ),
    )
    action = write(
        store,
        body(
            "save-brief",
            "action",
            refs=(artifact.ref,),
            status="prepared",
            shape={
                "operation": "simulate_save",
                "target": "fictional-internal-library",
                "parameters": {"artifact_id": artifact.id, "revision": artifact.revision},
            },
        ),
    )
    uncertainty = write(
        store,
        body(
            "launch-date-question",
            "uncertainty",
            status="open",
            purpose="Establish a world-time launch claim if one is needed for publication",
            blocks_uses=["publish"],
            hypotheses=["March launch", "March announcement only"],
            next_inquiry=(
                "Find dated primary launch evidence; distinguish announcement and availability"
            ),
        ),
    )
    frontier = write(
        store,
        body(
            "adjacent-product",
            "frontier",
            status="candidate",
            cue="Shared ingredient in the fictional source",
            next_inquiry=(
                "Compare actual customer needs and availability before classifying competition"
            ),
            exploration_limit="One targeted comparison, then reassess inquiry value",
        ),
    )
    candidate = write(
        store,
        body(
            "ingredient-learning",
            "learning",
            refs=(observation.ref,),
            status="candidate",
            promoted=False,
            proposition="Ingredient relationships might suggest competitor inquiries",
            permitted_uses=[],
            conditions={},
        ),
    )
    return {
        r.kind if r.kind not in {"artifact"} else r.id: r
        for r in (
            work,
            observation,
            warrant,
            artifact,
            unaffected,
            action,
            uncertainty,
            frontier,
            candidate,
        )
    }


def markdown_capsule(capsule: dict[str, Any]) -> str:
    p = capsule["work"]["payload"]
    lines = [
        f"# {p['title']}",
        "",
        f"Outcome: {p['outcome']}",
        "",
        f"Current interpretation: {p['operative_interpretation']}",
        "",
        f"Reconstructed at: {capsule['reconstructed_at']}",
        "",
        capsule["coverage"],
        "",
        "## Current records and material dependencies",
        "",
    ]
    for r in capsule["records"]:
        dependencies = (
            ", ".join(f"{d['id']}@{d['revision']}" for d in r["dependencies"]) or "none"
        )
        lines.append(
            f"- **{r['id']}@{r['revision']}** ({r['kind']}; {r['status']}); "
            f"depends on {dependencies}."
        )
    lines += ["", "## Agenda", ""]
    lines += [f"- {a['operation']}: {a['target']}" for a in capsule["agenda"]]
    lines += ["", "## Historical simulation outcomes", ""]
    for receipt in capsule["simulation_receipts"]:
        lines.append(
            f"- {receipt['action']['id']}: simulated at {receipt['recorded_at']}; "
            "no external effect."
        )
    lines += [
        "",
        "The JSON capsule carries full provenance, payloads, scope, and conditions.",
        "",
    ]
    return "\n".join(lines)


def run_demo(path: str, output: str) -> dict[str, Any]:
    store = Store(path)
    try:
        if store.history():
            raise ValueError(
                "Demo requires an empty database; choose a new path to preserve earlier runs"
            )
        records = seed(store)
        harness = Harness(store)
        context = {"use_mode": "qualified_internal_lead"}
        artifact = records["comparison-brief"]
        action = records["action"]
        before = harness.gate(artifact.ref, "report", now=NOW, context=context)
        external = harness.gate(artifact.ref, "publish", now=NOW, context=context)
        grant = harness.authorize(
            action.ref,
            actor="fictional-demo-operator",
            expires_at="2026-09-05T13:00:00+00:00",
            key="demo-grant",
            now=NOW,
            context=context,
        )
        receipt = harness.simulate(action.ref, grant.ref, now=NOW, context=context)
        retry = harness.simulate(action.ref, grant.ref, now=NOW, context=context)
        correction = body(
            "source-claim",
            "observation",
            roles=("raw_history",),
            observed_at=LATER,
            world_time=None,
            value="Source S corrects March: it was an announcement, not a launch",
            process="Fictional source re-observation",
            max_age_seconds=3600,
            comparability_key="fictional-source-S:launch-assertion:v1",
        )
        revised = store.commit(correction, expected=1, key="demo:source-correction", now=LATER)
        after = harness.gate(artifact.ref, "report", now=LATER, context=context)
        try:
            harness.simulate(action.ref, grant.ref, now=LATER, context=context)
            stale_action_blocked = False
        except ValueError:
            stale_action_blocked = True
        impact = store.impact(revised.id)
        write(
            store,
            body(
                "software-001",
                "work",
                work="software-001",
                status="grounded",
                title="Fictional parser repair",
                outcome="A locally verified parser fix",
                operative_interpretation=(
                    "Fix the reproduced parser failure; deployment is separate"
                ),
                domain_adequacy="assessed",
                domain_basis="Fictional software-maintenance fixture",
            ),
        )
        test_result = write(
            store,
            body(
                "parser-test",
                "observation",
                work="software-001",
                roles=("raw_history",),
                status="computed",
                observed_at=NOW,
                world_time=NOW,
                world_time_basis="Fictional local test execution time",
                process="Deterministic fictional test adapter",
                value={"tests": 3, "failures": 0},
            ),
        )
        test_warrant = write(
            store,
            body(
                "parser-warrant",
                "warrant",
                work="software-001",
                refs=(test_result.ref,),
                status="grounded",
                purpose="Report local verification for the fixture",
                rationale=(
                    "The fixture covers the reported parsing cases; "
                    "production behavior remains unobserved"
                ),
                permitted_uses=["report"],
                conditions={},
            ),
        )
        report = {
            "data": "Fictional fixtures only",
            "reference_version": "0.1",
            "qualified_report_before_change": before.as_dict(),
            "unjustified_publication": external.as_dict(),
            "local_simulation_receipt": receipt,
            "retry_returns_same_receipt": receipt == retry,
            "qualified_report_after_change": after.as_dict(),
            "stale_authorized_action_blocked": stale_action_blocked,
            "impact_surface": list(impact),
            "unaffected_template_preserved": "research-format" not in impact,
            "historical_observation_preserved": store.get("source-claim", 1).payload["value"],
            "world_time_still_unknown": revised.payload["world_time"] is None,
            "software_local_report": harness.gate(
                test_warrant.ref, "report", now=NOW
            ).as_dict(),
            "software_unjustified_deployment": harness.gate(
                test_warrant.ref, "execute", now=NOW
            ).as_dict(),
        }
        # Reopen the actual file, rather than only demonstrating an in-memory context rebuild.
        store.close()
        store = Store(path)
        capsule = Harness(store).capsule("research-001", now=LATER)
        report["restart_preserves_work_identity"] = capsule["work"]["id"] == "research-001"
        report["restart_preserves_recovery_agenda"] = any(
            entry["operation"] == "reassess_dependencies" for entry in capsule["agenda"]
        )
        report["restart_preserves_prior_action_outcome"] = (
            len(capsule["simulation_receipts"]) == 1
        )
        dest = Path(output)
        dest.mkdir(parents=True, exist_ok=True)
        for name, value in (("report.json", report), ("capsule.json", capsule)):
            (dest / name).write_text(json.dumps(value, indent=2) + "\n")
        (dest / "capsule.md").write_text(markdown_capsule(capsule))
        return report
    finally:
        store.close()
