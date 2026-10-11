"""CLI and session-shell routes for shared work, assessment and handoff services."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import assessment
from .assessment_sources import ProjectTarget, project_root
from .handoff import pack_handoff, preview_handoff, verify_handoff
from .project_scope import ProjectRef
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


def project_sessions(store: Store, project: ProjectTarget) -> list[dict]:
    """Every durable session bound to this exact project identity, newest first."""
    from .project import load_project

    root = project_root(project)
    if not (root / ".astra/project.json").exists():
        return []
    identity = (
        project.project_id
        if isinstance(project, ProjectRef)
        else load_project(root)["project_id"]
    )
    result = []
    for entry in store.sessions():
        if entry["project"] != str(root):
            continue
        current = store.read(entry["id"])
        if current.get("project_id") == identity and current.get("method_source") == "project":
            result.append(entry)
    return result


def explicit_session(args: argparse.Namespace, session_id: str | None) -> str | None:
    """Explicit selection only: an attached shell, then --session, then the launch env.

    ASTRA_SESSION_ID is exported into every Astra-launched worker, so a worker's
    own commands act on its own session without naming it. It is an explicit
    binding made at launch, not an ambient guess made at read time.
    """
    requested = getattr(args, "session", None)
    if session_id and requested and requested != session_id:
        raise ValueError(
            f"This shell is attached to session {session_id}; "
            f"--session {requested} would act on a different session"
        )
    return session_id or requested or os.environ.get("ASTRA_SESSION_ID") or None


def _session(store: Store, project: ProjectTarget, session_id: str | None) -> dict | None:
    root = project_root(project)
    if session_id:
        try:
            current = store.for_launch(
                session_id,
                project_ref=project if isinstance(project, ProjectRef) else None,
            )
        except FileNotFoundError as exc:
            raise ValueError(
                f"Session {session_id} is not saved in {store.root}; "
                "list the sessions this state directory holds"
            ) from exc
        if Path(current["project"]) != root or (
            isinstance(project, ProjectRef) and current.get("project_id") != project.project_id
        ):
            raise ValueError("Session belongs to a different project")
        return current
    # Reads never create a session or select one from another project — and never
    # pick one of several: an unnamed choice among many is refused with the list.
    bound = project_sessions(store, project)
    if not bound:
        return None
    if len(bound) > 1:
        listing = "\n".join(
            f"  {entry['id']}  {entry['created_at']}  "
            f"{entry['purpose'] or 'no purpose recorded'}"
            for entry in bound
        )
        raise ValueError(
            f"{len(bound)} Astra sessions are bound to this project. Name one with "
            "--session ID or ASTRA_SESSION_ID; Astra does not choose for you:\n" + listing
        )
    return store.for_launch(
        bound[0]["id"],
        project_ref=project if isinstance(project, ProjectRef) else None,
    )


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
) -> int:
    target = project
    project = project_root(target)
    chosen = explicit_session(args, session_id)
    if args.command == "work" and args.work_action == "list":
        # A project-wide listing needs no session selected, but a session that was
        # named explicitly is still checked against this project before reading.
        if chosen:
            _session(store, target, chosen)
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
    session = _session(store, target, chosen)
    if args.command == "work":
        if session is None:
            if isinstance(target, ProjectRef) and target.kind == "internal":
                raise ValueError("Internal work selection requires a saved project session")
            from .project import load_project

            load_project(project)  # Adoption must already be explicit.
            session = store.project_session(project)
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
