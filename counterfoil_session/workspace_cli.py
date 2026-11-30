"""Versioned CLI adapter for workspace and explicit project/session services."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import uuid
from dataclasses import asdict, is_dataclass
from pathlib import Path

from .loadouts import (
    ContextPackage,
    LoadoutDefinition,
    LoadoutResolution,
    LoadoutSavePreview,
    _definitions,
    _loadout_from_dict,
    _package_from_dict,
    apply_save_loadout,
    preview_save_loadout,
    resolve_loadout,
)
from .project import load_project, load_project_ref
from .project_creation import (
    InternalProjectRequest,
    apply_internal_project,
    preview_internal_project,
)
from .project_scope import ProjectRef, list_project_refs, main_project_ref, resolve_project
from .session_orchestration import (
    ManagedSessionPlan,
    apply_managed_session,
    preview_managed_session,
    read_managed_session_plan,
    validate_managed_session_retry_target,
)
from .store import Store
from .workspace_registry import (
    apply_registry_change,
    preview_registry_change,
    registry_retry_receipt,
)
from .workspace_status import workspace_status

_ERROR_SCHEMA = "counterfoil-cli-error-v1"
_SAVE_REQUEST_SCHEMA = "counterfoil-loadout-save-request-v1"
_MAX_REQUEST_BYTES = 256_000
_SLUG_CHARS = re.compile(r"[^a-z0-9]+")
_NEW_COMMANDS = {"workspace", "project", "loadout", "learn"}


class CliFailure(ValueError):
    """An expected, sanitized CLI refusal."""


def _repository(value: str | None) -> Path:
    return Path(value or ".").expanduser().absolute()


def _selected_ref(
    repository: Path, project_id: str | None, replica_id: str | None
) -> ProjectRef:
    main_id = load_project(repository)["project_id"]
    ref = (
        main_project_ref(repository)
        if project_id is None or project_id == main_id
        else resolve_project(repository, project_id)
    )
    if replica_id is not None and ref.replica_id != replica_id:
        raise CliFailure("project-replica-stale")
    return ref


def _jsonable(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _write(schema: str, result: object, *, as_json: bool) -> None:
    body = {"schema": schema, "result": _jsonable(result)}
    if as_json:
        print(json.dumps(body, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"Counterfoil {schema}\n{json.dumps(body['result'], ensure_ascii=False, indent=2)}"
        )


def error_object(code: str) -> str:
    """One-line ``counterfoil-cli-error-v1`` JSON object every JSON entry prints on failure."""
    return json.dumps({"schema": _ERROR_SCHEMA, "error": code}, sort_keys=True)


def _error_code(error: Exception) -> str:
    if isinstance(error, CliFailure):
        return str(error)
    message = str(error)
    for code in (
        "project-not-found",
        "project-not-integrated",
        "runtime-v2-worktree-unsupported",
        "stale-loadout-resolution",
        "stale-loadout-revision",
        "stale-loadout-declaration",
        "private-owner-not-portable",
        "required-context-unavailable",
        "required-context-budget",
        "invalid-loadout-review",
    ):
        if code in message:
            return code
    if "Unknown loadout" in message:
        return "loadout-not-found"
    if "stale" in message.lower() or "digest" in message.lower():
        return "stale-plan"
    if "provider" in message.lower() and (
        "unknown" in message.lower()
        or "not configured" in message.lower()
        or "has no valid command" in message.lower()
    ):
        return "provider-not-found"
    return "invalid-request"


def _confirmation(args: argparse.Namespace, *, retry: bool = True) -> None:
    if args.apply:
        if not args.expected_digest or (retry and not args.retry_key):
            raise CliFailure("confirmation-required")
    elif args.expected_digest is not None:
        raise CliFailure("confirmation-only-on-apply")


def _read_json_file(path: Path, limit: int, error_code: str) -> object:
    if path.is_symlink():
        raise CliFailure(error_code)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise CliFailure(error_code)
        data = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise CliFailure(error_code)

    def unique(pairs: list[tuple[str, object]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            if key in result:
                raise CliFailure(error_code)
            result[key] = value
        return result

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CliFailure(error_code) from exc


def _read_save_request(
    path: Path, ref: ProjectRef
) -> tuple[LoadoutDefinition, tuple[ContextPackage, ...]]:
    value = _read_json_file(path, _MAX_REQUEST_BYTES, "invalid-save-request")
    if (
        type(value) is not dict
        or set(value) != {"schema", "definition", "packages"}
        or value["schema"] != _SAVE_REQUEST_SCHEMA
        or type(value["definition"]) is not dict
        or set(value["definition"])
        != {
            "loadout_id",
            "display_name",
            "purpose",
            "revision",
            "package_ids",
            "requested_skill_ids",
        }
        or type(value["packages"]) is not dict
    ):
        raise CliFailure("invalid-save-request")
    definition_data = value["definition"]
    definition = _loadout_from_dict(
        definition_data["loadout_id"],
        {key: item for key, item in definition_data.items() if key != "loadout_id"},
    )
    packages = tuple(
        _package_from_dict(ref.repository, ref.kind, ref.content_scope, package_id, row)
        for package_id, row in value["packages"].items()
    )
    return definition, packages


def _save_plan_dict(plan: LoadoutSavePreview) -> dict:
    return {
        "project_id": plan.project_id,
        "declaration_path": str(plan.declaration_path),
        "definition": asdict(plan.definition),
        "packages": [asdict(package) for package in plan.packages],
        "expected_revision": plan.expected_revision,
        "make_default": plan.make_default,
        "retry_key": plan.retry_key,
        "expected_declaration_sha256": plan.expected_declaration_sha256,
        "proposed_declaration": plan.proposed_declaration.decode("utf-8"),
        "source_pins": plan.source_pins,
        "digest": plan.digest,
    }


def _read_save_plan(path: Path, ref: ProjectRef) -> LoadoutSavePreview:
    value = _read_json_file(path, 2_000_000, "invalid-plan-file")
    if (
        type(value) is not dict
        or set(value) != {"schema", "result"}
        or value["schema"] != "counterfoil-loadout-save-plan-v1"
        or type(value["result"]) is not dict
        or type(value["result"].get("plan")) is not dict
    ):
        raise CliFailure("invalid-plan-file")
    body = value["result"]["plan"]
    if set(body) != {
        "project_id",
        "declaration_path",
        "definition",
        "packages",
        "expected_revision",
        "make_default",
        "retry_key",
        "expected_declaration_sha256",
        "proposed_declaration",
        "source_pins",
        "digest",
    }:
        raise CliFailure("invalid-plan-file")
    try:
        raw_definition = body["definition"]
        definition = _loadout_from_dict(
            raw_definition["loadout_id"],
            {key: item for key, item in raw_definition.items() if key != "loadout_id"},
        )
        packages = tuple(
            _package_from_dict(
                ref.repository,
                ref.kind,
                ref.content_scope,
                row["package_id"],
                {key: item for key, item in row.items() if key != "package_id"},
            )
            for row in body["packages"]
        )
        source_pins = tuple(tuple(pin) for pin in body["source_pins"])
        if any(len(pin) != 6 for pin in source_pins):
            raise ValueError("Invalid source pins")
        return LoadoutSavePreview(
            body["project_id"],
            Path(body["declaration_path"]),
            definition,
            packages,
            body["expected_revision"],
            body["make_default"],
            body["retry_key"],
            body["expected_declaration_sha256"],
            body["proposed_declaration"].encode("utf-8"),
            source_pins,
            body["digest"],
        )
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise CliFailure("invalid-plan-file") from exc


def configure_session_actions(actions: argparse._SubParsersAction) -> None:
    """Extend the existing session grammar without changing start/launch/resume."""
    for name in ("new", "custom"):
        command = actions.add_parser(name, help=f"Preview or apply a managed {name} session")
        command.add_argument("--repository", default=".")
        command.add_argument("--project-id")
        command.add_argument("--replica-id")
        command.add_argument("--work")
        command.add_argument("--provider")
        if name == "custom":
            command.add_argument("--loadout")
            command.add_argument("--package", action="append", default=[])
            command.add_argument("--skill", action="append", default=[])
        command.add_argument("--context-byte-limit", type=int, default=256_000)
        command.add_argument("--apply", action="store_true")
        command.add_argument("--expected-digest")
        command.add_argument("--retry-key")
        command.add_argument("--work-session-id")
        command.add_argument("--json", action="store_true")


def configure(commands: argparse._SubParsersAction) -> None:
    """Register only the new workspace/project/loadout top-level commands."""
    workspace = commands.add_parser(
        "workspace", help="Inspect the explicit Counterfoil workspace"
    )
    workspace_actions = workspace.add_subparsers(dest="workspace_action", required=True)
    status = workspace_actions.add_parser("status", help="Read repository and project status")
    status.add_argument("--entry")
    status.add_argument("--json", action="store_true")
    repository = workspace_actions.add_parser(
        "repository", help="Register or remove a repository"
    )
    repository_actions = repository.add_subparsers(dest="repository_action", required=True)
    for action in ("register", "remove"):
        command = repository_actions.add_parser(action)
        command.add_argument("repository")
        command.add_argument("--apply", action="store_true")
        command.add_argument("--expected-digest")
        command.add_argument("--retry-key")
        command.add_argument("--json", action="store_true")

    project = commands.add_parser(
        "project", help="List or create selected Counterfoil projects"
    )
    project_actions = project.add_subparsers(dest="project_action", required=True)
    listing = project_actions.add_parser("list")
    listing.add_argument("--repository", default=".")
    listing.add_argument("--json", action="store_true")
    create = project_actions.add_parser("create")
    create.add_argument("--repository", default=".")
    create.add_argument("--name", required=True)
    create.add_argument("--slug")
    create.add_argument("--project-id")
    create.add_argument("--scope", action="append", default=[])
    create.add_argument("--apply", action="store_true")
    create.add_argument("--expected-digest")
    create.add_argument("--retry-key")
    create.add_argument("--json", action="store_true")

    loadout = commands.add_parser("loadout", help="List, resolve, or save project loadouts")
    loadout_actions = loadout.add_subparsers(dest="loadout_action", required=True)
    for action in ("list", "show", "save"):
        command = loadout_actions.add_parser(action)
        if action == "show":
            command.add_argument("loadout_id")
            command.add_argument("--context-byte-limit", type=int, default=256_000)
        if action == "save":
            command.add_argument("--file", type=Path)
            command.add_argument("--plan-file", type=Path)
            command.add_argument("--expected-revision", type=int)
            command.add_argument("--make-default", action="store_true")
            command.add_argument("--retry-key", required=True)
            command.add_argument("--apply", action="store_true")
            command.add_argument("--expected-digest")
        command.add_argument("--repository", default=".")
        command.add_argument("--project-id")
        command.add_argument("--replica-id")
        command.add_argument("--json", action="store_true")


def configure_learn(commands: argparse._SubParsersAction) -> None:
    """Register `counterfoil learn`: drafts that never change a loadout by themselves."""
    learn = commands.add_parser("learn", help="Draft improvements from earlier results")
    learn_actions = learn.add_subparsers(dest="learn_action", required=True)
    review = learn_actions.add_parser("review-loadout", help="Draft a leaner loadout")
    review.add_argument("loadout_id")
    review.add_argument("--provider", choices=("claude", "codex"), required=True)
    review.add_argument("--repository", default=".")
    review.add_argument("--project-id")
    review.add_argument("--replica-id")
    review.add_argument("--json", action="store_true")


def _learn(args: argparse.Namespace) -> tuple[str, object]:
    from .learning import review_loadout

    ref = _selected_ref(_repository(args.repository), args.project_id, args.replica_id)
    return "counterfoil-loadout-review-v1", review_loadout(ref, args.loadout_id, args.provider)


def handles(args: argparse.Namespace) -> bool:
    return args.command in _NEW_COMMANDS or (
        args.command == "session" and args.session_action in {"new", "custom"}
    )


def requested_json(argv: list[str]) -> bool:
    """Identify only new JSON grammar before argparse can exit on malformed input."""
    if "--json" not in argv:
        return False
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--state-dir":
            index += 2
            continue
        if token.startswith("--state-dir="):
            index += 1
            continue
        if token == "--plain":
            index += 1
            continue
        if token in _NEW_COMMANDS:
            return True
        return token == "session" and argv[index + 1 : index + 2] in (["new"], ["custom"])
    return False


def _workspace(args: argparse.Namespace, store: Store) -> tuple[str, object]:
    if args.workspace_action == "status":
        from .project import discover_project

        entry = _repository(args.entry) if args.entry else discover_project(Path.cwd())
        return "counterfoil-workspace-view-v1", workspace_status(store.root, entry)
    _confirmation(args)
    if args.apply:
        prior = registry_retry_receipt(
            store.root,
            args.repository_action,
            _repository(args.repository),
            expected_digest=args.expected_digest,
            retry_key=args.retry_key,
        )
        if prior is not None:
            return "counterfoil-workspace-registry-receipt-v1", prior
    plan = preview_registry_change(
        store.root, args.repository_action, _repository(args.repository)
    )
    if not args.apply:
        return "counterfoil-workspace-registry-plan-v1", plan
    if args.expected_digest != plan.digest:
        raise CliFailure("stale-plan")
    receipt = apply_registry_change(
        plan, expected_digest=args.expected_digest, retry_key=args.retry_key
    )
    return "counterfoil-workspace-registry-receipt-v1", receipt


def _project(args: argparse.Namespace) -> tuple[str, object]:
    repository = _repository(args.repository)
    if args.project_action == "list":
        return "counterfoil-project-list-v1", {"projects": list_project_refs(repository)}
    _confirmation(args)
    if args.apply and args.project_id is None:
        raise CliFailure("confirmation-required")
    slug = args.slug or _SLUG_CHARS.sub("-", args.name.lower()).strip("-")
    request = InternalProjectRequest(
        args.project_id or str(uuid.uuid4()),
        slug,
        args.name,
        tuple(args.scope),
        args.retry_key or uuid.uuid4().hex,
    )
    if args.apply:
        receipt = apply_internal_project(
            repository, request, args.expected_digest, request.retry_key
        )
        return "counterfoil-project-create-receipt-v1", receipt
    plan = preview_internal_project(repository, request)
    return "counterfoil-project-create-plan-v1", {
        "repository": repository,
        "project_id": request.project_id,
        "slug": request.slug,
        "display_name": request.display_name,
        "content_scope": request.content_scope,
        "retry_key": request.retry_key,
        "declaration_path": plan.declaration_path,
        "digest": plan.digest,
        "files_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in plan.files},
        "files": {name: data.decode("utf-8") for name, data in plan.files},
        "entry_cards": {
            name: {"before": before.decode("utf-8"), "after": after.decode("utf-8")}
            for name, before, after in plan.cards
        },
    }


def _redacted_resolution(resolution: LoadoutResolution) -> dict:
    body = asdict(resolution)
    for source in body["sources"]:
        source.pop("supplied_text", None)
    for skill, original in zip(
        body["requested_skills"], resolution.requested_skills, strict=True
    ):
        skill["state"] = original.state
    body["fully_loaded"] = resolution.fully_loaded
    return body


def _loadout(args: argparse.Namespace) -> tuple[str, object]:
    ref = _selected_ref(_repository(args.repository), args.project_id, args.replica_id)
    if args.loadout_action == "show":
        resolution = resolve_loadout(ref, args.loadout_id, byte_limit=args.context_byte_limit)
        return "counterfoil-loadout-resolution-v1", _redacted_resolution(resolution)
    manifest = load_project_ref(ref)
    if args.loadout_action == "list":
        _, loadouts, default = _definitions(
            ref.repository, manifest, kind=ref.kind, content_scope=ref.content_scope
        )
        rows = [asdict(item) for item in loadouts.values()]
        if ref.kind == "main" and not rows:
            rows = [{"loadout_id": "default", "revision": None, "virtual": True}]
            default = "default"
        return "counterfoil-loadout-list-v1", {
            "project_id": ref.project_id,
            "replica_id": ref.replica_id,
            "default_loadout_id": default,
            "loadouts": rows,
        }
    _confirmation(args, retry=False)
    if args.plan_file is not None:
        if (
            not args.apply
            or args.file is not None
            or args.expected_revision is not None
            or args.make_default
        ):
            raise CliFailure("invalid-request")
        plan = _read_save_plan(args.plan_file, ref)
        if args.retry_key != plan.retry_key or args.expected_digest != plan.digest:
            raise CliFailure("stale-plan")
        return "counterfoil-loadout-save-receipt-v1", apply_save_loadout(
            ref, plan, expected_digest=args.expected_digest
        )
    if args.file is None or args.expected_revision is None:
        raise CliFailure("invalid-save-request")
    definition, packages = _read_save_request(args.file, ref)
    plan = preview_save_loadout(
        ref,
        definition,
        packages,
        expected_revision=args.expected_revision,
        make_default=args.make_default,
        retry_key=args.retry_key,
    )
    if args.apply:
        if args.expected_digest != plan.digest:
            raise CliFailure("stale-plan")
        return "counterfoil-loadout-save-receipt-v1", apply_save_loadout(
            ref, plan, expected_digest=args.expected_digest
        )
    return "counterfoil-loadout-save-plan-v1", {
        "project_id": plan.project_id,
        "replica_id": ref.replica_id,
        "loadout_id": plan.definition.loadout_id,
        "revision": plan.definition.revision,
        "expected_revision": plan.expected_revision,
        "retry_key": plan.retry_key,
        "digest": plan.digest,
        "source_pins": plan.source_pins,
        "declaration_sha256": hashlib.sha256(plan.proposed_declaration).hexdigest(),
        "plan": _save_plan_dict(plan),
    }


def _session(args: argparse.Namespace, store: Store) -> tuple[str, object]:
    _confirmation(args)
    if args.work_session_id is not None and not args.apply:
        raise CliFailure("invalid-request")
    repository = _repository(args.repository)
    ref = _selected_ref(repository, args.project_id, args.replica_id)
    if not args.work:
        raise CliFailure("work-required")
    if not args.provider:
        raise CliFailure("provider-required")
    selection = None
    if args.session_action == "custom":
        if args.loadout and (args.package or args.skill):
            raise CliFailure("invalid-request")
        if not (args.loadout or args.package or args.skill):
            raise CliFailure("custom-selection-required")
        selection = (
            args.loadout
            if args.loadout
            else {"package_ids": args.package, "requested_skill_ids": args.skill}
        )
    saved_plan = None
    if args.apply and args.work_session_id is not None:
        saved_plan = read_managed_session_plan(args.work_session_id, state_root=store.root)
        if saved_plan is None:
            raise CliFailure("stale-plan")
    if saved_plan is None:
        plan = preview_managed_session(
            repository,
            args.work,
            state_root=store.root,
            provider=args.provider,
            selection=selection,
            retry_key=args.retry_key,
            project_id=ref.project_id,
            context_byte_limit=args.context_byte_limit,
        )
        if args.apply:
            saved_plan = read_managed_session_plan(plan.work_session_id, state_root=store.root)
    else:
        plan = saved_plan
    if saved_plan is not None:
        _match_saved_session_request(saved_plan, args, repository, ref.project_id, selection)
        if args.work_session_id is not None:
            validate_managed_session_retry_target(saved_plan)
        plan = saved_plan
    if not args.apply:
        body = plan.as_dict()
        body["resolution"] = _redacted_resolution(plan.resolution)
        body["ready"] = plan.ready
        body["retry_key"] = plan.retry_key
        body["work_session_id"] = plan.work_session_id
        return "counterfoil-managed-session-plan-v1", body
    if args.expected_digest != plan.digest:
        raise CliFailure("stale-plan")
    receipt = apply_managed_session(
        plan, expected_digest=args.expected_digest, retry_key=args.retry_key
    )
    return "counterfoil-managed-session-receipt-v1", receipt.as_dict()


def _match_saved_session_request(
    plan: ManagedSessionPlan,
    args: argparse.Namespace,
    repository: Path,
    project_id: str,
    selection: str | dict | None,
) -> None:
    if (
        plan.digest != args.expected_digest
        or plan.retry_key != args.retry_key
        or Path(plan.start.repository.project_path) != repository
        or plan.start.project_id != project_id
        or plan.start.work_ref != args.work
        or plan.provider != args.provider
        or plan.selection != selection
        or plan.context_byte_limit != args.context_byte_limit
    ):
        raise CliFailure("stale-plan")


def dispatch(args: argparse.Namespace, store: Store) -> int:
    """Run one parsed new command; existing services own every mutation."""
    try:
        if args.command == "workspace":
            schema, result = _workspace(args, store)
        elif args.command == "project":
            schema, result = _project(args)
        elif args.command == "loadout":
            schema, result = _loadout(args)
        elif args.command == "learn":
            schema, result = _learn(args)
        else:
            schema, result = _session(args, store)
        _write(schema, result, as_json=args.json)
        if schema == "counterfoil-managed-session-plan-v1" and not result["ready"]:
            return 1
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        code = _error_code(exc)
        if args.json:
            print(error_object(code))
        else:
            print(f"Counterfoil: {code}", file=sys.stderr)
        return 1
