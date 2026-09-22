"""Project-aware entry and local record operations; no business connector calls."""

from __future__ import annotations

import argparse
import json
import os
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
from .store import RevisionConflict, Store


def current_project() -> Path:
    project = discover_project(Path.cwd())
    if project is None:
        raise ValueError("Enter a project directory or use astra init /path/to/project")
    return project


def enter(
    store: Store, project: Path, provider: str | None = None, extra: list[str] | None = None
) -> int:
    from .cli import shell
    from .launch import launch

    manifest = initialize(project)
    session = store.project_session(project)
    print(
        f"Astra project: {project}\nMethod: {manifest['method_version']} / "
        f"revision {session['method_revision']}\n"
        f"Project ID: {manifest['project_id']}\nOwners: {project / '.astra/project.json'}"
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
            or (args.command == "terminal" and args.terminal_action == "prepare")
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
            result = propose_setup(store, selected, args.provider, args.session)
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
        return enter(store, current_project(), provider, args.provider_args)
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

            session_id = args.session or os.environ.get("ASTRA_SESSION_ID")
            if not session_id:
                raise ValueError(
                    "Context budget requires an explicit --session or ASTRA_SESSION_ID"
                )
            session = store.for_launch(session_id)
            if (
                Path(session["project"]).expanduser().resolve(strict=True) != project
                or session.get("project_id") != manifest["project_id"]
            ):
                raise ValueError("Session belongs to a different project")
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
