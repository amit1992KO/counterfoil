"""Explicit single- and multi-project session choices for the terminal UI.

Coordination records contain identities and child session references only. Project
methods, work, evidence, and reviews continue to live with their project owners.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .lifecycle import new_project_session
from .project import load_project
from .runtime_contracts import RuntimeAddress
from .session_binding import (
    BindingRequest,
    Bound,
    Intent,
    bind_session,
    environment_session_id,
    require_bound,
)
from .store import Store, atomic_json, now

MAX_PROJECTS = 12
MAX_PURPOSE = 4000


@dataclass(frozen=True)
class SessionChoice:
    id: str
    kind: str
    purpose: str
    project: str
    created_at: str
    member_count: int = 1


@dataclass(frozen=True)
class RuntimeSessionPointer:
    address: RuntimeAddress
    invocation_id: str


def runtime_session_pointer(session: dict) -> RuntimeSessionPointer | None:
    """Return an explicit v2 pointer; legacy sessions remain on their current path."""
    if not isinstance(session, dict):
        raise ValueError("Session must be an object")
    contract = session.get("runtime_contract")
    if contract is None:
        return None
    invocation = session.get("runtime_invocation")
    if (
        not isinstance(contract, dict)
        or contract.get("schema") != "counterfoil-runtime-v2"
        or not isinstance(invocation, dict)
    ):
        raise ValueError("Runtime session reference is incomplete")
    for field in ("project_id",):
        if not isinstance(session.get(field), str):
            raise ValueError("Runtime session identity is incomplete")
    for field in ("replica_id", "runtime_id"):
        if not isinstance(contract.get(field), str):
            raise ValueError("Runtime contract identity is incomplete")
    invocation_id = invocation.get("invocation_id")
    if not isinstance(invocation_id, str):
        raise ValueError("Runtime invocation identity is incomplete")
    return RuntimeSessionPointer(
        RuntimeAddress(
            session["project_id"],
            contract["replica_id"],
            contract["runtime_id"],
        ),
        invocation_id,
    )


def startup_binding(
    store: Store, project: Path | None, environment: Mapping[str, str] | None
) -> Bound | None:
    """The Saved session the launch environment names, or None to show the launcher.

    Only a present COUNTERFOIL_SESSION_ID binds at startup (existing only, against the entry
    Project, or against none). Without it the launcher stays the entry, so no sole-session
    fallback ever picks for the operator. A refusal propagates: the caller refuses to
    start rather than fall back to the launcher. ``environment`` is the mapping the CLI edge
    passes; ``None`` is an empty mapping (nothing is named), so positional callers pass none.
    """
    launch_environment = {} if environment is None else environment
    if environment_session_id(launch_environment) is None:
        return None
    request = BindingRequest(store, Intent.EXISTING_ONLY, launch_environment, project=project)
    result = bind_session(request)  # A named session binds or refuses; never Unbound.
    return result if isinstance(result, Bound) else None


def bind_chosen_session(store: Store, session_id: str) -> Bound:
    """Bind a launcher pick by its exact ID; the launch environment never overrides it."""
    return require_bound(BindingRequest(store, Intent.EXISTING_ONLY, {}, explicit=session_id))


def new_single_session(store: Store, project: Path, purpose: str = "") -> dict:
    """Create a fresh ID; never take the purpose-matched reuse path."""
    return new_project_session(store, project, purpose)


def _coordination_path(store: Store, coordination_id: str) -> Path:
    if not re.fullmatch(r"multi-[a-f0-9]{12}", coordination_id):
        raise ValueError("Invalid coordination session ID")
    return store.root / "coordination" / coordination_id / "session.json"


def create_multi_session(store: Store, projects: list[Path], purpose: str = "") -> dict:
    """Create one coordinator and fresh, separately project-bound child sessions."""
    if not 2 <= len(projects) <= MAX_PROJECTS:
        raise ValueError(f"Select between 2 and {MAX_PROJECTS} projects")
    if len(purpose) > MAX_PURPOSE:
        raise ValueError("Session purpose is too long")
    resolved = [project.expanduser().resolve(strict=True) for project in projects]
    if len(set(resolved)) != len(resolved):
        raise ValueError("Select each project only once")
    # Validate every project before the first child is written.
    identities = [load_project(project)["project_id"] for project in resolved]
    if len(set(identities)) != len(identities):
        raise ValueError("Selected checkouts must have distinct Counterfoil project identities")
    children = [new_single_session(store, project, purpose) for project in resolved]
    coordination_id = f"multi-{uuid.uuid4().hex[:12]}"
    value = {
        "id": coordination_id,
        "kind": "multi-project",
        "purpose": purpose,
        "created_at": now(),
        "active_session_id": children[0]["id"],
        "members": [
            {
                "project": str(project),
                "project_id": project_id,
                "session_id": child["id"],
            }
            for project, project_id, child in zip(resolved, identities, children, strict=True)
        ],
    }
    atomic_json(_coordination_path(store, coordination_id), value)
    return value


def read_multi_session(store: Store, coordination_id: str) -> dict:
    """Recheck each member's checkout and identity before using it."""
    value = json.loads(_coordination_path(store, coordination_id).read_text())
    members = value.get("members")
    if (
        value.get("id") != coordination_id
        or value.get("kind") != "multi-project"
        or not isinstance(members, list)
        or not 2 <= len(members) <= MAX_PROJECTS
    ):
        raise ValueError("Invalid coordination session")
    ids = set()
    for member in members:
        if not isinstance(member, dict):
            raise ValueError("Invalid coordination member")
        session_id = member.get("session_id")
        if not isinstance(session_id, str) or session_id in ids:
            raise ValueError("Invalid or duplicate child session")
        ids.add(session_id)
        child = store.for_launch(session_id)
        if (
            child.get("project") != member.get("project")
            or child.get("project_id") != member.get("project_id")
            or child.get("method_source") != "project"
        ):
            raise ValueError("Coordination member's project identity changed")
    if value.get("active_session_id") not in ids:
        raise ValueError("Active project is not a coordination member")
    return value


def switch_multi_project(store: Store, coordination_id: str, session_id: str) -> dict:
    """Switch the active child by exact saved ID, without moving its records."""
    path = _coordination_path(store, coordination_id)
    lock_path = path.parent / ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        value = read_multi_session(store, coordination_id)
        if session_id not in {member["session_id"] for member in value["members"]}:
            raise ValueError("Select a child session in this coordination session")
        value["active_session_id"] = session_id
        atomic_json(path, value)
    return value


def session_choices(store: Store, project: Path | None = None) -> list[SessionChoice]:
    """List exact saved sessions; project filters never infer cross-project scope."""
    selected = project.expanduser().resolve() if project is not None else None
    choices = [
        SessionChoice(
            id=entry["id"],
            kind="single-project",
            purpose=entry["purpose"],
            project=entry["project"],
            created_at=entry["created_at"],
        )
        for entry in store.sessions()
        if selected is None or Path(entry["project"]) == selected
    ]
    for path in (store.root / "coordination").glob("multi-*/session.json"):
        try:
            value = read_multi_session(store, path.parent.name)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        if selected is None or any(
            Path(member["project"]) == selected for member in value["members"]
        ):
            choices.append(
                SessionChoice(
                    id=value["id"],
                    kind="multi-project",
                    purpose=value["purpose"],
                    project=value["members"][0]["project"],
                    created_at=value["created_at"],
                    member_count=len(value["members"]),
                )
            )
    return sorted(choices, key=lambda item: item.created_at, reverse=True)
