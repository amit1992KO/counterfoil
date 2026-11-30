"""Create a fresh temporary, synthetic review project; start no model or server."""

from __future__ import annotations

import hashlib
import json
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Any

REPOSITORY = Path(__file__).resolve().parents[2]


def main() -> None:
    sys.path.insert(0, str(REPOSITORY))

    from counterfoil_session.project import initialize, primitive_store
    from counterfoil_session.store import Store

    demo_root = Path(tempfile.mkdtemp(prefix="counterfoil-review-demo-")).resolve()
    project = demo_root / "synthetic-review"
    project.mkdir(exist_ok=True)
    (project / "docs").mkdir(exist_ok=True)
    source = project / "docs" / "source.md"
    source.write_text(
        "# Synthetic comparison\n\n"
        "Treatment and control both use the same definition settings.\n"
        "The designated baseline follows the event. "
        "Correct the comparison before relying on it.\n"
    )
    initialize(project)
    db = primitive_store(project)

    def put(
        identity: str,
        kind: str,
        body: dict[str, Any],
        links: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    ) -> dict[str, Any]:
        return db.put(
            {
                "id": identity,
                "kind": kind,
                "expected_revision": 0,
                "write_key": "seed-" + identity,
                "body": body,
                "links": [
                    {"relation": relation, "target": target} for relation, target in links
                ],
            }
        )

    put(
        "review-destination",
        "work",
        {
            "outcome": "Decide whether the destination comparison supports the report",
            "acceptance": [
                "An informative control and suitable pre-event baseline",
                "Capabilities match the captured record",
            ],
            "title": "Destination comparison",
            "lane": "alpha",
            "owner": "Fixture owner",
            "evidence": [
                {
                    "path": "docs/source.md",
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    "mandatory": True,
                }
            ],
            "checks": {
                "capabilities": {
                    "required": ["source-review", "comparison", "page-check", "accounting"],
                    "declared": ["source-review", "comparison", "page-check", "accounting"],
                    "observed": [
                        {"capability": v, "stage": "loaded", "evidence_ref": "docs/source.md"}
                        for v in ["source-review", "comparison"]
                    ],
                    "capture": "partial",
                },
                "comparisons": [
                    {
                        "id": "definition-test",
                        "treatment": {"definition": "default"},
                        "control": {"definition": "default"},
                        "baseline_at": "2026-08-31T09:00:00Z",
                        "event_at": "2026-08-30T09:00:00Z",
                    }
                ],
                "accounting": {
                    "not_applicable": True,
                    "reason": "This fixture makes no metered calls",
                },
                "learning": {
                    "not_applicable": True,
                    "reason": "The candidate below is discussed, not applied",
                },
            },
        },
    )
    put(
        "source-observation",
        "evidence",
        {
            "source": "docs/source.md",
            "observed_at": "2026-09-06T10:00:00Z",
            "version": hashlib.sha256(source.read_bytes()).hexdigest(),
            "work_id": "review-destination",
        },
        [("supports", "review-destination")],
    )
    put(
        "supported-claim",
        "claim",
        {
            "statement": "The supplied settings do not distinguish the treatment",
            "classification": "computed",
            "evidence": ["source-observation"],
            "warrant": "Canonical settings are identical",
            "limits": ["This is a synthetic supplied record"],
            "work_id": "review-destination",
        },
        [("based-on", "source-observation")],
    )
    put(
        "control-question",
        "inquiry",
        {
            "question": "Can definition settings distinguish the two legs?",
            "alternatives": [
                "No change in measured definition",
                "Different definition alters the comparison",
            ],
            "discriminator": (
                "Compare meaningfully different settings using a comparable earlier baseline"
            ),
            "stop_condition": "Stop if the available data cannot decide",
            "work_id": "review-destination",
        },
        [("investigates", "supported-claim")],
    )
    put(
        "comparison-correction",
        "change",
        {
            "previous": "Control confirms treatment",
            "current": "Comparison does not distinguish treatment",
            "classification": "interpretation",
            "basis": ["source-observation"],
            "work_id": "review-destination",
        },
        [("corrects", "supported-claim")],
    )
    put(
        "next-review",
        "handoff",
        {
            "work_id": "review-destination",
            "next_action": "Fixture owner chooses a valid contrast",
            "read_versions": {"source-observation": 1},
            "omissions": ["Native log coverage is partial"],
        },
        [("carries", "comparison-correction")],
    )
    put(
        "control-lesson",
        "learning",
        {
            "lesson": "Identical settings cannot discriminate that treatment",
            "scope": "Comparisons of the same measurement definition",
            "mechanism": "There is no changed input dimension",
            "evidence": ["comparison-correction"],
            "counterexamples": ["A genuine placebo design requires separate interpretation"],
            "status": "candidate",
            "work_id": "review-destination",
        },
        [("learns-from", "comparison-correction")],
    )
    put(
        "bounded-handoff",
        "work",
        {
            "outcome": "Prepare a bounded handoff of the corrected status",
            "acceptance": ["Preserve the source version and named limits"],
            "title": "Carry the corrected status",
            "lane": "program",
            "owner": "Program reviewer",
            "evidence": [{"path": "docs/source.md", "mandatory": True}],
            "checks": {
                name: {
                    "not_applicable": True,
                    "reason": "This handoff fixture does not make a " + name + " claim",
                }
                for name in ["capabilities", "comparisons", "accounting", "learning"]
            },
        },
    )
    store = Store(demo_root / "private-session-state")
    session = store.project_session(project)
    print(
        json.dumps(
            {"project": str(project), "state": str(store.root), "session": session["id"]},
            indent=2,
        )
    )
    print("Open this synthetic project in the inspector:")
    print(
        shlex.join(
            [
                sys.executable,
                str(REPOSITORY / "counterfoil_session/run.py"),
                "--state-dir",
                str(store.root),
                "inspect",
                session["id"],
            ]
        )
    )


if __name__ == "__main__":
    main()
