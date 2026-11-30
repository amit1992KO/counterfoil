"""Thin terminal parser for the project/replica-bound runtime facade.

This module parses and formats only.  Domain state, schema installation, owner
selection, provider sessions, and provider execution stay in their owning services.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path

from .runtime_facade import (
    MAX_BODY_BYTES,
    MAX_PAGE_SIZE,
    EntityRegistrationRequest,
    FacadeResponse,
    InvocationFocusRequest,
    InvocationPrepareRequest,
    MessageImportRequest,
    MessageSubmission,
    OpaqueCursor,
    PageRequest,
    ProjectionBuildRequest,
    ProjectionLookupRequest,
    ReparentRequest,
    RuntimeFacade,
    StrictJson,
    StructuralChangeRequest,
    TerminalOpenRequest,
    TerminalPrepareRequest,
    UseGateRequest,
)

LEGACY_RECORDS_NOTICE = "records is the legacy v1 fallback interface"
MANUAL_PROVIDER_NOTICE = (
    "Prepare: manual provider handoff preview; open: explicit terminal request. "
    "Counterfoil never runs a provider."
)


def _limit(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("limit must be a decimal integer") from exc
    if not 1 <= parsed <= MAX_PAGE_SIZE:
        raise argparse.ArgumentTypeError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    return parsed


def _nonnegative(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("revision must be a decimal integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("revision must be nonnegative")
    return parsed


def _common(parser: argparse.ArgumentParser, *, json_output: bool = True) -> None:
    parser.add_argument("--project", help="Explicit project used to compose the bound facade")
    if json_output:
        parser.add_argument("--json", action="store_true", help="Print one JSON object")


def _page(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cursor", help="Opaque cursor returned by the same operation")
    parser.add_argument("--limit", type=_limit, default=MAX_PAGE_SIZE)


def configure_commands(commands: argparse._SubParsersAction) -> None:
    """Add disjoint top-level groups; the existing runtime group is extended separately."""
    entity = commands.add_parser(
        "entity", help="Resolve and explicitly manage Evergreen entity structure"
    )
    entities = entity.add_subparsers(dest="entity_action", required=True)
    resolve = entities.add_parser("resolve", help="Resolve one exact entity or runtime ID")
    selector = resolve.add_mutually_exclusive_group(required=True)
    selector.add_argument("--entity")
    selector.add_argument("--runtime")
    _common(resolve)
    children = entities.add_parser("children", help="Read one bounded structural page")
    children.add_argument("--parent", required=True)
    _page(children)
    _common(children)
    register = entities.add_parser(
        "register", help="Preview by default; apply only with the exact preview digest"
    )
    register.add_argument("--entity", required=True)
    register.add_argument("--parent", required=True)
    register.add_argument("--owner", required=True)
    register.add_argument("--retry-key", required=True)
    register.add_argument("--apply", action="store_true")
    register.add_argument("--expected-digest")
    _common(register)
    reparent = entities.add_parser("reparent", help="Explicit structural CAS mutation")
    reparent.add_argument("runtime")
    reparent.add_argument("--parent", required=True)
    reparent.add_argument("--expected-revision", type=_nonnegative, required=True)
    reparent.add_argument("--retry-key", required=True)
    _common(reparent)
    for name in ("tombstone", "restore"):
        change = entities.add_parser(name, help=f"Explicitly {name} one exact runtime")
        change.add_argument("runtime")
        change.add_argument("--expected-revision", type=_nonnegative, required=True)
        change.add_argument("--retry-key", required=True)
        _common(change)

    message = commands.add_parser(
        "message", help="Inspect or explicitly enqueue durable runtime messages"
    )
    messages = message.add_subparsers(dest="message_action", required=True)
    page = messages.add_parser("page", help="Read current durable mailbox states")
    page.add_argument("--runtime", required=True)
    _page(page)
    _common(page)
    status = messages.add_parser("status", help="Read one exact message receipt")
    status.add_argument("message_id")
    _common(status)
    for name, help_text in (
        ("enqueue", "Enqueue ordinary same-replica traffic without draining"),
        ("edit-request", "Enqueue an edit request; this does not grant edit authority"),
        ("import", "Import only an already-reviewed cross-replica envelope"),
    ):
        submit = messages.add_parser(name, help=help_text)
        submit.add_argument("--file", type=Path, required=True)
        _common(submit)

    projection = commands.add_parser(
        "projection", help="Build explicitly or inspect exact persisted context evidence"
    )
    projections = projection.add_subparsers(dest="projection_action", required=True)
    build = projections.add_parser("build", help="Explicitly persist a bounded projection")
    build.add_argument("--file", type=Path, required=True)
    _common(build)
    for name in ("retrieve", "why"):
        lookup = projections.add_parser(
            name, help=f"Read exact persisted projection {name} evidence"
        )
        lookup.add_argument("--invocation", required=True)
        lookup.add_argument("--projection", required=True)
        lookup.add_argument("--expected-digest", required=True)
        _page(lookup)
        _common(lookup)
    gate = projections.add_parser(
        "use-gate", help="Check one named consequential use without building context"
    )
    gate.add_argument("--invocation", required=True)
    gate.add_argument("--use", required=True)
    gate.add_argument("--projection")
    _common(gate)

    invocation = commands.add_parser(
        "invocation", help="Prepare or inspect Counterfoil attribution; no provider execution"
    )
    invocations = invocation.add_subparsers(dest="invocation_action", required=True)
    prepare = invocations.add_parser("prepare", help="Persist a runtime-bound invocation")
    prepare.add_argument("--file", type=Path, required=True)
    _common(prepare)
    focus = invocations.add_parser(
        "focus",
        help="Prepare a new runtime focus and manual terminal handoff; no provider execution",
    )
    focus.add_argument("--file", type=Path, required=True)
    _common(focus)
    status = invocations.add_parser("status", help="Read one invocation receipt")
    status.add_argument("invocation_id")
    _common(status)

    terminal = commands.add_parser("terminal", help=MANUAL_PROVIDER_NOTICE)
    terminals = terminal.add_subparsers(dest="terminal_action", required=True)
    prepare = terminals.add_parser("prepare", help=MANUAL_PROVIDER_NOTICE)
    prepare.add_argument("--file", type=Path, required=True)
    _common(prepare)
    opening = terminals.add_parser(
        "open", help="Explicitly open a terminal with a selected provider/version capability"
    )
    opening.add_argument("--file", type=Path, required=True)
    _common(opening)
    status = terminals.add_parser(
        "status", help="Inspect terminal handoff evidence; provider state remains native"
    )
    status.add_argument("invocation_id")
    _common(status)


def configure_runtime_actions(
    actions: argparse._SubParsersAction, *, include_migrate: bool = False
) -> None:
    """Extend project_cli's existing runtime action parser without replacing migrate."""
    if include_migrate:
        migrate = actions.add_parser(
            "migrate", help="Preview by default; apply only with the exact preview digest"
        )
        migrate.add_argument("--apply", action="store_true")
        migrate.add_argument("--expected-digest")
        _common(migrate)
    status = actions.add_parser("status", help="Read runtime state without activation")
    status.add_argument("runtime")
    _common(status)
    activate = actions.add_parser("activate", help="Explicitly acquire one runtime")
    activate.add_argument("runtime")
    _common(activate)
    release = actions.add_parser(
        "release", help="Explicitly release and checkpoint one acquired runtime"
    )
    release.add_argument("runtime")
    _common(release)
    drain = actions.add_parser(
        "drain", help="Explicitly drain durable work; never starts a provider"
    )
    drain.add_argument("--limit", type=_limit, default=MAX_PAGE_SIZE)
    _common(drain)


def configure_context(context: argparse.ArgumentParser) -> None:
    """Add exact projection inspection flags to the existing context parser."""
    context.add_argument("--invocation", help="Invocation bound to the persisted projection")
    context.add_argument("--projection", help="Exact persisted projection ID")
    context.add_argument("--expected-digest", help="Exact persisted projection digest")
    context.add_argument("--cursor", help="Opaque projection reason cursor")
    context.add_argument("--limit", type=_limit, default=MAX_PAGE_SIZE)
    context.add_argument(
        "--why", action="store_true", help="Show selected and omitted reason evidence"
    )


def mark_legacy_records(records: argparse.ArgumentParser) -> None:
    """Make the pre-existing records parser's compatibility boundary explicit."""
    records.description = LEGACY_RECORDS_NOTICE


def standalone_parser() -> argparse.ArgumentParser:
    """Parser fixture and integration example; project_cli remains the production root."""
    root = argparse.ArgumentParser(
        prog="counterfoil",
        description="Evergreen runtime diagnostics and explicit local actions",
        epilog=f"{LEGACY_RECORDS_NOTICE}. {MANUAL_PROVIDER_NOTICE}",
    )
    commands = root.add_subparsers(dest="command", required=True)
    configure_commands(commands)
    runtime = commands.add_parser(
        "runtime", help="Inspect or explicitly manage local runtime state"
    )
    actions = runtime.add_subparsers(dest="runtime_action", required=True)
    configure_runtime_actions(actions, include_migrate=True)
    records = commands.add_parser("records", help=LEGACY_RECORDS_NOTICE)
    mark_legacy_records(records)
    return root


def read_request_file(path: Path) -> dict[str, object]:
    """Read one unchanged, regular, non-symlink request file under the wire bound."""
    selected = Path(path).expanduser()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(selected, flags)
    except OSError as exc:
        raise ValueError("Request file must be a readable non-symlink regular file") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BODY_BYTES:
            raise ValueError("Request file must be regular and at most 64000 bytes")
        chunks: list[bytes] = []
        remaining = MAX_BODY_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        pin_before = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        pin_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        if pin_before != pin_after or len(raw) != before.st_size:
            raise ValueError("Request file changed while it was read")
        return StrictJson.object(raw)
    finally:
        os.close(descriptor)


def _cursor(value: str | None) -> OpaqueCursor | None:
    return None if value is None else OpaqueCursor(value)


def _human(response: FacadeResponse) -> str:
    body = response.as_dict()
    status = body.get("status", body.get("state", "ok"))
    lines = [f"{response.operation}: {status}"]
    for key in (
        "schema",
        "project_id",
        "replica_id",
        "runtime_id",
        "entity_id",
        "message_id",
        "invocation_id",
        "projection_id",
        "ready",
        "applied",
        "active",
        "processed",
        "complete",
        "transport",
    ):
        if key in body and type(body[key]) in {str, int, bool}:
            lines.append(f"{key}: {body[key]}")
    items = body.get("items")
    if isinstance(items, list):
        lines.append(f"items: {len(items)}")
    return "\n".join(lines) + "\n"


def _print(response: FacadeResponse, json_output: bool) -> None:
    if json_output:
        print(json.dumps(response.as_dict(), ensure_ascii=False, sort_keys=True))
    else:
        print(_human(response), end="")


def dispatch(args: argparse.Namespace, facade: RuntimeFacade) -> int:
    """Translate syntax to one facade call and format only its returned DTO."""
    response: FacadeResponse
    if args.command == "runtime":
        if args.runtime_action == "migrate":
            if args.apply != (args.expected_digest is not None):
                raise ValueError("--apply and --expected-digest must be supplied together")
            response = (
                facade.migration_apply(args.expected_digest)
                if args.apply
                else facade.migration_preview()
            )
        elif args.runtime_action == "status":
            response = facade.runtime_status(facade.address(args.runtime))
        elif args.runtime_action == "activate":
            response = facade.runtime_activate(facade.address(args.runtime))
        elif args.runtime_action == "release":
            response = facade.runtime_release(facade.address(args.runtime))
        else:
            response = facade.runtime_drain(args.limit)
    elif args.command == "entity":
        if args.entity_action == "resolve":
            response = facade.entity_resolve(entity_id=args.entity, runtime_id=args.runtime)
        elif args.entity_action == "children":
            response = facade.entity_children(
                PageRequest(facade.address(args.parent), _cursor(args.cursor), args.limit)
            )
        elif args.entity_action == "register":
            response = facade.entity_register(
                EntityRegistrationRequest(
                    entity_id=args.entity,
                    parent=facade.address(args.parent),
                    owner_ref=args.owner,
                    retry_key=args.retry_key,
                    apply=args.apply,
                    expected_digest=args.expected_digest,
                )
            )
        elif args.entity_action == "reparent":
            response = facade.entity_reparent(
                ReparentRequest(
                    facade.address(args.runtime),
                    facade.address(args.parent),
                    args.expected_revision,
                    args.retry_key,
                )
            )
        else:
            request = StructuralChangeRequest(
                facade.address(args.runtime), args.expected_revision, args.retry_key
            )
            response = (
                facade.entity_tombstone(request)
                if args.entity_action == "tombstone"
                else facade.entity_restore(request)
            )
    elif args.command == "message":
        if args.message_action == "page":
            response = facade.message_page(
                PageRequest(facade.address(args.runtime), _cursor(args.cursor), args.limit)
            )
        elif args.message_action == "status":
            response = facade.message_status(args.message_id)
        elif args.message_action == "import":
            response = facade.message_import(
                MessageImportRequest.from_dict(facade.auth, read_request_file(args.file))
            )
        else:
            allowed = (
                frozenset({"edit-request"})
                if args.message_action == "edit-request"
                else frozenset({"event", "query", "command", "response"})
            )
            response = facade.message_enqueue(
                MessageSubmission.from_dict(
                    facade.auth, read_request_file(args.file), allowed_kinds=allowed
                )
            )
    elif args.command == "projection":
        if args.projection_action == "build":
            response = facade.projection_build(
                ProjectionBuildRequest.from_dict(facade.auth, read_request_file(args.file))
            )
        elif args.projection_action in {"retrieve", "why"}:
            request = ProjectionLookupRequest(
                args.invocation,
                args.projection,
                args.expected_digest,
                _cursor(args.cursor),
                args.limit,
            )
            response = (
                facade.projection_retrieve(request)
                if args.projection_action == "retrieve"
                else facade.projection_why(request)
            )
        else:
            response = facade.projection_use_gate(
                UseGateRequest(args.invocation, args.use, args.projection)
            )
    elif args.command == "invocation":
        if args.invocation_action == "prepare":
            response = facade.invocation_prepare(
                InvocationPrepareRequest.from_dict(facade.auth, read_request_file(args.file))
            )
        elif args.invocation_action == "focus":
            response = facade.invocation_focus(
                InvocationFocusRequest.from_dict(facade.auth, read_request_file(args.file))
            )
        else:
            response = facade.invocation_status(args.invocation_id)
    elif args.command == "terminal":
        if args.terminal_action == "prepare":
            response = facade.terminal_prepare(
                TerminalPrepareRequest.from_dict(facade.auth, read_request_file(args.file))
            )
        elif args.terminal_action == "open":
            response = facade.terminal_open(
                TerminalOpenRequest.from_dict(facade.auth, read_request_file(args.file))
            )
        else:
            response = facade.terminal_status(args.invocation_id)
    else:
        raise ValueError("Unknown runtime command")
    _print(response, bool(getattr(args, "json", False)))
    body = response.as_dict()
    return 1 if body.get("ready") is False else 0


__all__ = [
    "LEGACY_RECORDS_NOTICE",
    "MANUAL_PROVIDER_NOTICE",
    "configure_commands",
    "configure_context",
    "configure_runtime_actions",
    "dispatch",
    "mark_legacy_records",
    "read_request_file",
    "standalone_parser",
]
