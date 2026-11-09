"""CLI and session-shell routes for shared work, assessment and handoff services."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from . import assessment
from .assessment_sources import ProjectTarget, project_root
from .handoff import pack_handoff, preview_handoff, verify_handoff
from .project_scope import ProjectRef
from .session_binding import (
    BindingRequest,
    Bound,
    Intent,
    RefusalKind,
    SessionBindingRefusal,
    bind_session,
    environment_session_id,
)
from .store import Store, launch_source_binding

COMMANDS = {"work", "check", "review", "handoff"}
SESSION_HELP = "Astra session ID this command acts on (default: ASTRA_SESSION_ID)"


def configure(commands: argparse._SubParsersAction) -> None:
    work = commands.add_parser("work", help="List or select explicit project-session work")
    actions = work.add_subparsers(dest="work_action", required=True)
    listing = actions.add_parser("list")
    listing.add_argument("--json", action="store_true")
    select = actions.add_parser("select")
    select.add_argument("ref")
    select.add_argument("--lane")
    select.add_argument("--worker")
    select.add_argument("--session", help=SESSION_HELP)
    actions.add_parser("clear").add_argument("--session", help=SESSION_HELP)
    check = commands.add_parser(
        "check", help="Assess exact source versions; no semantic certification"
    )
    check.add_argument("--work")
    check.add_argument("--session", help=SESSION_HELP)
    check.add_argument("--json", action="store_true")
    check.add_argument("--read-only", action="store_true")
    check.add_argument("--input")
    check.add_argument("--input-template", action="store_true")
    review = commands.add_parser(
        "review", help="Inspect or explicitly review a saved assessment"
    )
    review.add_argument("--work")
    review.add_argument("--session", help=SESSION_HELP)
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
        action.add_argument("--session", help=SESSION_HELP)
        action.add_argument("--json", action="store_true")
        if name == "verify":
            action.add_argument("--file", required=True)
        else:
            action.add_argument("--budget", type=int, default=256_000)
        if name == "pack":
            action.add_argument("--output", required=True)


def _request(
    args: argparse.Namespace,
    store: Store,
    target: ProjectTarget,
    attached: str | None,
    environment: Mapping[str, str],
) -> BindingRequest:
    """Bind to the Project's existing session: attached shell, --session, then environment."""
    return BindingRequest(
        store=store,
        intent=Intent.EXISTING_ONLY,
        environment=environment,
        project=target,
        attached=attached,
        explicit=getattr(args, "session", None),
    )


def _bound(request: BindingRequest) -> dict | None:
    """The bound session's record, or None when the command names none and none is sole."""
    target = request.project
    if (
        target is not None
        and not isinstance(target, ProjectRef)
        and not (project_root(target) / ".astra/project.json").exists()
        and not (request.attached or request.explicit)
        and environment_session_id(request.environment) is None
    ):
        return None  # Reads in an unadopted project act on no session and never adopt it.
    try:
        result = bind_session(request)
    except SessionBindingRefusal as refusal:
        if (
            request.intent is Intent.REQUIRE_EXPLICIT
            and refusal.kind is RefusalKind.EXPLICIT_SESSION_REQUIRED
        ):
            return None
        raise
    return result.session if isinstance(result, Bound) else None


def selected_sources(
    session: dict | None, work_ref: str, *, project_ref: ProjectRef | None = None
) -> list[dict]:
    """Bind verified saved launches, never reinterpret logs from current selection."""
    result = []
    record = session or {}
    from .project_scope import load_project_ref, resolve_project

    selected = project_ref
    if selected is None and record.get("replica_id"):
        private_root = record.get("private_state_root")
        private_path = Path(private_root) if isinstance(private_root, str) else None
        selected = resolve_project(
            Path(record["project"]),
            record.get("project_id"),
            state_root=private_path.parent.parent if private_path is not None else None,
        )
    if selected is not None:
        load_project_ref(selected)
        if (
            record.get("project") != str(selected.repository)
            or record.get("project_id") != selected.project_id
            or (
                selected.kind == "internal"
                and (
                    record.get("replica_id") != selected.require_replica()
                    or record.get("private_state_root") != str(selected.private_state_root)
                )
            )
        ):
            raise ValueError("Native source is not bound to the selected project replica")
    for source in record.get("sources", []):
        if source.get("work_ref") != work_ref:
            continue
        source = dict(source)
        launch_id = source.get("launch_id") or source.get("run_id")
        if launch_id:
            receipt = next(
                (
                    item
                    for item in record.get("launches", [])
                    if item["id"] == launch_id and item["provider"] == source["provider"]
                ),
                None,
            )
            if receipt is not None:
                if receipt.get("work_ref") != work_ref:
                    raise ValueError("Native source Work conflicts with its saved launch")
                if receipt.get("log_path") not in {None, source["path"]}:
                    raise ValueError("Native source path conflicts with its saved launch")
                binding = launch_source_binding(source, receipt, Path(record["project"]))
                if source.get("provider_session_id") not in {
                    None,
                    binding["provider_session_id"],
                }:
                    raise ValueError("Native source identity conflicts with its saved launch")
                source = binding
                if selected is not None:
                    scope = {
                        "project_id": selected.project_id,
                        "project": str(selected.repository),
                        "replica_id": selected.replica_id,
                    }
                    for key, value in scope.items():
                        if source.get(key, value) != value or receipt.get(key, value) != value:
                            raise ValueError(
                                "Native source is not bound to the selected project replica"
                            )
                    source.update(scope)
            else:
                # Historical Astra aliases without a launch receipt never select
                # a native run, even if supplied fields claim a current identity.
                source.update(launch_id=launch_id, provider_session_id=None)
        result.append(source)
    return result


def dispatch(
    args: argparse.Namespace,
    store: Store,
    project: ProjectTarget,
    session_id: str | None = None,
    *,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Run a work, check, review or handoff command.

    ``session_id`` is the attached shell's session; ``environment`` is the launch
    environment the CLI edge hands in (``None`` means none: this never reads the process).
    """
    target = project
    project = project_root(target)
    request = _request(
        args, store, target, session_id, {} if environment is None else environment
    )
    if args.command == "work" and args.work_action == "list":
        # A project-wide listing needs no session selected, so several bound sessions do
        # not block it, but a session that was named is still checked before reading.
        _bound(replace(request, intent=Intent.REQUIRE_EXPLICIT))
        listing = assessment.work_listing(target)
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
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    session = _bound(request)
    if args.command == "work":
        if session is None:
            # Nothing is bound yet: ask again for the Project's Standing session.
            standing = bind_session(replace(request, intent=Intent.REUSE_STANDING))
            if not isinstance(standing, Bound):
                raise RuntimeError("Reuse standing always binds or refuses")
            session = standing.session
        result = store.select_work(
            session["id"],
            args.ref if args.work_action == "select" else None,
            lane=getattr(args, "lane", None),
            worker=getattr(args, "worker", None),
            project_ref=target if isinstance(target, ProjectRef) else None,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    ref = getattr(args, "work", None) or (session or {}).get("work_ref")
    if (
        isinstance(target, ProjectRef)
        and target.kind == "internal"
        and args.command == "handoff"
    ):
        raise ValueError("Internal handoff requires a project-scoped handoff service")
    if args.command == "handoff" and args.handoff_action == "verify":
        result = verify_handoff(project, args.file, getattr(args, "work", None))
    else:
        if not ref:
            raise ValueError(
                "Specify --work REF or use astra work select REF; this session is unassigned"
            )
        if args.command == "check":
            sources = selected_sources(
                session,
                ref,
                project_ref=store.project_ref_for_session(session["id"]) if session else None,
            )
            if isinstance(target, ProjectRef) and target.kind == "internal":
                sources = [
                    {**source, "project_id": source.get("project_id", target.project_id)}
                    for source in sources
                ]
            if args.input_template:
                if args.input:
                    raise ValueError("Use --input-template or --input, not both")
                result = assessment.assessment_input_template(target, ref, sources=sources)
            else:
                result = assessment.assess(
                    target,
                    ref,
                    sources=sources,
                    persist=not args.read_only,
                    input_file=args.input,
                )
        elif args.command == "review":
            history = assessment.assessment_history(target, ref)
            assessment_id = args.assessment or (history[0]["id"] if history else None)
            if not assessment_id:
                raise ValueError("No saved assessment; run astra check first")
            receipt = assessment.read_assessment(target, assessment_id)
            if receipt["work_ref"] != ref:
                raise ValueError("Assessment belongs to another work reference")
            fields = (args.reviewer, args.rationale, args.expected_digest)
            if args.verdict:
                if not all(fields):
                    raise ValueError(
                        "Review mutation requires --reviewer, --rationale and --expected-digest"
                    )
                result = assessment.review_assessment(
                    target,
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
