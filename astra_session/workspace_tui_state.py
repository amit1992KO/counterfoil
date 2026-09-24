"""Immutable, identity-bound selection for the Workspace terminal route."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .primitives import IDENTIFIER
from .workspace_status import WorkspaceProjectKey


@dataclass(frozen=True)
class WorkspaceSelection:
    project: WorkspaceProjectKey | None = None
    work_ref: str | None = None
    provider: str | None = None
    custom_loadout_id: str | None = None
    custom_package_ids: tuple[str, ...] = ()
    custom_skill_ids: tuple[str, ...] = ()


def select_project(
    state: WorkspaceSelection,
    key: WorkspaceProjectKey,
    available: tuple[WorkspaceProjectKey, ...],
) -> WorkspaceSelection:
    """Retain no cross-project Work, provider, or custom draft."""
    if type(key) is not WorkspaceProjectKey or key not in available:
        raise ValueError("Workspace project identity is missing or stale")
    return state if state.project == key else WorkspaceSelection(project=key)


def select_work(state: WorkspaceSelection, work_ref: str) -> WorkspaceSelection:
    if state.project is None or type(work_ref) is not str or not 0 < len(work_ref) <= 500:
        raise ValueError("Select bounded Work for an exact project")
    return replace(state, work_ref=work_ref)


def select_provider(state: WorkspaceSelection, provider: str) -> WorkspaceSelection:
    if (
        state.project is None
        or type(provider) is not str
        or IDENTIFIER.fullmatch(provider) is None
    ):
        raise ValueError("Select a configured provider for an exact project")
    return replace(state, provider=provider)


def set_custom(
    state: WorkspaceSelection,
    package_ids: tuple[str, ...],
    skill_ids: tuple[str, ...],
    loadout_id: str | None = None,
) -> WorkspaceSelection:
    if (
        state.project is None
        or type(package_ids) is not tuple
        or type(skill_ids) is not tuple
        or len(package_ids) > 32
        or len(skill_ids) > 32
        or any(
            type(item) is not str or IDENTIFIER.fullmatch(item) is None
            for item in (*package_ids, *skill_ids)
        )
        or (
            loadout_id is not None
            and (type(loadout_id) is not str or IDENTIFIER.fullmatch(loadout_id) is None)
        )
        or (loadout_id is not None and (package_ids or skill_ids))
        or not (loadout_id or package_ids or skill_ids)
        or len(set(package_ids)) != len(package_ids)
        or len(set(skill_ids)) != len(skill_ids)
    ):
        raise ValueError("Invalid custom loadout selection")
    return replace(
        state,
        custom_loadout_id=loadout_id,
        custom_package_ids=package_ids,
        custom_skill_ids=skill_ids,
    )


def clear_custom(state: WorkspaceSelection) -> WorkspaceSelection:
    """Leave exact project, Work, and provider while returning to default entry."""
    return replace(state, custom_loadout_id=None, custom_package_ids=(), custom_skill_ids=())
