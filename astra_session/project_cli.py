"""Project-aware entry and local record operations; no business connector calls."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from .project import (
    discover_project,
    initialize,
    load_project,
    primitive_store,
    project_context,
    read_json,
    revise_method,
)
from .session_binding import BindingRequest, Bound, Intent, bind_session
from .store import RevisionConflict, Store


def current_project() -> Path:
    project = discover_project(Path.cwd())
    if project is None:
        raise ValueError("Enter a project directory or use astra init /path/to/project")
    return project


def enter(
    store: Store,
    project: Path,
    provider: str | None = None,
    extra: list[str] | None = None,
    *,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Enter the Project's Saved session: the Session binding reuses its Standing session.

    ``environment`` is the launch environment the binding reads ``ASTRA_SESSION_ID`` from.
    Callers that pass none (the plain and welcome entries in ``cli.py``) get the process
    environment; tests and embedded callers pass their own mapping.
    """
    from .cli import shell
    from .launch import launch

    manifest = initialize(project)
    bound = bind_session(
        BindingRequest(
            store=store,
            intent=Intent.REUSE_STANDING,
            environment=os.environ if environment is None else environment,
            project=project,
        )
    )
    assert isinstance(bound, Bound), "reuse-standing always binds or refuses"
    session = bound.session
    print(
        f"Astra project: {project}\nMethod: {manifest['method_version']} / "
        f"revision {session['method_revision']}\n"
        f"Project ID: {manifest['project_id']}\nOwners: {project / '.astra/project.json'}",
        file=sys.stderr,
    )
    if provider:
        args = extra or []
        if args[:1] == ["--"]:
            args = args[1:]
        return launch(store, session["id"], provider, args)
    return shell(store, session["id"])


def configure(commands: argparse._SubParsersAction) -> None:
    from . import runtime_cli

    init = commands.add_parser(
        "init", help="Adopt this project and create only missing Astra primitives"
    )
    init.add_argument("project", nargs="?", default=".")
    init.add_argument("--owners", type=Path, help="Explicit astra-owners-v1 JSON configuration")
    for provider in ("claude", "codex", "gemini"):
        native = commands.add_parser(
            provider, help=f"Activate this project and start {provider}"
        )
        native.add_argument("provider_args", nargs=argparse.REMAINDER)
    run = commands.add_parser(
        "run", help="Activate this project and start a named native or custom provider"
    )
    run.add_argument("provider")
    run.add_argument("provider_args", nargs=argparse.REMAINDER)
    new = commands.add_parser(
        "new", help="Create a fresh project-bound session without opening a provider"
    )
    new.add_argument("project", nargs="?", default=".")
    new.add_argument("--purpose", default="")
    session = commands.add_parser("session", help="Manage a bounded work-session lifecycle")
    session_actions = session.add_subparsers(dest="session_action", required=True)
    start = session_actions.add_parser("start", help="Preview or apply an isolated Git start")
    start.add_argument("project")
    start.add_argument("--project-id", help="Explicit internal project identity")
    start.add_argument("--work", required=True)
    start.add_argument("--apply", action="store_true")
    start.add_argument("--expected-digest")
    start.add_argument("--retry-key")
    start.add_argument("--integration-ref")
    start.add_argument("--publication", choices=("local-only", "remote-required"))
    start.add_argument("--remote")
    start.add_argument("--json", action="store_true")
    finish = session_actions.add_parser(
        "finish", help="Check an integration candidate or publish exact finished proof"
    )
    finish.add_argument("work_session_id")
    finish.add_argument("--project", default=".")
    finish.add_argument("--project-id")
    finish.add_argument("--apply", action="store_true")
    finish.add_argument("--expected-digest")
    finish.add_argument("--expected-revision", type=int)
    finish.add_argument("--retry-key")
    finish.add_argument("--json", action="store_true")
    managed = session_actions.add_parser(
        "launch", help="Preview or apply one loadout-bound managed provider launch"
    )
    managed.add_argument("project")
    managed.add_argument("--project-id")
    managed.add_argument("--work", required=True)
    managed.add_argument("--provider", required=True)
    managed.add_argument("--loadout")
    managed.add_argument("--package", action="append", default=[])
    managed.add_argument("--skill", action="append", default=[])
    managed.add_argument("--context-byte-limit", type=int, default=256_000)
    managed.add_argument("--apply", action="store_true")
    managed.add_argument("--expected-digest")
    managed.add_argument("--retry-key")
    managed.add_argument("--json", action="store_true")
    recover = session_actions.add_parser(
        "recover", help="Inspect or resume one exact managed launch intent"
    )
    recover.add_argument("work_session_id")
    recover.add_argument(
        "--finish", action="store_true", help="Recover an interrupted finish intent"
    )
    recover.add_argument("--project", default=".")
    recover.add_argument("--project-id")
    recover.add_argument("--apply", action="store_true")
    recover.add_argument("--expected-digest")
    recover.add_argument("--expected-revision", type=int)
    recover.add_argument("--retry-key")
    recover.add_argument("--json", action="store_true")
    cleanup = session_actions.add_parser(
        "cleanup", help="Preview or remove only checked temporary candidate worktrees"
    )
    cleanup.add_argument("work_session_id")
    cleanup.add_argument("--project", default=".")
    cleanup.add_argument("--project-id")
    cleanup.add_argument("--apply", action="store_true")
    cleanup.add_argument("--expected-digest")
    cleanup.add_argument("--expected-revision", type=int)
    cleanup.add_argument("--retry-key")
    cleanup.add_argument("--json", action="store_true")
    quiesce = session_actions.add_parser(
        "quiesce", help="Acknowledge one external worker's observed quiescence"
    )
    quiesce.add_argument("--session", required=True)
    quiesce.add_argument("--launch", required=True)
    quiesce.add_argument(
        "--observed-state", choices=("running", "unknown", "not-running"), required=True
    )
    quiesce.add_argument("--expected-revision", type=int, required=True)
    quiesce.add_argument("--retry-key", required=True)
    quiesce.add_argument("--json", action="store_true")
    from .workspace_cli import configure_session_actions

    configure_session_actions(session_actions)
    bootstrap = commands.add_parser(
        "bootstrap", help="Create and adopt a new project directory"
    )
    bootstrap.add_argument("name")
    bootstrap.add_argument("--parent", type=Path)
    context = commands.add_parser("context", help="Show current project context")
    context.add_argument("project", nargs="?")
    context.add_argument(
        "--json", action="store_true", help="Show the exact read-only source inventory"
    )
    context.add_argument(
        "--budget", action="store_true", help="Measure the exact Astra launch prompt"
    )
    context.add_argument("--session", help="Exact saved session to measure")
    context.add_argument("--input-budget-tokens", type=int, help="Operator input allocation")
    runtime_cli.configure_context(context)
    commands.add_parser("graph", help="Inspect this project graph or its existing owner")
    records = commands.add_parser("records", help=runtime_cli.LEGACY_RECORDS_NOTICE)
    runtime_cli.mark_legacy_records(records)
    actions = records.add_subparsers(dest="record_action", required=True)
    actions.add_parser("schema")
    listing = actions.add_parser("list")
    listing.add_argument("--kind")
    put = actions.add_parser("put")
    put.add_argument("--file", required=True)
    method = commands.add_parser(
        "method", help="Inspect or explicitly revise project-owned methodology"
    )
    methods = method.add_subparsers(dest="method_action", required=True)
    methods.add_parser("show")
    upgrade = methods.add_parser(
        "upgrade", help="Preview or explicitly apply default rules, preserving custom clauses"
    )
    upgrade.add_argument("--apply", action="store_true")
    upgrade.add_argument("--expected-revision", type=int)
    upgrade.add_argument("--expected-digest")
    upgrade.add_argument("--json", action="store_true")
    apply = methods.add_parser("apply")
    apply.add_argument("--session")
    apply.add_argument("--file")
    apply.add_argument("--expected-revision", type=int, required=True)
    apply.add_argument("--reason")
    discard = methods.add_parser("discard")
    discard.add_argument("--session", required=True)
    setup = commands.add_parser(
        "setup", help="Propose, preview, or explicitly apply local setup"
    )
    setups = setup.add_subparsers(dest="setup_action", required=True)
    propose = setups.add_parser("propose")
    propose.add_argument("project")
    propose.add_argument("--provider", choices=("claude", "codex", "off"), required=True)
    propose.add_argument("--session")
    propose.add_argument("--json", action="store_true")
    preview = setups.add_parser("preview")
    preview.add_argument("project")
    preview.add_argument("--proposal", type=Path, required=True)
    preview.add_argument("--json", action="store_true")
    setup_apply = setups.add_parser("apply")
    setup_apply.add_argument("project")
    setup_apply.add_argument("--plan", type=Path, required=True)
    setup_apply.add_argument("--expected-plan-digest", required=True)
    runtime = commands.add_parser(
        "runtime", help="Inspect or explicitly migrate the project runtime contract"
    )
    runtimes = runtime.add_subparsers(dest="runtime_action", required=True)
    migrate = runtimes.add_parser(
        "migrate", help="Preview by default; apply only with the exact preview digest"
    )
    migrate.add_argument("--apply", action="store_true")
    migrate.add_argument("--expected-digest")
    runtime_cli.configure_runtime_actions(runtimes)
    runtime_cli.configure_commands(commands)


COMMANDS = {
    "init",
    "claude",
    "codex",
    "gemini",
    "run",
    "new",
    "session",
    "bootstrap",
    "context",
    "graph",
    "records",
    "method",
    "setup",
    "runtime",
    "entity",
    "message",
    "projection",
    "invocation",
    "terminal",
}


def dispatch(args: argparse.Namespace, store: Store, *, project: Path | None = None) -> int:
    from .primitives import FIELDS, validate_record

    finish_recovery = False
    if args.command == "session" and args.session_action == "recover":
        finish_recovery = args.finish
        if not finish_recovery:
            from .work_session_store import WorkSessionStore

            try:
                lifecycle = WorkSessionStore(store.root).read(args.work_session_id)
            except FileNotFoundError:
                pass  # Existing launch recovery remains the fallback.
            else:
                finish_recovery = any(row.kind == "finish-intent" for row in lifecycle.events)
    if args.command == "session" and (
        args.session_action in {"finish", "cleanup"} or finish_recovery
    ):
        from .project_scope import main_project_ref, resolve_project
        from .work_session_finish import (
            apply_work_session_finish,
            cleanup_work_session,
            preview_work_session_cleanup,
            preview_work_session_finish,
            recover_work_session,
        )

        source = Path(args.project).expanduser().absolute()
        selected = (
            resolve_project(source, args.project_id)
            if args.project_id is not None
            else main_project_ref(source)
        )
        if args.apply and (
            args.expected_digest is None
            or args.expected_revision is None
            or args.retry_key is None
        ):
            raise ValueError("--apply requires exact digest, revision, and retry key")
        if not args.apply and any(
            value is not None
            for value in (args.expected_digest, args.expected_revision, args.retry_key)
        ):
            raise ValueError("Expected digest, revision, and retry key require --apply")
        if args.session_action == "finish":
            result = (
                apply_work_session_finish(
                    selected,
                    args.work_session_id,
                    state_root=store.root,
                    expected_digest=args.expected_digest,
                    expected_revision=args.expected_revision,
                    retry_key=args.retry_key,
                )
                if args.apply
                else preview_work_session_finish(
                    selected, args.work_session_id, state_root=store.root
                )
            )
            payload = result.as_dict()
        elif args.session_action == "cleanup":
            payload = (
                cleanup_work_session(
                    selected,
                    args.work_session_id,
                    state_root=store.root,
                    expected_digest=args.expected_digest,
                    expected_revision=args.expected_revision,
                    retry_key=args.retry_key,
                )
                if args.apply
                else preview_work_session_cleanup(
                    selected, args.work_session_id, state_root=store.root
                )
            )
        else:
            result = recover_work_session(
                selected,
                args.work_session_id,
                state_root=store.root,
                apply=args.apply,
                expected_digest=args.expected_digest,
                expected_revision=args.expected_revision,
                retry_key=args.retry_key,
            )
            payload = result.as_dict() if hasattr(result, "as_dict") else result
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("ready", True) else 1

    if args.command == "session" and args.session_action == "launch":
        from .session_orchestration import apply_managed_session, preview_managed_session

        if args.loadout is not None and (args.package or args.skill):
            raise ValueError("Choose a saved loadout or one ad hoc package/skill selection")
        selection = (
            {"package_ids": args.package, "requested_skill_ids": args.skill}
            if args.package or args.skill
            else args.loadout
        )
        if args.apply and (args.expected_digest is None or args.retry_key is None):
            raise ValueError("--apply requires the displayed digest and retry key")
        if not args.apply and args.expected_digest is not None:
            raise ValueError("--expected-digest is only valid with --apply")
        plan = preview_managed_session(
            Path(args.project).expanduser().absolute(),
            args.work,
            state_root=store.root,
            project_id=args.project_id,
            provider=args.provider,
            selection=selection,
            retry_key=args.retry_key,
            context_byte_limit=args.context_byte_limit,
        )
        if args.apply:
            result = apply_managed_session(
                plan, expected_digest=args.expected_digest, retry_key=args.retry_key
            )
            print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
            return 0
        summary = plan.as_dict()
        for source in summary["resolution"]["sources"]:
            source.pop("supplied_text", None)
        summary["ready"] = plan.ready
        summary["retry_key"] = plan.retry_key
        summary["work_session_id"] = plan.work_session_id
        summary["project_id"] = plan.start.project_id
        summary["work_ref"] = plan.start.work_ref
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if plan.ready else 1

    if args.command == "session" and args.session_action == "recover":
        from .session_orchestration import recover_managed_session

        receipt = recover_managed_session(args.work_session_id, state_root=store.root)
        print(json.dumps(receipt.as_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "session" and args.session_action == "quiesce":
        from .session_orchestration import acknowledge_external_worker_quiescence

        receipt = acknowledge_external_worker_quiescence(
            store,
            args.session,
            args.launch,
            observed_state=args.observed_state,
            expected_revision=args.expected_revision,
            retry_key=args.retry_key,
        )
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0

    if args.command == "session" and args.session_action == "start":
        from .lifecycle import apply_work_session_start, preview_work_session_start

        selected = Path(args.project).expanduser().absolute()
        if args.apply:
            if args.expected_digest is None or args.retry_key is None:
                raise ValueError("--apply requires --expected-digest and displayed --retry-key")
            result = apply_work_session_start(
                selected,
                args.work,
                state_root=store.root,
                project_id=args.project_id,
                expected_digest=args.expected_digest,
                retry_key=args.retry_key,
                integration_ref=args.integration_ref,
                publication=args.publication,
                remote=args.remote,
            )
        else:
            if args.expected_digest is not None:
                raise ValueError("--expected-digest is only valid with --apply")
            result = preview_work_session_start(
                selected,
                args.work,
                state_root=store.root,
                project_id=args.project_id,
                retry_key=args.retry_key,
                integration_ref=args.integration_ref,
                publication=args.publication,
                remote=args.remote,
            )
        print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
        return 0 if args.apply or result.ready else 1

    if args.command == "runtime" and args.runtime_action == "migrate":
        from .runtime_migration import (
            apply_runtime_migration,
            preview_runtime_migration,
        )

        selected = project or current_project()
        if args.apply:
            if args.expected_digest is None:
                raise ValueError("--apply requires the preview's exact --expected-digest")
            result = apply_runtime_migration(
                selected, args.expected_digest, session_root=store.root
            )
        else:
            if args.expected_digest is not None:
                raise ValueError("Use --expected-digest only with --apply")
            result = preview_runtime_migration(selected, session_root=store.root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("ready") is False else 0

    runtime_commands = {
        "entity",
        "message",
        "projection",
        "invocation",
        "terminal",
    }
    if args.command == "runtime" or args.command in runtime_commands:
        from .runtime_cli import dispatch as dispatch_runtime
        from .runtime_facade import open_project_runtime_facade

        selected_argument = getattr(args, "project", None)
        selected = (
            Path(selected_argument).expanduser()
            if selected_argument is not None
            else project or current_project()
        )
        mutation = (
            (
                args.command == "runtime"
                and args.runtime_action in {"activate", "release", "drain"}
            )
            or (
                args.command == "entity"
                and args.entity_action in {"reparent", "tombstone", "restore"}
            )
            or (args.command == "entity" and args.entity_action == "register" and args.apply)
            or (
                args.command == "message"
                and args.message_action in {"enqueue", "edit-request", "import"}
            )
            or (args.command == "projection" and args.projection_action == "build")
            or (args.command == "invocation" and args.invocation_action in {"prepare", "focus"})
            or (args.command == "terminal" and args.terminal_action in {"prepare", "open"})
        )
        facade = open_project_runtime_facade(
            selected,
            mutation=mutation,
            session_id="cli",
            session_root=getattr(store, "root", None),
        )
        return dispatch_runtime(args, facade)

    if args.command == "setup":
        from .setup import (
            MAX_PLAN_BYTES,
            apply_setup,
            preview_setup,
            propose_setup,
            strict_setup_json,
        )

        selected = Path(args.project).expanduser().resolve(strict=True)
        if args.setup_action == "propose":
            result = propose_setup(
                store, selected, args.provider, args.session, environment=os.environ
            )
        else:
            file = args.proposal if args.setup_action == "preview" else args.plan
            if file.stat().st_size > MAX_PLAN_BYTES:
                raise ValueError("Setup input exceeds byte bound")
            value = strict_setup_json(file.read_bytes(), MAX_PLAN_BYTES)
            result = (
                preview_setup(selected, value)
                if args.setup_action == "preview"
                else apply_setup(selected, value, args.expected_plan_digest)
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("ready") is False else 0

    if args.command == "init":
        project = Path(args.project).expanduser().resolve(strict=True)
        print(json.dumps(initialize(project, owners=args.owners), indent=2))
        return 0
    if args.command == "bootstrap":
        from .lifecycle import bootstrap_project

        print(json.dumps(bootstrap_project(args.name, args.parent), indent=2))
        return 0
    if args.command == "new":
        from .lifecycle import new_project_session

        selected = Path(args.project).expanduser().resolve(strict=True)
        print(json.dumps(new_project_session(store, selected, args.purpose), indent=2))
        return 0
    if args.command in {"claude", "codex", "gemini", "run"}:
        provider = args.provider if args.command == "run" else args.command
        return enter(
            store, current_project(), provider, args.provider_args, environment=os.environ
        )
    if args.command == "records" and args.record_action == "schema":
        print(
            json.dumps(
                {
                    "envelope": {
                        "id": "stable-id",
                        "kind": "work",
                        "expected_revision": 0,
                        "write_key": "unique-retry-key",
                        "body": {},
                        "links": [{"relation": "supports", "target": "existing-record-id"}],
                    },
                    "body_fields": {
                        kind: {field: typ.__name__ for field, typ in fields.items()}
                        for kind, fields in FIELDS.items()
                    },
                    "classifications": {
                        "claim": ["observed", "reported", "computed", "inferred", "hypothesis"],
                        "change": [
                            "world",
                            "visibility",
                            "measurement",
                            "interpretation",
                            "unknown",
                        ],
                    },
                    "learning_status": ["candidate", "promoted", "retired"],
                    "review_verdict": [
                        "accepted",
                        "accepted-with-gaps",
                        "returned",
                        "rejected",
                    ],
                    "limits": "256000 bytes per record; 100 links/list items. "
                    "New records use revision 0. Promoted learning requires review_ref. "
                    "Structural validation is not semantic acceptance.",
                },
                indent=2,
            )
        )
        return 0
    if args.command == "context" and args.project is not None:
        project = Path(args.project).expanduser().resolve(strict=True)
    project = project or current_project()
    if args.command == "method" and args.method_action == "upgrade":
        from .method_upgrade import apply_upgrade, preview_upgrade

        if args.apply:
            result = apply_upgrade(project, args.expected_revision, args.expected_digest)
        else:
            if args.expected_revision is not None or args.expected_digest is not None:
                raise ValueError("Use expected revision/digest only with --apply")
            result = preview_upgrade(project)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("ready") is False else 0
    manifest = load_project(project)
    if args.command == "context":
        if args.projection is not None or args.expected_digest is not None or args.why:
            from .runtime_facade import (
                OpaqueCursor,
                ProjectionLookupRequest,
                open_project_runtime_facade,
            )

            if (
                args.projection is None
                or args.expected_digest is None
                or args.invocation is None
                or args.budget
            ):
                raise ValueError(
                    "Projection inspection requires --invocation, --projection, and "
                    "--expected-digest and cannot be combined with --budget"
                )
            facade = open_project_runtime_facade(
                project,
                mutation=False,
                session_id=args.session or "cli",
                session_root=getattr(store, "root", None),
            )
            request = ProjectionLookupRequest(
                args.invocation,
                args.projection,
                args.expected_digest,
                None if args.cursor is None else OpaqueCursor(args.cursor),
                args.limit,
            )
            response = (
                facade.projection_why(request)
                if args.why
                else facade.projection_retrieve(request)
            )
            print(json.dumps(response.as_dict(), ensure_ascii=False, indent=2))
        elif args.budget:
            from .context_budget import PREFLIGHT_ATTACHMENT_ID, measure_launch_context
            from .launch import prompt_for
            from .lifecycle import context_inventory
            from .session_binding import BindingRequest, Bound, Intent, bind_session

            bound = bind_session(
                BindingRequest(
                    store,
                    Intent.REQUIRE_EXPLICIT,
                    os.environ,
                    project=project,
                    explicit=args.session,
                )
            )
            assert isinstance(bound, Bound)  # require-explicit never answers unbound
            # The budget measures the launch-resolved record, which binding does not return.
            session = store.for_launch(bound.session_id)
            report = measure_launch_context(
                session,
                prompt_for(session, PREFLIGHT_ATTACHMENT_ID),
                context_inventory(project),
                allocated_input_tokens=args.input_budget_tokens,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.json:
            from .lifecycle import context_inventory

            print(json.dumps(context_inventory(project), indent=2))
        else:
            print(json.dumps(project_context(project), indent=2))
    elif args.command == "graph":
        owner = manifest["bindings"]["graph"]
        print(
            json.dumps(
                {
                    "project": str(project),
                    "owner": owner,
                    "graph": primitive_store(project).graph(),
                    "scope": "Fallback relationships; existing graph remains authoritative."
                    if owner["kind"] == "files"
                    else "Project-local primitive graph",
                },
                indent=2,
            )
        )
    elif args.command == "records":
        if args.record_action == "put":
            record = read_json(Path(args.file).expanduser(), 256_000)
            validate_record(record)
            owner = manifest["bindings"].get(record.get("kind"))
            if owner and owner["kind"] != "sqlite":
                raise ValueError(
                    f"This primitive is owned by {owner['path']}; "
                    "use its existing workflow, not a second registry"
                )
            result = primitive_store(project).put(record)
        else:
            owner = manifest["bindings"].get(args.kind)
            result = {
                "owners": manifest["bindings"],
                "records": []
                if owner and owner["kind"] == "files"
                else primitive_store(project).list_records(args.kind),
            }
        print(json.dumps(result, indent=2))
    elif args.command == "method":
        if args.method_action == "show":
            print(json.dumps(project_context(project), indent=2))
        elif args.method_action == "discard":
            session = store.read(args.session)
            if (
                session["project"] != str(project)
                or session.get("project_id") != manifest["project_id"]
            ):
                raise ValueError("Draft belongs to a different project")
            store.update(args.session, lambda value: value.pop("method_draft", None))
            print("Saved method draft discarded; project method unchanged.")
        else:
            if bool(args.session) == bool(args.file):
                raise ValueError("Apply either --session DRAFT_SESSION or --file METHOD_JSON")
            if args.session:
                session = store.read(args.session)
                if (
                    session["project"] != str(project)
                    or session.get("project_id") != manifest["project_id"]
                ):
                    raise ValueError("Draft belongs to a different project")
                draft = session.get("method_draft")
                if not draft:
                    raise ValueError("No saved method draft in that session")
                context = project_context(project)
                if (
                    draft["expected_digest"] != context["method_digest"]
                    or draft["expected_revision"] != args.expected_revision
                ):
                    raise RevisionConflict(
                        "Project method or mappings changed since the draft was saved"
                    )
                method, reason = draft["method"], draft["reason"]
            else:
                method = read_json(Path(args.file).expanduser())
                reason = args.reason
            result = revise_method(
                project,
                args.expected_revision,
                method,
                reason,
                expected_digest=draft["expected_digest"] if args.session else None,
            )
            if args.session:
                store.update(args.session, lambda value: value.pop("method_draft", None))
            print(
                json.dumps(
                    {
                        "project": str(project),
                        **result,
                        "applies_to": "Next launch; existing workers keep their snapshot",
                    },
                    indent=2,
                )
            )
    return 0
