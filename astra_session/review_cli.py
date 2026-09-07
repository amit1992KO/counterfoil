"""CLI and session-shell routes for shared work, assessment and handoff services."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import assessment
from .handoff import pack_handoff, preview_handoff, verify_handoff
from .store import Store, launch_source_binding

COMMANDS = {"work", "check", "review", "handoff"}


def configure(commands: argparse._SubParsersAction) -> None:
    work = commands.add_parser("work", help="List or select explicit project-session work")
    actions = work.add_subparsers(dest="work_action", required=True)
    listing = actions.add_parser("list")
    listing.add_argument("--json", action="store_true")
    select = actions.add_parser("select")
    select.add_argument("ref")
    select.add_argument("--lane")
    select.add_argument("--worker")
    actions.add_parser("clear")
    check = commands.add_parser(
        "check", help="Assess exact source versions; no semantic certification"
    )
    check.add_argument("--work")
    check.add_argument("--json", action="store_true")
    check.add_argument("--read-only", action="store_true")
    check.add_argument("--input")
    check.add_argument("--input-template", action="store_true")
    review = commands.add_parser(
        "review", help="Inspect or explicitly review a saved assessment"
    )
    review.add_argument("--work")
    review.add_argument("--assessment")
    review.add_argument("--verdict", choices=sorted(assessment.VERDICTS))
    review.add_argument("--reviewer")
    review.add_argument("--rationale")
    review.add_argument("--expected-digest")
    review.add_argument("--json", action="store_true")
    handoff = commands.add_parser(
        "handoff", help="Preview, pack or verify an exact review-bound JSON envelope"
    )
    actions = handoff.add_subparsers(dest="handoff_action", required=True)
    for name in ("preview", "pack", "verify"):
        action = actions.add_parser(name)
        action.add_argument("--work")
        action.add_argument("--json", action="store_true")
        if name == "verify":
            action.add_argument("--file", required=True)
        else:
            action.add_argument("--budget", type=int, default=256_000)
        if name == "pack":
            action.add_argument("--output", required=True)


def _session(store: Store, project: Path, session_id: str | None) -> dict | None:
    if session_id:
        current = store.for_launch(session_id)
        if Path(current["project"]) != project:
            raise ValueError("Session belongs to a different project")
        return current
    # Reads never create a session or select one from another project.
    from .project import load_project

    if not (project / ".astra/project.json").exists():
        return None
    identity = load_project(project)["project_id"]
    for entry in store.sessions():
        if entry["project"] == str(project):
            current = store.read(entry["id"])
            if (
                current.get("project_id") == identity
                and current.get("method_source") == "project"
            ):
                return store.for_launch(entry["id"])
    return None


def selected_sources(session: dict | None, work_ref: str) -> list[dict]:
    """No ambient discovery or relabeling old logs from today's selection."""
    result = []
    for source in (session or {}).get("sources", []):
        if source.get("work_ref") != work_ref:
            continue
        source = dict(source)
        if "launch_id" not in source and source.get("run_id"):
            receipt = next(
                (
                    item
                    for item in session.get("launches", [])
                    if item["id"] == source["run_id"]
                    and item["provider"] == source["provider"]
                    and item.get("work_ref") == work_ref
                ),
                None,
            )
            if receipt is not None:
                source = launch_source_binding(source, receipt, Path(session["project"]))
            else:
                # Saved run_id is the historical Astra namespace. Without its
                # receipt it must never act as an explicit native run selector.
                source.update(launch_id=source["run_id"], provider_session_id=None)
        result.append(source)
    return result


def dispatch(
    args: argparse.Namespace, store: Store, project: Path, session_id: str | None = None
) -> int:
    project = project.expanduser().resolve(strict=True)
    session = _session(store, project, session_id)
    if args.command == "work":
        if args.work_action == "list":
            listing = assessment.work_listing(project)
            result = listing["works"]
            for item in listing["coverage"]["omitted"]:
                print(f"Coverage omitted: {item['path']} — {item['reason']}", file=sys.stderr)
            if not args.json:
                for row in result:
                    print(
                        f"{row['work_ref']}  {row['title']}  "
                        f"owner: {row['owner']}  lane: {row['lane']}"
                    )
                return 0
        else:
            if session is None:
                from .project import load_project

                load_project(project)  # Adoption must already be explicit.
                session = store.project_session(project)
            result = store.select_work(
                session["id"],
                args.ref if args.work_action == "select" else None,
                lane=getattr(args, "lane", None),
                worker=getattr(args, "worker", None),
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    ref = getattr(args, "work", None) or (session or {}).get("work_ref")
    if args.command == "handoff" and args.handoff_action == "verify":
        result = verify_handoff(project, args.file, getattr(args, "work", None))
    else:
        if not ref:
            raise ValueError(
                "Specify --work REF or use astra work select REF; this session is unassigned"
            )
        if args.command == "check":
            sources = selected_sources(session, ref)
            if args.input_template:
                if args.input:
                    raise ValueError("Use --input-template or --input, not both")
                result = assessment.assessment_input_template(project, ref, sources=sources)
            else:
                result = assessment.assess(
                    project,
                    ref,
                    sources=sources,
                    persist=not args.read_only,
                    input_file=args.input,
                )
        elif args.command == "review":
            history = assessment.assessment_history(project, ref)
            assessment_id = args.assessment or (history[0]["id"] if history else None)
            if not assessment_id:
                raise ValueError("No saved assessment; run astra check first")
            receipt = assessment.read_assessment(project, assessment_id)
            if receipt["work_ref"] != ref:
                raise ValueError("Assessment belongs to another work reference")
            fields = (args.reviewer, args.rationale, args.expected_digest)
            if args.verdict:
                if not all(fields):
                    raise ValueError(
                        "Review mutation requires --reviewer, --rationale and --expected-digest"
                    )
                result = assessment.review_assessment(
                    project,
                    assessment_id,
                    args.verdict,
                    args.reviewer,
                    args.rationale,
                    expected_digest=args.expected_digest,
                )
            else:
                if any(fields):
                    raise ValueError(
                        "Explicit --verdict is required for review decision fields"
                    )
                result = receipt
        elif args.handoff_action == "preview":
            result = preview_handoff(project, ref, args.budget)
        else:
            result = pack_handoff(project, ref, args.output, args.budget)
    if args.command == "check" and not args.json and not args.input_template:
        print(
            f"Assessment {result['id']}  digest {result['digest']}  "
            f"persisted: {result['persisted']}"
        )
        for finding in result["findings"]:
            print(
                f"{finding['severity']} [{finding['ws']}] {finding['message']}\n"
                f"  Owner: {finding['owner']}\n  Next: {finding['next_action']}"
            )
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "check" and any(
        item["severity"] == "error" for item in result.get("findings", [])
    ):
        return 1
    return 1 if result.get("ready") is False else 0
