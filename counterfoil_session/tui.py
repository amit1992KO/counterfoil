"""A small, keyboard-first terminal front door for exact Counterfoil sessions.

The interface reads existing project state. Its explicit actions reuse the same
store, assessment, review, handoff, and native launch functions as the CLI.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import shlex
import sqlite3
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from textwrap import shorten

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Key
from textual.widgets import Input, OptionList, Select
from textual.widgets import Static as TextualStatic
from textual.widgets.option_list import Option

from . import assessment
from .context_budget import PREFLIGHT_ATTACHMENT_ID, measure_launch_context
from .guide import GuideAnswer, ask_guide
from .handoff import preview_handoff
from .launch import launch, prompt_for
from .lifecycle import (
    bootstrap_destination,
    bootstrap_project,
    context_inventory,
    new_project_session,
)
from .method_upgrade import _sync_directory
from .project import load_project
from .project_creation import (
    InternalProjectRequest,
    ProjectCreatePlan,
    apply_internal_project,
    preview_internal_project,
)
from .project_scope import ProjectRef, resolve_project
from .review_cli import selected_sources
from .runtime_facade import (
    InvocationFocusRequest,
    MigrationApplyRequest,
    OpaqueCursor,
    PageRequest,
    ProjectionLookupRequest,
)
from .session_binding import Bound
from .session_orchestration import (
    ManagedSessionPlan,
    apply_managed_session,
    preview_managed_session,
)
from .setup import _target_bytes, apply_setup, propose_setup
from .store import Store, atomic_json
from .tui_runtime import (
    ConfirmationState,
    RuntimeMigrationPreview,
    RuntimeTuiPort,
    RuntimeViewState,
    begin_confirmation,
    change_visible_focus,
    confirm_exact,
    page_failed,
    page_reset,
    page_started,
    page_succeeded,
    render_conversation,
    render_entities,
    render_messages,
    render_runtime,
    render_staged_use,
    render_status_line,
    render_why,
)
from .tui_state import (
    SessionChoice,
    bind_chosen_session,
    create_multi_session,
    read_multi_session,
    session_choices,
    startup_binding,
    switch_multi_project,
)
from .workspace_status import (
    WorkspaceProjectStatus,
    WorkspaceView,
    selected_workspace_status,
    workspace_status,
)
from .workspace_tui_state import (
    WorkspaceSelection,
    clear_custom,
    select_project,
    select_provider,
    select_work,
    set_custom,
)


class Static(TextualStatic):
    """Render project and model text literally, without Rich markup parsing."""

    def __init__(self, content: str = "", **kwargs: object) -> None:
        super().__init__(content, markup=False, **kwargs)


COMMANDS = (
    ("new", "New session", "Prepare a fresh session for this project; no provider starts"),
    ("context", "Project context", "Inspect prepared source paths, availability and versions"),
    ("setup", "Project setup", "Preview local managed blocks; apply confirms an exact digest"),
    ("runtime", "Runtime status", "Inspect exact runtime identity without activation"),
    ("entity", "Entities", "Inspect or explicitly focus an Evergreen entity"),
    ("messages", "Messages", "Inspect bounded runtime mail without draining it"),
    ("why", "Why this context", "Inspect projection evidence without changing focus"),
    ("work", "Choose work", "Inspect work; Enter explicitly selects it for the next launch"),
    ("check", "Check selected work", "Save a structural assessment of admitted sources"),
    ("review", "Review assessment", "Record a verdict against the current exact digest"),
    ("handoff", "Preview handoff", "Check readiness without writing a handoff"),
    ("evidence", "Evidence", "Inspect the latest saved assessment and its limits"),
    ("answer", "Full AI answer", "Read citations, unknowns, and the suggested action"),
    ("project", "Switch project", "Choose another exact child in this coordination session"),
    ("claude", "Open Claude", "Suspend Counterfoil and open the native Claude terminal"),
    ("codex", "Open Codex", "Suspend Counterfoil and open the native Codex terminal"),
    ("sessions", "Sessions", "Return to the exact session picker"),
    ("refresh", "Refresh", "Read current project state again"),
)


class CounterfoilTui(App[None]):
    """One visible decision at a time, with a project-bound active session."""

    TITLE = "Counterfoil"

    CSS = """
    Screen { background: #0b1419; color: #b8c5cc; }
    .hidden { display: none; }
    #workspace, #workspace-picker, #workspace-custom, #workspace-project-create,
    #launcher, #create, #home, #focus-view, #review-view, #bootstrap, #context,
    #setup, #runtime-workbench {
        height: 1fr; padding: 1 2;
    }
    .title { height: auto; text-style: bold; color: #e6edf2; }
    .scope { height: auto; color: #9daebb; }
    .line { height: 1; color: #344a57; }
    .hint { height: auto; color: #9daebb; }
    .detail { height: auto; color: #9daebb; }
    .notice { height: auto; color: #d6ad64; }
    OptionList { height: 1fr; background: #0b1419; border: none; }
    OptionList:focus { border: none; }
    OptionList > .option-list--option-highlighted {
        background: #172630; color: #79c0d8;
    }
    Input { height: 1; padding: 0 1; background: #172630; border: none; color: #e6edf2; }
    Input:focus { border: none; background: #1d3440; }
    Select { width: 100%; background: #172630; border: none; }
    #launcher-detail, #focus-detail { min-height: 2; }
    #create-projects { height: 1fr; }
    #create-path, #create-purpose { margin-top: 1; }
    #create-selection { height: auto; color: #6cc9d6; }
    #home { height: 1fr; }
    #home-ai { height: auto; margin-top: 1; }
    #home-next, #home-unknown { height: auto; }
    #ask { margin-top: 1; }
    #home-hint { margin-top: 1; }
    #focus-filter { margin-bottom: 1; }
    #review-view Input, #review-view Select { margin-top: 1; }
    #bootstrap Input { margin-top: 1; margin-bottom: 1; }
    #context-body { height: 1fr; }
    #context-sources, #context-scroll { width: 1fr; height: 1fr; }
    #context-scroll { padding: 0 1; }
    #context-filter { margin-bottom: 1; }
    #context-detail { height: auto; }
    #context-receipt { color: #d6ad64; }
    #context-ledger, #setup-ledger { height: auto; color: #b8c5cc; }
    #setup-body { height: 1fr; }
    #setup-list, #setup-scroll { width: 1fr; height: 1fr; }
    #setup-scroll { padding: 0 1; }
    #setup-detail { height: auto; }
    #setup-notice { color: #e6b566; max-height: 2; }
    #runtime-body { height: 1fr; }
    #runtime-scroll { width: 2fr; height: 1fr; padding: 0 1; }
    #runtime-side { width: 1fr; height: 1fr; padding: 0 1; border-left: solid #344a57; }
    #runtime-list { height: 1fr; }
    #runtime-status { height: auto; color: #9daebb; }
    #runtime-banner { height: auto; max-height: 3; color: #e6b566; }
    #runtime-notice { height: auto; max-height: 3; color: #d6ad64; }
    #workspace-detail { height: auto; max-height: 11; }
    #workspace-notice { height: auto; max-height: 2; }
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True, show=False),
        Binding("ctrl+p", "providers", "Providers", priority=True, show=False),
        Binding("ctrl+n", "new_session", "New session", priority=True, show=False),
        Binding("ctrl+s", "setup", "Setup", priority=True, show=False),
        Binding("tab", "tab", "Next", priority=True, show=False),
    ]

    def __init__(
        self,
        store: Store,
        project: Path | None = None,
        *,
        runtime_state: RuntimeViewState | None = None,
        runtime_services: RuntimeTuiPort | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.store = store
        # A refusal raises here, before the app renders, so the CLI edge can print it.
        self.startup_bound = startup_binding(store, project, environment)
        self.entry_project = project.resolve() if project else None
        self.only_current = self.entry_project is not None
        self.view = "workspace"
        self.workspace_view: WorkspaceView | None = None
        self.workspace_refresh_busy = False
        self.workspace_refresh_requested = False
        self.workspace_observed_at: float | None = None
        self.workspace_refresh_error = ""
        self.workspace_status_notice = ""
        self.workspace_selection = WorkspaceSelection()
        self.workspace_rows: dict[str, tuple[Path, WorkspaceProjectStatus]] = {}
        self.workspace_plan: ManagedSessionPlan | None = None
        self.workspace_project_plan: ProjectCreatePlan | None = None
        self.workspace_picker_rows: dict[str, str] = {}
        self.focus_kind = ""
        self.focus_return = "home"
        self.form_kind = ""
        self.choices: list[SessionChoice] = []
        self.visible_choices: list[SessionChoice] = []
        self.known_projects: list[Path] = []
        self.selected_projects: list[Path] = []
        self.work_rows: list[dict] = []
        self.focus_work_ref: str | None = None
        self.session_id: str | None = None
        self.coordination_id: str | None = None
        self._guide_lock = asyncio.Lock()
        self.guide_answer: GuideAnswer | None = None
        self.guide_session_id: str | None = None
        self.review_target: tuple[str, str] | None = None
        self._focus_options: list[tuple[str, str, str]] = []
        self.context: dict | None = None
        self.context_selected: int | None = None
        self.context_detail_open = False
        self.context_budget: dict | None = None
        self.setup_plan: dict | None = None
        self.setup_plan_path: Path | None = None
        self.setup_session_id: str | None = None
        self.setup_return = "home"
        self.setup_provider = "off"
        self.setup_budget: dict | None = None
        self.setup_detail_open = False
        self.setup_busy = False
        self.setup_applying = False
        self.setup_error = ""
        self.setup_diff: dict[str, str] = {}
        self.setup_choosing = True
        self.runtime_state = runtime_state
        self.runtime_services = runtime_services
        self.runtime_confirmation: ConfirmationState | None = None
        self.runtime_migration_preview: RuntimeMigrationPreview | None = None
        self.runtime_rows = ()

    def compose(self) -> ComposeResult:
        with Vertical(id="workspace"):
            yield Static("counterfoil  Workspace", id="workspace-title", classes="title")
            yield Static("Projects in this workspace", id="workspace-scope", classes="scope")
            yield Static("─" * 48, classes="line")
            yield OptionList(id="workspace-list")
            yield Static(id="workspace-detail", classes="detail")
            yield Static(
                "n New session   c Custom   r Resume   p Projects\n"
                "↑↓ select   f Refresh   ? help   q quit",
                id="workspace-hint",
                classes="hint",
            )
            yield Static(id="workspace-notice", classes="notice")
        with Vertical(id="workspace-picker", classes="hidden"):
            yield Static(id="workspace-picker-title", classes="title")
            yield Static(id="workspace-picker-scope", classes="scope")
            yield Static("─" * 48, classes="line")
            yield OptionList(id="workspace-picker-list")
            yield Static("Enter select   Esc Workspace", classes="hint")
            yield Static(id="workspace-picker-notice", classes="notice")
        with Vertical(id="workspace-custom", classes="hidden"):
            yield Static("counterfoil  Custom session", classes="title")
            yield Static(
                "Use one saved loadout ID, or list ad hoc package and skill IDs.",
                classes="scope",
            )
            yield Static("─" * 48, classes="line")
            yield Input(
                placeholder="Saved loadout ID (optional)", id="workspace-custom-loadout"
            )
            yield Input(
                placeholder="Package IDs, comma separated", id="workspace-custom-packages"
            )
            yield Input(placeholder="Skill IDs, comma separated", id="workspace-custom-skills")
            yield Static("Enter preview selection   Esc Workspace", classes="hint")
            yield Static(id="workspace-custom-notice", classes="notice")
        with Vertical(id="workspace-project-create", classes="hidden"):
            yield Static("counterfoil  Create project", classes="title")
            yield Static(
                "Create an internal project in the selected repository.", classes="scope"
            )
            yield Static("─" * 48, classes="line")
            yield Input(placeholder="Project ID", id="workspace-project-id")
            yield Input(placeholder="Slug", id="workspace-project-slug")
            yield Input(placeholder="Display name", id="workspace-project-name")
            yield Input(
                placeholder="Existing content scopes, comma separated",
                id="workspace-project-scope",
            )
            yield Static(
                "Enter preview  ·  exact digest to apply  ·  Esc Workspace", classes="hint"
            )
            yield Static(id="workspace-project-preview", classes="detail")
            yield Input(
                placeholder="Paste exact plan digest to apply", id="workspace-project-confirm"
            )
            yield Static(id="workspace-project-notice", classes="notice")
        with Vertical(id="launcher", classes="hidden"):
            yield Static("counterfoil  Sessions", id="launcher-title", classes="title")
            yield Static(id="launcher-scope", classes="scope")
            yield Static("─" * 48, classes="line")
            yield Input(placeholder="Find a session", id="launcher-filter", classes="hidden")
            yield OptionList(id="session-list")
            yield Static(id="launcher-detail", classes="detail")
            yield Static(
                "Enter resume   n new   b bootstrap   m multi   s setup\n"
                "Tab scope   / find   ? help   q quit",
                classes="hint",
            )
            yield Static(id="launcher-notice", classes="notice")
        with Vertical(id="create", classes="hidden"):
            yield Static(id="create-title", classes="title")
            yield Static(
                "Choose exact adopted projects. Enter toggles a row.",
                id="create-scope",
                classes="scope",
            )
            yield Static("─" * 48, classes="line")
            yield OptionList(id="create-projects")
            yield Static(id="create-selection")
            yield Input(
                placeholder="Add exact adopted project path", id="create-path", classes="hidden"
            )
            yield Input(
                placeholder="Purpose (optional) · Enter creates session", id="create-purpose"
            )
            yield Static(
                "Space/Enter choose   a add path   Tab purpose   Esc cancel", classes="hint"
            )
            yield Static(id="create-notice", classes="notice")
        with Vertical(id="home", classes="hidden"):
            yield Static(id="home-title", classes="title")
            yield Static(id="home-scope", classes="scope")
            yield Static(id="home-assignment", classes="scope")
            yield Static("─" * 48, classes="line")
            yield Static(id="home-ai")
            yield Static(id="home-next", classes="detail")
            yield Static(id="home-unknown", classes="detail")
            yield Input(placeholder="Ask Counterfoil ›", id="ask")
            yield Static(
                "/ actions   Ctrl+N new   Ctrl+P provider\n"
                "Ctrl+S setup   Tab work   Esc sessions   ? help",
                id="home-hint",
                classes="hint",
            )
            yield Static(id="home-notice", classes="notice")
        with Vertical(id="focus-view", classes="hidden"):
            yield Static(id="focus-title", classes="title")
            yield Static(id="focus-scope", classes="scope")
            yield Static("─" * 48, classes="line")
            yield Input(placeholder="Find an action", id="focus-filter", classes="hidden")
            yield OptionList(id="focus-list")
            yield Static(id="focus-detail", classes="detail")
            yield Static(id="focus-hint", classes="hint")
        with Vertical(id="review-view", classes="hidden"):
            yield Static("counterfoil  Review assessment", classes="title")
            yield Static(id="review-target", classes="scope")
            yield Static("─" * 48, classes="line")
            yield Select(
                [
                    ("Accepted", "accepted"),
                    ("Accepted with gaps", "accepted-with-gaps"),
                    ("Rejected", "rejected"),
                ],
                prompt="Verdict",
                id="review-verdict",
            )
            yield Input(placeholder="Reviewer name", id="reviewer")
            yield Input(placeholder="Rationale · Enter saves review", id="review-rationale")
            yield Static(
                "Tab next field   Enter on rationale saves   Esc cancel", classes="hint"
            )
            yield Static(id="review-notice", classes="notice")
        with Vertical(id="bootstrap", classes="hidden"):
            yield Static("counterfoil  Bootstrap project", classes="title")
            yield Static("Create and adopt one new project directory.", classes="scope")
            yield Static("─" * 48, classes="line")
            yield Static("Parent directory", classes="scope")
            yield Input(id="bootstrap-parent")
            yield Static("Project name", classes="scope")
            yield Input(placeholder="One new directory name", id="bootstrap-name")
            yield Static("Tab next field   Enter on name creates   Esc cancel", classes="hint")
            yield Static(id="bootstrap-notice", classes="notice")
        with Vertical(id="context", classes="hidden"):
            yield Static("counterfoil  Project context", classes="title")
            yield Static(id="context-scope", classes="scope")
            yield Static(id="context-ledger")
            yield Static("─" * 48, classes="line")
            with Horizontal(id="context-body"):
                with Vertical(id="context-sources"):
                    yield Input(placeholder="Find a source or role", id="context-filter")
                    yield OptionList(id="context-list")
                with VerticalScroll(id="context-scroll", can_focus=True):
                    yield Static(id="context-detail")
            yield Static(id="context-receipt", classes="notice")
            yield Static(id="context-hint", classes="hint")
        with Vertical(id="setup", classes="hidden"):
            yield Static("counterfoil  Project setup", classes="title")
            yield Static(id="setup-scope", classes="scope")
            yield Static(id="setup-ledger")
            with Horizontal(id="setup-body"):
                yield OptionList(id="setup-list")
                with VerticalScroll(id="setup-scroll", can_focus=True):
                    yield Static(id="setup-detail")
            yield Input(id="setup-confirm", classes="hidden")
            yield Static(id="setup-notice", classes="notice")
            yield Static(id="setup-hint", classes="hint")
        with Vertical(id="runtime-workbench", classes="hidden"):
            yield Static("counterfoil  Runtime workbench", id="runtime-title", classes="title")
            yield Static(id="runtime-status")
            yield Static(id="runtime-banner")
            with Horizontal(id="runtime-body"):
                with VerticalScroll(id="runtime-scroll", can_focus=True):
                    yield Static(id="runtime-detail")
                with VerticalScroll(id="runtime-side", can_focus=True):
                    yield Static(id="runtime-side-detail")
                yield OptionList(id="runtime-list", classes="hidden")
            yield Input(
                placeholder="Work here or use /runtime /entity /messages /why",
                id="runtime-input",
            )
            yield Input(id="runtime-confirm", classes="hidden")
            yield Static(id="runtime-notice", classes="notice")
            yield Static(id="runtime-hint", classes="hint")

    async def on_mount(self) -> None:
        self._refresh_launcher()
        self.set_interval(1, self._workspace_freshness)
        self._set_layout()
        if self.runtime_state is not None:
            self._show("runtime")
            self._render_runtime_workbench()
            self.query_one("#runtime-input", Input).focus()
        elif self.startup_bound is not None:
            self._open_bound_session(self.startup_bound)
        else:
            self.query_one("#workspace-list", OptionList).focus()
        # Finish mounting before Git-backed reads; Resume is immediately usable.
        if self.runtime_state is None:
            self._refresh_workspace()

    def on_resize(self) -> None:
        self._set_layout()

    def _set_layout(self) -> None:
        compact = self.size.width < 80 or self.size.height < 24
        for widget_id in (
            "workspace",
            "workspace-picker",
            "workspace-custom",
            "workspace-project-create",
            "launcher",
            "create",
            "home",
            "focus-view",
            "review-view",
            "bootstrap",
            "context",
            "setup",
            "runtime-workbench",
        ):
            self.query_one(f"#{widget_id}").styles.padding = (0, 1) if compact else (1, 2)
        self._set_context_layout()
        self._set_setup_layout()
        self._set_runtime_layout()

    def _set_runtime_layout(self) -> None:
        side_visible = (
            self.size.width >= 100
            and self.runtime_state is not None
            and self.runtime_state.panel == "conversation"
        )
        self.query_one("#runtime-side").set_class(not side_visible, "hidden")

    def _set_context_layout(self) -> None:
        narrow = self.size.width < 100
        self.query_one("#context-sources").set_class(
            narrow and self.context_detail_open, "hidden"
        )
        self.query_one("#context-scroll").set_class(
            narrow and not self.context_detail_open, "hidden"
        )
        self.query_one("#context-hint", Static).update(
            "↑↓ / PgDn scroll   r refresh   Esc sources"
            if self.context_detail_open
            else "Enter inspect   Tab list   / search   r refresh   Esc back"
        )

    def _show(self, view: str) -> None:
        self.view = view
        visible = "workspace-picker" if view.startswith("workspace-pick-") else view
        for name, widget_id in (
            ("workspace", "workspace"),
            ("workspace-picker", "workspace-picker"),
            ("workspace-custom", "workspace-custom"),
            ("workspace-project-create", "workspace-project-create"),
            ("launcher", "launcher"),
            ("create", "create"),
            ("home", "home"),
            ("focus", "focus-view"),
            ("review", "review-view"),
            ("bootstrap", "bootstrap"),
            ("context", "context"),
            ("setup", "setup"),
            ("runtime", "runtime-workbench"),
        ):
            widget = self.query_one(f"#{widget_id}")
            widget.set_class(name != visible, "hidden")

    def _refresh_workspace(self, *, invalidate_plan: bool = False) -> None:
        if invalidate_plan:
            self.workspace_plan = None
            self._render_workspace()
        if self.workspace_refresh_busy:
            self.workspace_refresh_requested = True
            self._workspace_freshness()
            return
        self.workspace_refresh_busy = True
        self._workspace_freshness()
        self.run_worker(self._refresh_workspace_async(), group="workspace-status")

    def _workspace_freshness(self) -> None:
        if not self.query("#workspace-scope"):
            return
        age = (
            "no cached result"
            if self.workspace_observed_at is None
            else f"cached {max(0, int(time.monotonic() - self.workspace_observed_at))}s ago"
        )
        state = (
            "refreshing"
            if self.workspace_refresh_busy
            else f"refresh failed: {self.workspace_refresh_error}"
            if self.workspace_refresh_error
            else "last read completed"
        )
        self.query_one("#workspace-scope", Static).update(f"Status {age} · {state}")

    async def _refresh_workspace_async(self) -> None:
        try:
            while True:
                self.workspace_refresh_requested = False
                job = asyncio.create_task(
                    asyncio.to_thread(workspace_status, self.store.root, self.entry_project)
                )
                try:
                    view = await asyncio.shield(job)
                except asyncio.CancelledError:
                    # Keep ownership until the single read ends; do not accumulate
                    # background scans when the app shuts down or workers cancel.
                    while not job.done():
                        try:
                            await asyncio.shield(job)
                        except asyncio.CancelledError:
                            continue
                        except (OSError, ValueError, KeyError, TypeError):
                            break
                    if job.done() and not job.cancelled():
                        job.exception()
                    raise
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    self.workspace_refresh_error = str(exc)[:160]
                else:
                    self.workspace_view = view
                    self.workspace_observed_at = time.monotonic()
                    self.workspace_refresh_error = ""
                    self._render_workspace()
                if not self.workspace_refresh_requested:
                    break
        finally:
            self.workspace_refresh_busy = False
            self._workspace_freshness()

    def _render_workspace(self) -> None:
        if self.workspace_view is None or not self.query("#workspace-list"):
            return
        notice = self.query_one("#workspace-notice", Static)
        status_notice = ", ".join(reason.code for reason in self.workspace_view.reasons[:2])
        # An asynchronous read must not erase a newer explicit action result.
        if str(notice.render()) in {"", self.workspace_status_notice}:
            notice.update(status_notice)
        self.workspace_status_notice = status_notice
        listing = self.query_one("#workspace-list", OptionList)
        listing.clear_options()
        self.workspace_rows = {}
        for repository in self.workspace_view.repositories:
            for project in repository.projects:
                key = project.key
                row_id = ":".join(
                    (
                        key.repository_id,
                        key.project_id,
                        key.replica_id or "none",
                        key.checkout_id,
                    )
                )
                self.workspace_rows[row_id] = (repository.path, project)
                listing.add_option(
                    Option(
                        Text(
                            f"{repository.display_label} / {project.display_label}  "
                            f"{project.database_state}  {project.availability}"
                        ),
                        id=row_id,
                    )
                )
        if listing.option_count:
            selected = next(
                (
                    row_id
                    for row_id, (_, project) in self.workspace_rows.items()
                    if project.key == self.workspace_selection.project
                ),
                None,
            )
            if selected is None:
                selected = next(
                    (
                        row_id
                        for row_id, (_, project) in self.workspace_rows.items()
                        if project.availability == "available"
                    ),
                    next(iter(self.workspace_rows)),
                )
            listing.highlighted = tuple(self.workspace_rows).index(selected)
            self._select_workspace_row(selected)
        else:
            self.workspace_selection = WorkspaceSelection()
            self.query_one("#workspace-detail", Static).update(
                "No adopted project is available. Adopt one with counterfoil init PATH."
            )

    def _select_workspace_row(self, row_id: str) -> None:
        if self.workspace_view is None or row_id not in self.workspace_rows:
            return
        _, project = self.workspace_rows[row_id]
        previous = self.workspace_selection.project
        self.workspace_selection = select_project(
            self.workspace_selection,
            project.key,
            tuple(item.key for item in self.workspace_view.projects),
        )
        if self.workspace_selection.project != previous:
            self.workspace_plan = None
        self._render_workspace_detail(project)

    def _render_workspace_detail(self, project: WorkspaceProjectStatus) -> None:
        reasons = ", ".join(reason.code for reason in project.reasons[:2]) or "none"
        counts = (
            ", ".join(f"{name} {count}" for name, count in project.lifecycle_counts if count)
            or "none"
        )
        base = (
            f"Availability {project.availability} · DB {project.database_state}"
            f" · updated {project.last_updated_at or 'no durable revision'}\n"
            f"Default loadout {project.default_loadout_state} · reasons {reasons}\n"
            f"Work {self.workspace_selection.work_ref or 'required'}"
            f" · provider {self.workspace_selection.provider or 'required'}\n"
            f"Sessions {counts} · provider health {project.provider_health}"
        )
        detail = f"{project.display_label} · {project.key.project_id}\n{base}"
        if self.workspace_plan is not None:
            resolution = self.workspace_plan.resolution
            loadout = resolution.loadout_id or "ad hoc"
            revision = "virtual" if resolution.revision is None else f"r{resolution.revision}"
            context = (
                "context fully supplied"
                if resolution.context_fully_supplied
                else f"context partial; {len(resolution.omissions)} omission(s)"
            )
            skills = "none requested"
            if resolution.requested_skills:
                skills = ", ".join(
                    f"{item.skill_id} {item.state}; activation "
                    f"{'confirmed' if item.provider_confirmed is True else 'unknown'}"
                    for item in resolution.requested_skills[:2]
                )
                remaining = len(resolution.requested_skills) - 2
                if remaining > 0:
                    skills += f" · {remaining} more requested"
            detail = (
                f"{project.display_label} · {project.key.project_id}\n"
                f"Start {'ready' if self.workspace_plan.ready else 'blocked'}"
                f" · digest {self.workspace_plan.digest}\n"
            )
            if not self.workspace_plan.ready:
                findings = ", ".join(self.workspace_plan.start.findings[:2]) or "unknown"
                detail += f"Findings {findings}\n"
            detail += f"Loadout {loadout} {revision} · {context}\nSkills {skills}\n{base}"
        self.query_one("#workspace-detail", Static).update(detail)

    def _workspace_target(self) -> tuple[Path, ProjectRef, WorkspaceProjectStatus]:
        key = self.workspace_selection.project
        if key is None:
            raise ValueError("project-required")
        matches = [path for path, status in self.workspace_rows.values() if status.key == key]
        if len(matches) != 1:
            raise ValueError("project-repository-stale")
        fresh = selected_workspace_status(self.store.root, matches[0])
        status = fresh.project(key)
        repository = next(
            (
                row.path
                for row in fresh.repositories
                if row.repository_id == key.repository_id and status in row.projects
            ),
            None,
        )
        if repository is None:
            raise ValueError("project-repository-stale")
        ref = resolve_project(repository, key.project_id)
        if ref.replica_id != key.replica_id:
            raise ValueError("project-replica-stale")
        return repository, ref, status

    def _open_workspace_picker(self, kind: str) -> None:
        repository, ref, _ = self._workspace_target()
        listing = self.query_one("#workspace-picker-list", OptionList)
        listing.clear_options()
        self.workspace_picker_rows = {}
        if kind == "work":
            rows = assessment.work_listing(ref)["works"]
            for row in rows:
                work_ref = row["work_ref"]
                if not work_ref.startswith("file:"):
                    continue
                self.workspace_picker_rows[work_ref] = work_ref
                listing.add_option(Option(Text(f"{row['title']} · {work_ref}"), id=work_ref))
            title = "Choose Work"
            scope = f"{repository.name} / {ref.project_id} · file-owned Work only"
        else:
            for provider in ("claude", "codex", "gemini"):
                self.workspace_picker_rows[provider] = provider
                listing.add_option(Option(Text(provider.title()), id=provider))
            title = "Choose provider"
            scope = f"{repository.name} / {ref.project_id} · native provider"
        self.query_one("#workspace-picker-title", Static).update(f"counterfoil  {title}")
        self.query_one("#workspace-picker-scope", Static).update(scope)
        self.query_one("#workspace-picker-notice", Static).update(
            "No eligible file-owned Work. Add a tracked Work owner first."
            if kind == "work" and listing.option_count == 0
            else ""
        )
        self._show(f"workspace-pick-{kind}")
        if listing.option_count:
            listing.highlighted = 0
        listing.focus()

    def _preview_workspace_plan(self) -> None:
        try:
            repository, ref, status = self._workspace_target()
            selection = self.workspace_selection
            if selection.work_ref is None or selection.provider is None:
                raise ValueError("work-required or provider-required")
            custom = selection.custom_loadout_id is not None or bool(
                selection.custom_package_ids or selection.custom_skill_ids
            )
            choice: str | dict | None = None
            if custom:
                choice = (
                    selection.custom_loadout_id
                    if selection.custom_loadout_id is not None
                    else {
                        "package_ids": list(selection.custom_package_ids),
                        "requested_skill_ids": list(selection.custom_skill_ids),
                    }
                )
            self.workspace_plan = preview_managed_session(
                repository,
                selection.work_ref,
                state_root=self.store.root,
                provider=selection.provider,
                project_id=ref.project_id,
                selection=choice,
            )
            self._render_workspace_detail(status)
            self.query_one("#workspace-notice", Static).update(
                f"Press {'c' if choice is not None else 'n'} to start the displayed plan"
                if self.workspace_plan.ready
                else "Managed start blocked; review the findings above"
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.workspace_plan = None
            self.query_one("#workspace-notice", Static).update(f"Start preview refused: {exc}")

    def _workspace_new(self) -> None:
        try:
            selection = self.workspace_selection
            if selection.custom_loadout_id or (
                selection.custom_package_ids or selection.custom_skill_ids
            ):
                self.workspace_selection = clear_custom(selection)
                self.workspace_plan = None
            self._workspace_target()
            if self.workspace_selection.work_ref is None:
                self._open_workspace_picker("work")
            elif self.workspace_selection.provider is None:
                self._open_workspace_picker("provider")
            elif self.workspace_plan is None:
                self._preview_workspace_plan()
            else:
                self._apply_workspace_plan()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#workspace-notice", Static).update(f"Start refused: {exc}")

    def _apply_workspace_plan(self) -> None:
        plan = self.workspace_plan
        if plan is None:
            return
        if not plan.ready:
            self.query_one("#workspace-notice", Static).update(
                "Managed start blocked; review the displayed findings"
            )
            return
        receipt = apply_managed_session(
            plan, expected_digest=plan.digest, retry_key=plan.retry_key
        )
        self.session_id = receipt.saved_session_id
        self.workspace_plan = None
        self._refresh_workspace()
        self.query_one("#workspace-notice", Static).update(
            f"Started managed session {receipt.work_session_id}"
        )

    def _workspace_custom(self) -> None:
        if self.workspace_plan is not None and self.workspace_plan.selection is not None:
            try:
                self._workspace_target()
                self._apply_workspace_plan()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.query_one("#workspace-notice", Static).update(
                    f"Custom start refused: {exc}"
                )
            return
        try:
            self._workspace_target()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#workspace-notice", Static).update(f"Custom refused: {exc}")
            return
        self.workspace_plan = None
        for widget_id in (
            "workspace-custom-loadout",
            "workspace-custom-packages",
            "workspace-custom-skills",
        ):
            self.query_one(f"#{widget_id}", Input).value = ""
        self._show("workspace-custom")
        self.query_one("#workspace-custom-notice", Static).update("")
        self.query_one("#workspace-custom-loadout", Input).focus()

    def _accept_workspace_custom(self) -> None:
        def identifiers(widget_id: str) -> tuple[str, ...]:
            value = self.query_one(widget_id, Input).value
            return tuple(part.strip() for part in value.split(",") if part.strip())

        try:
            loadout_id = self.query_one("#workspace-custom-loadout", Input).value.strip()
            self.workspace_selection = set_custom(
                self.workspace_selection,
                identifiers("#workspace-custom-packages"),
                identifiers("#workspace-custom-skills"),
                loadout_id or None,
            )
            self.workspace_plan = None
            if self.workspace_selection.work_ref is None:
                self._open_workspace_picker("work")
            elif self.workspace_selection.provider is None:
                self._open_workspace_picker("provider")
            else:
                self._show("workspace")
                self._preview_workspace_plan()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#workspace-custom-notice", Static).update(
                f"Custom selection refused: {exc}"
            )

    def _workspace_create_project(self) -> None:
        try:
            self._workspace_target()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#workspace-notice", Static).update(f"Project create refused: {exc}")
            return
        self.workspace_project_plan = None
        for widget_id in (
            "workspace-project-id",
            "workspace-project-slug",
            "workspace-project-name",
            "workspace-project-scope",
            "workspace-project-confirm",
        ):
            self.query_one(f"#{widget_id}", Input).value = ""
        self.query_one("#workspace-project-preview", Static).update("")
        self.query_one("#workspace-project-notice", Static).update("")
        self._show("workspace-project-create")
        self.query_one("#workspace-project-id", Input).focus()

    def _preview_workspace_project(self) -> None:
        try:
            repository, _, _ = self._workspace_target()
            request = InternalProjectRequest(
                project_id=self.query_one("#workspace-project-id", Input).value.strip(),
                slug=self.query_one("#workspace-project-slug", Input).value.strip(),
                display_name=self.query_one("#workspace-project-name", Input).value.strip(),
                content_scope=tuple(
                    scope.strip()
                    for scope in self.query_one("#workspace-project-scope", Input).value.split(
                        ","
                    )
                    if scope.strip()
                ),
                retry_key=f"create-{uuid.uuid4().hex}",
            )
            self.workspace_project_plan = preview_internal_project(repository, request)
            self.query_one("#workspace-project-preview", Static).update(
                f"Project {request.project_id} · {request.display_name}\n"
                f"Scopes {', '.join(request.content_scope)}\n"
                f"Plan digest {self.workspace_project_plan.digest}\n"
                "No files written. Confirm exact digest to create."
            )
            self.query_one("#workspace-project-notice", Static).update("")
            self.query_one("#workspace-project-confirm", Input).focus()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.workspace_project_plan = None
            self.query_one("#workspace-project-notice", Static).update(
                f"Project preview refused: {exc}"
            )

    def _apply_workspace_project(self, confirmation: str) -> None:
        plan = self.workspace_project_plan
        if plan is None:
            self.query_one("#workspace-project-notice", Static).update("Preview required")
            return
        if confirmation != plan.digest:
            self.query_one("#workspace-project-notice", Static).update("Exact digest required")
            return
        try:
            repository, _, _ = self._workspace_target()
            if repository != plan.repository:
                raise ValueError("stale-project-selection")
            receipt = apply_internal_project(
                repository, plan.request, plan.digest, plan.request.retry_key
            )
            self.workspace_project_plan = None
            self._show("workspace")
            self._refresh_workspace()
            self.query_one("#workspace-notice", Static).update(
                f"Project {receipt.project_id} · {receipt.integration_status}"
            )
            self.query_one("#workspace-list", OptionList).focus()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#workspace-project-notice", Static).update(
                f"Project apply stale/refused: {exc}"
            )

    def _render_runtime_workbench(self) -> None:
        state = self.runtime_state
        if state is None:
            return
        width = max(40, self.size.width - (2 if self.size.width < 80 else 4))
        title = {
            "conversation": "Runtime workbench",
            "runtime": "Runtime status",
            "entity": "Evergreen entities",
            "messages": "Runtime messages",
            "why": "Why this context",
        }[state.panel]
        self.query_one("#runtime-title", Static).update(f"counterfoil  {title}")
        status = (
            "Runtime identity unavailable"
            if state.active_runtime is None or state.active_invocation_id is None
            else render_status_line(
                state.active_runtime,
                state.active_invocation_id,
                state.transport_phase,
                width,
            )
        )
        self.query_one("#runtime-status", Static).update(status)
        banner = (
            ""
            if state.staged_use is None or state.staged_use.status == "allowed"
            else render_staged_use(state.staged_use, width)
        )
        self.query_one("#runtime-banner", Static).update(banner)
        self.query_one("#runtime-side-detail", Static).update(
            render_runtime(state.active_runtime, max(30, width // 3))
        )
        self._set_runtime_layout()
        detail = self.query_one("#runtime-detail", Static)
        listing = self.query_one("#runtime-list", OptionList)
        listing.clear_options()
        listing.add_class("hidden")
        self.query_one("#runtime-scroll").remove_class("hidden")
        if state.panel == "conversation":
            detail.update(render_conversation(state.conversation, width))
        elif state.panel == "runtime":
            detail.update(render_runtime(state.active_runtime, width))
        elif state.panel == "entity" and state.page is not None:
            detail.update(render_entities(state.page, width))
            self.runtime_rows = state.page.rows
            for row in state.page.rows:
                listing.add_option(Option(Text(f"{row.primary}  {row.secondary}"), id=row.key))
            if not state.page.complete:
                listing.add_option(
                    Option(Text("More · bounded query incomplete"), id="__more__")
                )
            if state.page.rows or not state.page.complete:
                self.query_one("#runtime-scroll").add_class("hidden")
                listing.remove_class("hidden")
                listing.highlighted = 0
        elif state.panel == "messages" and state.page is not None:
            detail.update(render_messages(state.page, width))
        elif state.panel == "why":
            detail.update(render_why(state.projection, None, width))
        else:
            detail.update("This bounded runtime view has not been loaded.")
        self.query_one("#runtime-notice", Static).update(state.notice or "")
        hint = (
            "Enter focus   More pages explicitly   Esc conversation"
            if state.panel == "entity"
            else "m preview migration   a confirm   Esc conversation"
            if state.panel == "runtime"
            else "/runtime /entity /messages /why   Esc conversation"
        )
        self.query_one("#runtime-hint", Static).update(hint)

    def _runtime_page(self, panel: str, *, cursor: str | None = None) -> None:
        state = self.runtime_state
        services = self.runtime_services
        if state is None or state.active_runtime is None:
            return
        epoch = state.request_epoch + 1 if cursor is None else state.request_epoch
        page = (
            page_reset(f"{panel}:{state.active_runtime.address.runtime_id}", epoch)
            if cursor is None
            else state.page
        )
        if page is None:
            return
        try:
            page = page_started(page, request_epoch=epoch, cursor=cursor)
            self.runtime_state = replace(
                state, panel=panel, page=page, request_epoch=epoch, notice=None
            )
            if services is None:
                raise ValueError("Runtime services are not connected")
            request = PageRequest(
                state.active_runtime.address,
                None if cursor is None else OpaqueCursor(cursor),
                100,
            )
            result = (
                services.entity_children(request)
                if panel == "entity"
                else services.message_page(request)
            )
            page = page_succeeded(
                page,
                request_epoch=epoch,
                rows=result.rows,
                next_cursor=result.next_cursor,
                complete=result.complete,
                limits=result.limits,
            )
            self.runtime_state = replace(self.runtime_state, page=page)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failed = page_failed(page, request_epoch=epoch, error=str(exc))
            self.runtime_state = replace(
                self.runtime_state,
                page=failed,
                notice="Runtime read failed; retry this exact bounded query.",
            )
        self._render_runtime_workbench()

    def _open_runtime_panel(self, panel: str) -> None:
        state = self.runtime_state
        if state is None:
            self._notice("Runtime mode is not available for this legacy session")
            return
        services = self.runtime_services
        try:
            if panel == "conversation":
                self.runtime_state = replace(state, panel=panel, notice=None)
            elif panel == "runtime":
                current = state.active_runtime
                if services is not None and current is not None:
                    current = services.runtime_status(current.address)
                self.runtime_state = replace(
                    state, panel=panel, active_runtime=current, notice=None
                )
            elif panel in {"entity", "messages"}:
                self._runtime_page(panel)
                return
            elif panel == "why":
                if (
                    services is not None
                    and state.projection is not None
                    and state.active_invocation_id is not None
                ):
                    request = ProjectionLookupRequest(
                        state.active_invocation_id,
                        state.projection.projection_id,
                        state.projection.digest,
                    )
                    projection, staged = services.projection_why(request)
                    state = replace(state, projection=projection, staged_use=staged)
                self.runtime_state = replace(state, panel=panel, notice=None)
        except (OSError, ValueError, KeyError, TypeError):
            self.runtime_state = replace(
                state,
                panel=panel,
                notice="Runtime view refused; refresh the exact current identity.",
            )
        self._render_runtime_workbench()

    def _focus_runtime_entity(self, key: str) -> None:
        state = self.runtime_state
        services = self.runtime_services
        if state is None or services is None:
            return
        row = next((item for item in self.runtime_rows if item.key == key), None)
        if row is None or row.target_runtime is None or row.target_entity_id is None:
            self.runtime_state = replace(
                state, notice="Entity focus requires an exact runtime and entity identity."
            )
            self._render_runtime_workbench()
            return
        request = InvocationFocusRequest.from_dict(
            services.auth,
            {
                "schema": "counterfoil-runtime-focus-request-v1",
                "project_id": row.target_runtime.project_id,
                "replica_id": row.target_runtime.replica_id,
                "invocation_id": state.active_invocation_id,
                "target_runtime_id": row.target_runtime.runtime_id,
                "target_entity_id": row.target_entity_id,
                "expected_revision": state.active_invocation_revision,
                "retry_key": f"tui-focus-{state.request_epoch + 1}",
            },
        )
        try:
            result = services.invocation_focus(request)
            self.runtime_state = change_visible_focus(
                state, result.receipt, result.handoff_item
            )
            # Focus creates a new prepared invocation at its initial revision.
            self.runtime_state = replace(self.runtime_state, active_invocation_revision=0)
        except (OSError, ValueError, KeyError, TypeError):
            self.runtime_state = replace(
                state, notice="Focus change refused; visible conversation was preserved."
            )
        self._render_runtime_workbench()
        self.query_one("#runtime-input", Input).focus()

    def _preview_runtime_migration(self) -> None:
        if self.runtime_state is None or self.runtime_services is None:
            return
        try:
            preview = self.runtime_services.migration_preview()
            self.runtime_migration_preview = preview
            self.runtime_confirmation = begin_confirmation("migration", preview.digest)
            self.runtime_state = replace(
                self.runtime_state,
                panel="runtime",
                notice="\n".join(preview.summary) + f"\nExpected digest {preview.digest}",
            )
        except (OSError, ValueError, KeyError, TypeError):
            self.runtime_state = replace(
                self.runtime_state,
                notice="Migration preview refused; no project bytes were changed.",
            )
        self._render_runtime_workbench()

    def _confirm_runtime_migration(self) -> None:
        if self.runtime_confirmation is None:
            return
        field = self.query_one("#runtime-confirm", Input)
        field.placeholder = f"Type {self.runtime_confirmation.prefix} to apply this migration"
        field.value = ""
        field.remove_class("hidden")
        field.focus()

    def _apply_runtime_migration_confirmed(self, value: str) -> None:
        if (
            self.runtime_confirmation is None
            or self.runtime_services is None
            or self.runtime_state is None
        ):
            return
        confirmed = confirm_exact(self.runtime_confirmation, value.strip())
        self.runtime_confirmation = confirmed
        if confirmed.phase != "confirmed":
            self.runtime_state = replace(self.runtime_state, notice=confirmed.error)
            self._render_runtime_workbench()
            return
        try:
            message = self.runtime_services.migration_apply(
                MigrationApplyRequest(confirmed.digest)
            )
            self.runtime_state = replace(self.runtime_state, notice=message)
            self.query_one("#runtime-confirm", Input).add_class("hidden")
            self.query_one("#runtime-input", Input).focus()
        except (OSError, ValueError, KeyError, TypeError):
            recovery = (
                self.runtime_migration_preview.recovery_action
                if self.runtime_migration_preview is not None
                else "Preserve the migration journal and retry the exact reviewed digest."
            )
            self.runtime_state = replace(
                self.runtime_state, notice=f"Migration apply failed. Recovery: {recovery}"
            )
        self._render_runtime_workbench()

    def _notice(self, message: str) -> None:
        target = (
            f"#{self.view}-notice"
            if self.view in {"review", "create", "bootstrap", "launcher"}
            else "#context-receipt"
            if self.view == "context"
            else "#home-notice"
        )
        self.query_one(target, Static).update(message)

    def _refresh_launcher(self) -> None:
        self.choices = session_choices(
            self.store, self.entry_project if self.only_current else None
        )
        children: set[str] = set()
        for choice in self.choices:
            if choice.kind == "multi-project":
                try:
                    children.update(
                        member["session_id"]
                        for member in read_multi_session(self.store, choice.id)["members"]
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        self.visible_choices = [
            choice
            for choice in self.choices
            if choice.kind == "multi-project" or choice.id not in children
        ]
        label = (
            f"{self.entry_project.name} · this project"
            if self.only_current and self.entry_project
            else "all saved projects"
        )
        self.query_one("#launcher-scope", Static).update(label)
        self._render_launcher_choices()

    def _render_launcher_choices(self) -> None:
        query = self.query_one("#launcher-filter", Input).value.casefold().strip()
        listing = self.query_one("#session-list", OptionList)
        listing.clear_options()
        matches = [
            choice
            for choice in self.visible_choices
            if query in f"{choice.purpose} {choice.project} {choice.id}".casefold()
        ]
        for choice in matches:
            project_label = (
                f"{choice.member_count} projects · multi"
                if choice.kind == "multi-project"
                else f"{Path(choice.project).name} · single"
            )
            label = (
                f"{choice.purpose or 'Untitled session'}    {project_label} · {choice.id[-6:]}"
            )
            listing.add_option(Option(Text(label), id=choice.id))
        if matches:
            listing.highlighted = 0
            self._show_choice_detail(matches[0])
        else:
            self.query_one("#launcher-detail", Static).update(
                "No matching sessions. Press Esc to clear the filter, or n/m to create."
            )

    def _show_choice_detail(self, choice: SessionChoice) -> None:
        self.query_one("#launcher-detail", Static).update(
            f"{choice.kind} · {choice.id}\n{choice.project} · created {choice.created_at}"
        )

    def _known_project_paths(self) -> list[Path]:
        paths = [self.entry_project] if self.entry_project else []
        paths.extend(Path(entry["project"]) for entry in self.store.sessions())
        return list(dict.fromkeys(path.resolve() for path in paths if path is not None))

    def _show_create(self, kind: str) -> None:
        self.form_kind = kind
        self.known_projects = self._known_project_paths()
        self.selected_projects = [self.entry_project] if self.entry_project else []
        self.query_one("#create-title", Static).update(
            "counterfoil  New session"
            if kind == "single"
            else "counterfoil  New multi-project session"
        )
        self.query_one("#create-purpose", Input).value = ""
        self.query_one("#create-path", Input).value = ""
        self.query_one("#create-path").add_class("hidden")
        self.query_one("#create-notice", Static).update("")
        self._show("create")
        self._render_create_projects()
        if kind == "single" and self.selected_projects:
            self.query_one("#create-purpose", Input).focus()
        elif self.known_projects:
            self.query_one("#create-projects", OptionList).focus()
        else:
            self._add_project_path()

    def _render_create_projects(self) -> None:
        listing = self.query_one("#create-projects", OptionList)
        listing.clear_options()
        for index, path in enumerate(self.known_projects):
            mark = "●" if path in self.selected_projects else "○"
            listing.add_option(Option(Text(f"{mark} {path.name}    {path}"), id=str(index)))
        if self.known_projects:
            listing.highlighted = 0
        selected = ", ".join(path.name for path in self.selected_projects) or "none"
        active = (
            f" · Active first: {self.selected_projects[0].name}"
            if self.form_kind == "multi" and self.selected_projects
            else ""
        )
        self.query_one("#create-selection", Static).update(f"Selected: {selected}{active}")

    def _toggle_project(self, index: int) -> None:
        if not 0 <= index < len(self.known_projects):
            return
        path = self.known_projects[index]
        if self.form_kind == "single":
            self.selected_projects = [path]
        elif path in self.selected_projects:
            self.selected_projects.remove(path)
        else:
            self.selected_projects.append(path)
        self._render_create_projects()
        self.query_one("#create-projects", OptionList).highlighted = index

    def _add_project_path(self) -> None:
        field = self.query_one("#create-path", Input)
        field.remove_class("hidden")
        field.focus()

    def _accept_project_path(self) -> None:
        field = self.query_one("#create-path", Input)
        try:
            path = Path(field.value.strip()).expanduser().resolve(strict=True)
            load_project(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Adopt a project first with counterfoil init PATH: {exc}")
            return
        if path not in self.known_projects:
            self.known_projects.append(path)
        if self.form_kind == "single":
            self.selected_projects = [path]
        elif path not in self.selected_projects:
            self.selected_projects.append(path)
        field.value = ""
        field.add_class("hidden")
        self._render_create_projects()
        self.query_one("#create-purpose", Input).focus()

    def _create(self) -> None:
        purpose = self.query_one("#create-purpose", Input).value.strip()
        try:
            if self.form_kind == "single":
                if len(self.selected_projects) != 1:
                    raise ValueError("Choose one adopted project")
                session = new_project_session(self.store, self.selected_projects[0], purpose)
                self.coordination_id = None
                self.session_id = session["id"]
            elif self.form_kind == "multi":
                coordination = create_multi_session(self.store, self.selected_projects, purpose)
                self.coordination_id = coordination["id"]
                self.session_id = coordination["active_session_id"]
            else:
                raise ValueError("Choose a session type")
            self._open_home(fresh=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Cannot create session: {exc}")

    def _open_choice(self, choice_id: str) -> None:
        choice = next((item for item in self.visible_choices if item.id == choice_id), None)
        if choice is None:
            return
        try:
            if choice.kind == "multi-project":
                coordination = read_multi_session(self.store, choice.id)
                self.coordination_id = choice.id
                self.session_id = coordination["active_session_id"]
            else:
                bound = bind_chosen_session(self.store, choice.id)
                self.coordination_id = None
                self.session_id = bound.session_id
            self._open_home()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#launcher-detail", Static).update(f"Cannot open session: {exc}")

    def action_new_session(self) -> None:
        if self.view not in {"launcher", "home"}:
            return
        try:
            project = (
                Path(self.store.for_launch(self.session_id)["project"])
                if self.view == "home" and self.session_id
                else self.entry_project
            )
            if project is None:
                self._show_create("single")
                return
            session = new_project_session(self.store, project)
            self.session_id = session["id"]
            self.coordination_id = None
            self._open_home(fresh=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Cannot create session: {exc}")

    def _show_bootstrap(self) -> None:
        self.query_one("#bootstrap-parent", Input).value = str(Path.home() / "Projects")
        self.query_one("#bootstrap-name", Input).value = ""
        self.query_one("#bootstrap-notice", Static).update("")
        self._show("bootstrap")
        self.query_one("#bootstrap-name", Input).focus()

    def _bootstrap(self) -> None:
        project: Path | None = None
        destination: Path | None = None
        try:
            name = self.query_one("#bootstrap-name", Input).value.strip()
            parent = self.query_one("#bootstrap-parent", Input).value.strip()
            if not parent:
                raise ValueError("Enter a parent directory")
            destination = bootstrap_destination(name, Path(parent))
            result = bootstrap_project(name, Path(parent))
            project = Path(result["project"])
            session = new_project_session(self.store, project)
            self.entry_project = project
            self.only_current = True
            self.session_id = session["id"]
            self.coordination_id = None
            self._open_home(fresh=True)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            if project is not None:
                notice = f"Project created at {project}; cannot open fresh session: {exc}"
            elif isinstance(exc, sqlite3.Error) and destination is not None:
                notice = (
                    f"Bootstrap target retained at {destination}; adoption failed: {exc}. "
                    "After resolving the database error, recover with "
                    f"counterfoil init {shlex.quote(str(destination))}"
                )
            else:
                notice = f"Cannot bootstrap project: {exc}"
            self._notice(notice)

    def _open_bound_session(self, bound: Bound) -> None:
        """Open home on the session the launch environment bound, and say so."""
        self.coordination_id = None
        self.session_id = bound.session_id
        try:
            self._open_home()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.session_id = None
            self._show("workspace")
            self.query_one("#workspace-notice", Static).update(
                f"Cannot open session {bound.session_id} bound by the launch environment: {exc}"
            )
            self.query_one("#workspace-list", OptionList).focus()
            return
        notice = (
            f"Session {bound.session_id} bound by the launch environment "
            "(COUNTERFOIL_SESSION_ID)"
        )
        earlier = str(self.query_one("#home-notice", Static).render())
        self._notice(f"{notice}\n{earlier}" if earlier else notice)

    def _open_home(self, *, fresh: bool = False) -> None:
        if self.session_id is None:
            return
        self.store.for_launch(self.session_id)
        self.workers.cancel_group(self, "guide")
        self._show("home")
        self.query_one("#home-notice", Static).update("")
        self.guide_answer = None
        self.guide_session_id = None
        self.review_target = None
        self.query_one("#ask", Input).value = ""
        if fresh:
            self.query_one("#home-ai", Static).update(
                "Counterfoil  Project context is prepared."
            )
            self.query_one("#home-next", Static).update(
                "Next   /context to inspect · Ctrl+P to choose a provider"
            )
            self.query_one("#home-unknown", Static).update(
                "Limits   Prepared locally; not supplied to a provider"
            )
            self._refresh_home()
            self._notice(
                f"Fresh session {self.session_id} · context prepared · no provider started"
            )
            self.query_one("#ask", Input).focus()
            return
        self.query_one("#home-ai", Static).update(
            "Counterfoil  Reading this session's bounded local context…"
        )
        self.query_one("#home-next", Static).update("Suggested   Waiting for the guide")
        self.query_one("#home-unknown", Static).update(
            "Limits   Local checks do not prove delivery"
        )
        self._refresh_home()
        self._answer("Orient me: current scope, evidence, limits, and next useful action.")
        self.query_one("#ask", Input).focus()

    def _refresh_home(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        repository = Path(session["project"])
        project = self.store.project_ref_for_session(self.session_id) or repository
        title = session.get("purpose") or "Untitled session"
        self.query_one("#home-title", Static).update(
            f"counterfoil  {repository.name} / {title}"
        )
        self.query_one("#home-scope", Static).update(
            f"{self.session_id[-6:]} · method r{session['method_revision']}"
            + (f" · {self.coordination_id[-6:]} multi" if self.coordination_id else "")
        )
        self.query_one("#home-assignment", Static).update(
            f"next launch  {session.get('work_ref') or 'no work selected'}"
        )
        try:
            listing = assessment.work_listing(project)
            self.work_rows = listing["works"]
            omitted = listing.get("coverage", {}).get("omitted", [])
            if omitted:
                self._notice(f"Observation partial: {len(omitted)} path(s) omitted")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.work_rows = []
            self._notice(f"Work unavailable: {exc}")

    def _open_focus(self, kind: str, *, return_to: str = "home") -> None:
        self.focus_kind = kind
        self.focus_return = return_to
        self._show("focus")
        self.query_one("#focus-filter", Input).value = ""
        self.query_one("#focus-filter").set_class(kind != "commands", "hidden")
        titles = {
            "commands": "Actions",
            "providers": "Native provider",
            "work": "Work in this project",
            "project": "Active project",
            "evidence": "Evidence",
            "answer": "Counterfoil answer",
            "help": "Keys and exact scope",
        }
        self.query_one("#focus-title", Static).update(f"counterfoil  {titles[kind]}")
        self._render_focus_options()
        if kind == "commands":
            self.query_one("#focus-filter", Input).focus()
        else:
            self.query_one("#focus-list", OptionList).focus()

    def _current_budget(self) -> dict:
        if self.session_id is None:
            raise ValueError("Choose an exact session first")
        session = self.store.for_launch(self.session_id)
        return measure_launch_context(
            session,
            prompt_for(session, PREFLIGHT_ATTACHMENT_ID),
            context_inventory(
                self.store.project_ref_for_session(self.session_id) or Path(session["project"])
            ),
        )

    @staticmethod
    def _budget_ledger(budget: dict) -> str:
        prompt = budget["prompt"]
        return (
            f"Counterfoil prompt: {prompt['utf8_bytes']} bytes / "
            f"{prompt['token_estimate']['value']} heuristic tokens\n"
            "Provider context: unknown · tools, skills, history…"
        )

    @staticmethod
    def _budget_detail(budget: dict) -> str:
        prompt = budget["prompt"]
        capabilities = budget["capability_lifecycle"]
        return (
            f"Exact Counterfoil prompt: {prompt['utf8_bytes']} UTF-8 bytes\n"
            f"Heuristic tokens: {prompt['token_estimate']['value']}\n"
            f"Method: {prompt['token_estimate']['method']}\n\n"
            f"Input allocation: {prompt.get('allocation_tokens', 'unknown')}\n"
            f"Allocation status: {prompt['allocation_status']}\n"
            "Model window: unknown\n\nCapability evidence counts\n"
            + "\n".join(
                f"{key}: {len(value) if isinstance(value, list) else value}"
                for key, value in capabilities.items()
            )
            + "\n\nProvider context not measured\n"
            + "\n".join(budget["excluded_surfaces"])
            + "\n\nWarnings\n"
            + "\n".join(budget["warnings"])
            + "\n\nSource sizes overlap; they are not an additive prompt total. "
            "An estimate does not prove fit, attention or compliance."
        )

    def action_setup(self) -> None:
        if self.view not in {"home", "launcher"}:
            return
        origin = self.view
        try:
            if origin == "launcher":
                listing = self.query_one("#session-list", OptionList)
                if self.entry_project is None or listing.highlighted is None:
                    raise ValueError("Open or create an exact project session first")
                selected = listing.get_option_at_index(listing.highlighted).id
                choice = next(item for item in self.visible_choices if item.id == selected)
                if (
                    choice.kind != "single-project"
                    or Path(choice.project) != self.entry_project
                ):
                    raise ValueError("Open an exact project session first")
                self.session_id = choice.id
                self.coordination_id = None
            if self.setup_session_id == self.session_id and self.setup_plan is not None:
                # A pending apply journal intentionally blocks project loading. Retained
                # recovery uses only saved session identity; apply still checks every pin.
                session = self.store.read(self.session_id)
                if (
                    session["project"] != self.setup_plan["project"]
                    or session.get("project_id") != self.setup_plan["project_id"]
                    or self.setup_budget is None
                    or self.setup_budget["session"]["id"] != self.session_id
                ):
                    raise ValueError("Retained setup belongs to a different session project")
                budget = self.setup_budget
            else:
                budget = self._current_budget()
                self.setup_plan = None
                self.setup_plan_path = None
                self.setup_error = ""
            self.setup_return = origin
            self.setup_session_id = self.session_id
            self.setup_budget = budget
            self.query_one("#setup-scope", Static).update(
                f"{Path(budget['session']['project']).name} · session {self.session_id[-6:]}"
                + (" · retained plan" if self.setup_plan else "")
            )
            self.query_one("#setup-ledger", Static).update(self._budget_ledger(budget))
            self.query_one("#setup-confirm").add_class("hidden")
            self._show("setup")
            if self.setup_plan:
                self._render_setup_plan()
            else:
                self._setup_provider_choices()
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            self._notice(f"Setup unavailable: {exc}")

    def _set_setup_layout(self) -> None:
        narrow = self.size.width < 100
        self.query_one("#setup-list").set_class(narrow and self.setup_detail_open, "hidden")
        self.query_one("#setup-scroll").set_class(
            narrow and not self.setup_detail_open, "hidden"
        )
        self.query_one("#setup-hint", Static).update(
            "Applying reviewed plan…"
            if self.setup_applying
            else "Generating…   Esc return"
            if self.setup_busy
            else "Enter generate proposal   Esc back"
            if self.setup_choosing
            else "Enter inspect   a apply   g generate   Esc back\n↑↓ / PgDn scroll details"
        )

    def _setup_provider_choices(self) -> None:
        self.setup_choosing = True
        self.setup_detail_open = False
        listing = self.query_one("#setup-list", OptionList)
        listing.clear_options()
        for provider, label in (
            ("off", "Off · deterministic local preview"),
            ("claude", "Claude · headless proposal"),
            ("codex", "Codex · headless proposal"),
        ):
            listing.add_option(Option(label, id=provider))
        listing.highlighted = 0
        self.query_one("#setup-detail", Static).update(
            "Choose a proposal provider.\n\n"
            "Opening setup writes nothing and starts no provider. "
            "Enter generates a proposal; apply is a separate digest confirmation.\n\n"
            "Targets: AGENTS.md, CLAUDE.md, GEMINI.md, .counterfoil/SETUP.md.\n\n"
            "Claude/Codex use bounded read-only headless execution. Gemini and custom "
            "adapters are unsupported. No installation, credentials or owner changes."
        )
        self.query_one("#setup-notice", Static).update("Choose provider · no project writes")
        self._set_setup_layout()
        listing.focus()

    def _generate_setup(self, provider: str) -> None:
        if self.setup_busy or self.setup_session_id is None or self.setup_budget is None:
            return
        self.setup_busy = True
        self.query_one("#setup-confirm").add_class("hidden")
        self.query_one("#setup-notice", Static).update(f"Generating {provider} proposal…")
        self._set_setup_layout()
        self.run_worker(
            self._generate_setup_async(
                self.setup_session_id, Path(self.setup_budget["session"]["project"]), provider
            ),
            group="setup",
            exit_on_error=False,
        )

    async def _generate_setup_async(
        self, session_id: str, project: Path, provider: str
    ) -> None:
        try:
            # The session is the one this screen holds: an explicit selection, so the launch
            # environment names nothing here.
            result = await asyncio.to_thread(
                propose_setup, self.store, project, provider, session_id, environment={}
            )
            if session_id != self.session_id or session_id != self.setup_session_id:
                return
            self.setup_plan = result["plan"]
            self.setup_budget = result["budget"]
            self.query_one("#setup-ledger", Static).update(
                self._budget_ledger(self.setup_budget)
            )
            self.setup_provider = provider
            self.query_one("#setup-scope", Static).update(
                f"{project.name} · provider {provider} · proposal only"
            )
            self.setup_plan_path = None
            self.setup_error = ""
            self.setup_diff = {}
            for row in self.setup_plan["targets"]:
                # Display only verified before bytes; service pins remain authoritative.
                before = _target_bytes(project, row["path"])
                digest = hashlib.sha256(before).hexdigest() if before is not None else None
                if digest != row.get("before_sha256"):
                    self.setup_diff[row["path"]] = (
                        "Before bytes changed; regenerate the preview."
                    )
                elif "after" in row:
                    self.setup_diff[row["path"]] = (
                        "".join(
                            difflib.unified_diff(
                                (before or b"").decode().splitlines(keepends=True),
                                row["after"].splitlines(keepends=True),
                                fromfile=row["path"] + " (before)",
                                tofile=row["path"] + " (after)",
                            )
                        )
                        or "No changes."
                    )
            self._render_setup_plan()
            self.query_one("#setup-notice", Static).update(
                "Preview only · a confirms apply separately"
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if session_id == self.session_id and session_id == self.setup_session_id:
                self.setup_error = f"Proposal refused: {exc}"
                if self.setup_plan:
                    self._render_setup_plan()
                self.query_one("#setup-notice", Static).update(self.setup_error)
                self.query_one("#setup-detail", Static).update(self.setup_error)
        finally:
            self.setup_busy = False
            self._set_setup_layout()

    def _render_setup_plan(self) -> None:
        if not self.setup_plan:
            return
        self.setup_choosing = False
        self.setup_detail_open = False
        listing = self.query_one("#setup-list", OptionList)
        listing.clear_options()
        listing.add_option(Option("Plan · budget, owners and limits", id="summary"))
        for row in self.setup_plan["targets"]:
            listing.add_option(Option(Text(f"{row['path']} · {row['action']}"), id=row["path"]))
        listing.highlighted = 0
        self._show_setup_detail("summary")
        self._set_setup_layout()
        if self.view == "setup":
            listing.focus()

    def _show_setup_detail(self, key: str, *, inspect: bool = False) -> None:
        plan = self.setup_plan
        if plan is None:
            return
        if key == "summary":
            detail = (
                f"Project: {plan['project']}\nProvider: {self.setup_provider}\n"
                f"Ready: {plan['ready']}\nPlan digest: {plan['plan_digest']}\n\n"
                f"Omissions: {json.dumps(plan['omissions'], ensure_ascii=False)}\n"
                f"Conflicts: {json.dumps(plan['conflicts'], ensure_ascii=False)}\n"
                "Owner recommendations (proposal only): "
                f"{json.dumps(plan['owner_recommendations'], ensure_ascii=False)}\n\n"
                "Limits\n"
                + "\n".join(plan["limits"])
                + "\n\n"
                + self._budget_detail(self.setup_budget)
            )
            if self.setup_error:
                detail = self.setup_error + "\n\n" + detail
            if self.setup_plan_path:
                detail = (
                    "Recovery / retry with the same plan:\n"
                    + self._setup_recovery_command()
                    + "\n\n"
                    + detail
                )
        else:
            row = next(item for item in plan["targets"] if item["path"] == key)
            detail = (
                f"{key} · {row['action']}\nBefore SHA-256: {row.get('before_sha256')}\n"
                f"After SHA-256: {row.get('after_sha256')}\n\n"
                + self.setup_diff.get(key, "No diff available; inspect conflicts in the plan.")
            )
        self.query_one("#setup-detail", Static).update(detail)
        if inspect:
            self.setup_detail_open = True
            self._set_setup_layout()
            scroll = self.query_one("#setup-scroll", VerticalScroll)
            scroll.scroll_home(animate=False)
            scroll.focus()

    def _confirm_setup(self) -> None:
        if self.setup_busy or not self.setup_plan or not self.setup_plan["ready"]:
            return
        field = self.query_one("#setup-confirm", Input)
        field.value = ""
        field.placeholder = f"Type digest {self.setup_plan['plan_digest'][:12]} then Enter"
        field.remove_class("hidden")
        self.query_one("#setup-notice", Static).update("Confirm exact plan · Esc cancels")
        field.focus()

    def _setup_recovery_command(self) -> str:
        return (
            f"counterfoil setup apply {shlex.quote(self.setup_plan['project'])} "
            f"--plan {shlex.quote(str(self.setup_plan_path))} "
            f"--expected-plan-digest {self.setup_plan['plan_digest']}"
        )

    def _apply_setup_confirmed(self, value: str) -> None:
        if (
            self.setup_busy
            or not self.setup_plan
            or self.query_one("#setup-confirm").has_class("hidden")
        ):
            return
        digest = self.setup_plan["plan_digest"]
        if value.strip() not in {digest, digest[:12]}:
            self.query_one("#setup-notice", Static).update(
                "Plan digest mismatch; no files changed"
            )
            return
        self.setup_busy = True
        self.setup_applying = True
        self.query_one("#setup-confirm").add_class("hidden")
        self.query_one("#setup-notice", Static).update("Applying reviewed plan…")
        self.run_worker(
            self._apply_setup_async(self.setup_plan), group="setup", exit_on_error=False
        )

    async def _apply_setup_async(self, plan: dict) -> None:
        try:
            self.setup_plan_path = None
            self.setup_plan_path = await asyncio.to_thread(self._save_setup_plan, plan)
            await asyncio.to_thread(
                apply_setup, Path(plan["project"]), plan, plan["plan_digest"]
            )
            self.setup_error = ""
            self.query_one("#setup-notice", Static).update(
                "Applied reviewed local setup · no provider started"
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.setup_error = f"Apply refused: {exc}"
            self.query_one("#setup-notice", Static).update(
                "Apply refused · plan retained; recovery in details"
            )
            self._show_setup_detail("summary", inspect=True)
        finally:
            self.setup_busy = False
            self.setup_applying = False
            self._set_setup_layout()

    def _save_setup_plan(self, plan: dict) -> Path:
        project = Path(plan["project"])
        root = self.store.root
        folder = root / "setup-plans"
        path = folder / f"{plan['plan_digest']}.json"
        if (
            root.resolve() != root
            or folder.is_symlink()
            or folder.resolve().is_relative_to(project)
            or path.is_symlink()
        ):
            raise ValueError("Recovery copy must stay in private state outside the project")
        atomic_json(path, plan)
        _sync_directory(folder)
        _sync_directory(root)
        return path

    def action_context(self) -> None:
        if self.session_id is None:
            return
        self.context_detail_open = False
        self.context_selected = None
        self.query_one("#context-filter", Input).value = ""
        self._show("context")
        self._refresh_context()
        self._set_context_layout()
        self.query_one("#context-filter", Input).focus()

    def _refresh_context(self) -> None:
        if self.session_id is None:
            return
        try:
            session = self.store.for_launch(self.session_id)
            self.context = context_inventory(
                self.store.project_ref_for_session(self.session_id) or Path(session["project"])
            )
            self.context_budget = measure_launch_context(
                session, prompt_for(session, PREFLIGHT_ATTACHMENT_ID), self.context
            )
            self.query_one("#context-ledger", Static).update(
                self._budget_ledger(self.context_budget)
            )
            self.query_one("#context-scope", Static).update(
                f"{Path(self.context['project']).name} · {self.session_id}\n"
                f"Method r{self.context['method_revision']} · "
                f"Context {self.context['declared_context_status']}"
            )
            self.query_one("#context-receipt", Static).update(
                "Prepared locally · provider receipt and compliance unverified"
            )
            self._render_context_sources()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.context = None
            self.context_budget = None
            self.query_one("#context-ledger", Static).update(
                "Counterfoil prompt: unavailable\nProvider context: unknown"
            )
            self.context_selected = None
            self.query_one("#context-list", OptionList).clear_options()
            self.query_one("#context-detail", Static).update("No current inventory available.")
            self._notice(f"Context unavailable: {exc}")

    def _render_context_sources(self) -> None:
        if self.context is None:
            return
        query = self.query_one("#context-filter", Input).value.casefold().strip()
        listing = self.query_one("#context-list", OptionList)
        listing.clear_options()
        matching = []
        if not query or query in "budget capabilities allocation tokens unknown":
            matching.append(-1)
            listing.add_option(Option("Budget and capability evidence", id="-1"))
        for index, source in enumerate(self.context["sources"]):
            if (
                query
                not in (
                    f"{source['path']} {source['role']} {source['availability']}"
                ).casefold()
            ):
                continue
            matching.append(index)
            path = Path(source["path"]).relative_to(self.context["project"])
            listing.add_option(
                Option(Text(f"{path}  · {source['availability']}"), id=str(index))
            )
        if matching:
            selected = (
                self.context_selected if self.context_selected in matching else matching[0]
            )
            listing.highlighted = matching.index(selected)
            self._show_context_source(selected)
        else:
            self.context_selected = None
            self.query_one("#context-detail", Static).update("No matching sources.")

    def _show_context_source(self, index: int) -> None:
        if index == -1 and self.context_budget:
            self.context_selected = -1
            self.query_one("#context-detail", Static).update(
                self._budget_detail(self.context_budget)
            )
            return
        if self.context is None or not 0 <= index < len(self.context["sources"]):
            return
        self.context_selected = index
        source = self.context["sources"][index]
        modified = source["modified_at"]
        self.query_one("#context-detail", Static).update(
            f"Path: {source['path']}\n\n"
            f"Role: {source['role']}\n"
            f"Availability: {source['availability']}\n"
            f"Size: {source['size_bytes']} bytes · Transport: {source['transport']}\n"
            f"Declared: {'yes' if source['declared_context'] else 'no'}\n\n"
            f"Digest (SHA-256): {source['digest'] or 'unavailable'}\n\n"
            f"mtime (Unix ns): {modified if modified is not None else 'unavailable'}\n\n"
            f"Method revision: {self.context['method_revision']}\n"
            f"Method digest: {self.context['method_digest']}\n\n"
            f"{self.context['limits']}"
        )

    def _inspect_context_source(self) -> None:
        listing = self.query_one("#context-list", OptionList)
        if listing.highlighted is None:
            return
        key = listing.get_option_at_index(listing.highlighted).id
        if key is None:
            return
        self._show_context_source(int(key))
        self.context_detail_open = True
        self._set_context_layout()
        scroll = self.query_one("#context-scroll", VerticalScroll)
        scroll.scroll_home(animate=False)
        scroll.focus()

    def _render_focus_options(self) -> None:
        kind = self.focus_kind
        scope = self.query_one("#focus-scope", Static)
        detail = self.query_one("#focus-detail", Static)
        hint = self.query_one("#focus-hint", Static)
        listing = self.query_one("#focus-list", OptionList)
        listing.clear_options()
        listing.remove_class("hidden")
        options: list[tuple[str, str, str]] = []
        if kind == "commands":
            query = self.query_one("#focus-filter", Input).value.lower().strip()
            options = [
                item for item in COMMANDS if query in item[1].lower() or query in item[0]
            ]
            scope.update("Type to filter; Enter opens one explicit action")
            hint.update("↑↓ choose   Enter open   Esc return")
        elif kind == "providers":
            options = [
                ("claude", "Claude", "Open the native Claude CLI for this exact session"),
                ("codex", "Codex", "Open the native Codex CLI for this exact session"),
            ]
            try:
                scope.update(self._budget_ledger(self._current_budget()))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                scope.update(
                    f"Counterfoil prompt unavailable: {exc}\nProvider context: unknown"
                )
            hint.update("Enter launch   Esc return")
        elif kind == "work":
            selected = (
                self.store.for_launch(self.session_id).get("work_ref")
                if self.session_id
                else None
            )
            options = [
                (
                    row["work_ref"],
                    f"{'●' if row['work_ref'] == selected else '○'} {row['title']}",
                    f"{row['work_ref']} · owner {row['owner']} · lane {row['lane']}",
                )
                for row in self.work_rows
            ]
            scope.update("Highlight inspects; Enter explicitly selects for the next launch")
            hint.update("↑↓ inspect   Enter select   Esc return")
        elif kind == "project" and self.coordination_id:
            coordination = read_multi_session(self.store, self.coordination_id)
            options = [
                (
                    member["session_id"],
                    (
                        f"{'●' if member['session_id'] == self.session_id else '○'} "
                        f"{Path(member['project']).name}"
                    ),
                    f"{member['project']} · child {member['session_id']}",
                )
                for member in coordination["members"]
            ]
            scope.update("Each child keeps its own method, work, evidence and assignment")
            hint.update("Enter switch exact child   Esc return")
        elif kind == "evidence":
            listing.add_class("hidden")
            scope.update("Saved local assessment for the selected work")
            detail.update(self._evidence_text())
            hint.update("Esc return   / actions")
        elif kind == "answer":
            listing.add_class("hidden")
            scope.update("Bounded AI proposal; no action follows automatically")
            detail.update(
                self._format_answer(self.guide_answer)
                if self.guide_answer
                else "No AI answer available."
            )
            hint.update("Esc return")
        elif kind == "help":
            listing.add_class("hidden")
            session = self.store.for_launch(self.session_id) if self.session_id else None
            exact = f"{session['project']}\n{self.session_id}" if session else "No session open"
            scope.update(exact)
            detail.update(
                "Sessions: Enter resume · n new · b bootstrap · m multi\n"
                "Home: / actions · Ctrl+N new · /context · Ctrl+P provider\n"
                "Work: highlight inspects; Enter assigns the next launch\n"
                "Esc returns one level. AI suggestions never run actions."
            )
            hint.update("Esc return")
        self._focus_options = options
        for key, label, _description in options:
            listing.add_option(Option(Text(label), id=key))
        if options:
            listing.highlighted = 0
            detail.update(options[0][2])
        elif kind in {"commands", "work", "project", "providers"}:
            detail.update("No matching items.")

    def _evidence_text(self) -> str:
        if self.session_id is None:
            return "No session open."
        session = self.store.for_launch(self.session_id)
        ref = session.get("work_ref")
        if not ref:
            return "No work selected for the next launch. Choose work first."
        try:
            history = assessment.assessment_history(
                self.store.project_ref_for_session(self.session_id) or Path(session["project"]),
                ref,
            )
            if not history:
                return f"{ref}\nNo saved assessment. Run Check explicitly from / actions."
            latest = history[0]
            review = latest.get("review") or {}
            reasons = "\n".join(latest.get("stale_reasons", [])[:3])
            findings = latest.get("findings", [])
            priority = {"error": 0, "warning": 1, "question": 2, "info": 3}
            prominent = sorted(
                findings,
                key=lambda item: priority.get(str(item.get("severity")), 4),
            )
            sample = "\n".join(
                f"{item.get('severity', 'finding')}: "
                f"{shorten(str(item.get('message', 'No detail')), width=88, placeholder='…')}"
                for item in prominent[:3]
            )
            remaining = len(findings) - 3
            return (
                f"{ref}\nAssessment {latest['id']} · {latest['created_at']}\n"
                f"Digest {latest['digest']}\n"
                f"Freshness {'stale' if latest['stale'] else 'current'} · "
                f"review {review.get('verdict', 'none')} · {len(findings)} finding(s)"
                + (f"\n{reasons}" if reasons else "")
                + (f"\n{sample}" if sample else "\nNo structural findings")
                + (f"\n{remaining} more finding(s)" if remaining > 0 else "")
                + "\nLocal checks do not prove source truth or external delivery."
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return f"Evidence unavailable: {exc}"

    def on_key(self, event: Key) -> None:
        focused = self.focused
        if isinstance(focused, (Input, Select)):
            return
        key = event.key
        if self.view == "workspace":
            if key == "r":
                self.action_launcher()
            elif key == "n":
                self._workspace_new()
            elif key == "c":
                self._workspace_custom()
            elif key == "p":
                self._workspace_create_project()
            elif key == "f":
                self._refresh_workspace(invalidate_plan=True)
            elif key == "question_mark":
                self.query_one("#workspace-notice", Static).update(
                    "n default managed · c saved/ad hoc custom · r exact Resume · p create"
                )
            elif key == "q":
                self.exit()
            else:
                return
        elif self.view == "launcher":
            if key == "n":
                self.action_new_session()
            elif key == "b":
                self._show_bootstrap()
            elif key == "m":
                self._show_create("multi")
            elif key == "s":
                self.action_setup()
            elif key == "q":
                self.exit()
            elif key == "/":
                field = self.query_one("#launcher-filter", Input)
                field.remove_class("hidden")
                field.focus()
            elif key == "question_mark":
                self._open_focus("help", return_to="launcher")
            else:
                return
        elif self.view == "create":
            if key == "a":
                self._add_project_path()
            elif key == "space":
                index = self.query_one("#create-projects", OptionList).highlighted
                if index is not None:
                    self._toggle_project(index)
            else:
                return
        elif self.view == "context":
            if key == "r":
                self._refresh_context()
            elif key == "/":
                self.context_detail_open = False
                self._set_context_layout()
                self.query_one("#context-filter", Input).focus()
            else:
                return
        elif self.view == "setup":
            if key == "a":
                self._confirm_setup()
            elif key == "g" and not self.setup_busy:
                self._setup_provider_choices()
            else:
                return
        elif self.view == "focus":
            if key == "/":
                self._open_focus("commands")
            elif key == "question_mark":
                self._open_focus("help")
            else:
                return
        elif self.view == "runtime":
            if key == "m" and self.runtime_state and self.runtime_state.panel == "runtime":
                self._preview_runtime_migration()
            elif key == "a" and self.runtime_confirmation is not None:
                self._confirm_runtime_migration()
            elif key == "/":
                self.query_one("#runtime-input", Input).focus()
            else:
                return
        else:
            return
        event.prevent_default()
        event.stop()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        key = event.option.id
        if key is None:
            return
        if event.option_list.id == "workspace-picker-list":
            try:
                if key not in self.workspace_picker_rows:
                    raise ValueError("picker-row-stale")
                self._workspace_target()
                if self.view == "workspace-pick-work":
                    self.workspace_selection = select_work(self.workspace_selection, key)
                    self.workspace_plan = None
                    self._open_workspace_picker("provider")
                elif self.view == "workspace-pick-provider":
                    self.workspace_selection = select_provider(self.workspace_selection, key)
                    self.workspace_plan = None
                    self._show("workspace")
                    self._preview_workspace_plan()
                    self.query_one("#workspace-list", OptionList).focus()
            except (OSError, ValueError, KeyError, TypeError):
                self.workspace_plan = None
                self.workspace_selection = WorkspaceSelection()
                self._show("workspace")
                self._refresh_workspace()
                self.query_one("#workspace-notice", Static).update(
                    "selection-stale: refresh project and choose again"
                )
                self.query_one("#workspace-list", OptionList).focus()
        elif event.option_list.id == "session-list":
            self._open_choice(key)
        elif event.option_list.id == "create-projects":
            self._toggle_project(int(key))
            if self.form_kind == "single":
                self.query_one("#create-purpose", Input).focus()
        elif event.option_list.id == "focus-list":
            self._choose_focus(key)
        elif event.option_list.id == "context-list":
            self._inspect_context_source()
        elif event.option_list.id == "setup-list":
            if self.setup_choosing:
                self._generate_setup(key)
            else:
                self._show_setup_detail(key, inspect=True)
        elif event.option_list.id == "runtime-list":
            if key == "__more__" and self.runtime_state and self.runtime_state.page:
                self._runtime_page(
                    self.runtime_state.panel, cursor=self.runtime_state.page.next_cursor
                )
            else:
                self._focus_runtime_entity(key)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        key = event.option.id
        if event.option_list.id == "workspace-list" and key is not None:
            self._select_workspace_row(key)
        elif event.option_list.id == "session-list":
            choice = next((item for item in self.visible_choices if item.id == key), None)
            if choice:
                self._show_choice_detail(choice)
        elif event.option_list.id == "focus-list":
            item = next((item for item in self._focus_options if item[0] == key), None)
            if item:
                self.query_one("#focus-detail", Static).update(item[2])
                if self.focus_kind == "work":
                    self.focus_work_ref = item[0]
        elif event.option_list.id == "context-list" and key is not None:
            self._show_context_source(int(key))
        elif (
            event.option_list.id == "setup-list" and key is not None and not self.setup_choosing
        ):
            self._show_setup_detail(key)

    def on_input_changed(self, event: Input.Changed) -> None:
        if (
            self.view == "workspace-project-create"
            and event.input.id
            in {
                "workspace-project-id",
                "workspace-project-slug",
                "workspace-project-name",
                "workspace-project-scope",
            }
            and self.workspace_project_plan is not None
        ):
            self.workspace_project_plan = None
            self.query_one("#workspace-project-preview", Static).update(
                "Project inputs changed. Preview again."
            )
            self.query_one("#workspace-project-confirm", Input).value = ""
        elif event.input.id == "launcher-filter" and self.view == "launcher":
            self._render_launcher_choices()
        elif event.input.id == "context-filter" and self.view == "context":
            self._render_context_sources()
        elif event.input.id == "ask" and self.view == "home" and event.value in {"/", "?"}:
            event.input.value = ""
            self._open_focus("commands" if event.value == "/" else "help")
        elif (
            event.input.id == "focus-filter"
            and self.view == "focus"
            and self.focus_kind == "commands"
        ):
            self._render_focus_options()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id and event.input.id.startswith("workspace-custom-"):
            self._accept_workspace_custom()
        elif event.input.id == "workspace-project-confirm":
            self._apply_workspace_project(event.value)
        elif event.input.id and event.input.id.startswith("workspace-project-"):
            self._preview_workspace_project()
        elif event.input.id == "launcher-filter":
            listing = self.query_one("#session-list", OptionList)
            if listing.highlighted is not None:
                option = listing.get_option_at_index(listing.highlighted)
                if option.id:
                    self._open_choice(option.id)
        elif event.input.id == "create-path":
            self._accept_project_path()
        elif event.input.id == "create-purpose":
            self._create()
        elif event.input.id == "bootstrap-parent":
            self.query_one("#bootstrap-name", Input).focus()
        elif event.input.id == "bootstrap-name":
            self._bootstrap()
        elif event.input.id == "context-filter":
            self._inspect_context_source()
        elif event.input.id == "setup-confirm":
            self._apply_setup_confirmed(event.value)
        elif event.input.id == "runtime-confirm":
            self._apply_runtime_migration_confirmed(event.value)
        elif event.input.id == "runtime-input":
            value = event.value.strip()
            event.input.value = ""
            if value.startswith("/"):
                command = value[1:].strip().lower()
                if command in {"runtime", "entity", "messages", "why"}:
                    self._open_runtime_panel(command)
                else:
                    self.runtime_state = replace(
                        self.runtime_state,
                        notice="Unknown runtime command; ordinary work was not sent.",
                    )
                    self._render_runtime_workbench()
            elif value and self.runtime_state is not None:
                self.runtime_state = replace(
                    self.runtime_state,
                    notice=(
                        "Work remains local and prepared. Open the supplied subscription "
                        "launcher explicitly; provider activity is unobserved."
                    ),
                    transport_phase="prepared",
                )
                self._render_runtime_workbench()
        elif event.input.id == "ask":
            question = event.value.strip()
            event.input.value = ""
            if question.startswith("/"):
                command = question[1:].strip().lower()
                if command in {item[0] for item in COMMANDS}:
                    self._choose_focus_command(command)
                else:
                    self._open_focus("commands")
            elif question:
                self._answer(question)
        elif event.input.id == "focus-filter":
            if self._focus_options:
                self._choose_focus(self._focus_options[0][0])
        elif event.input.id == "review-rationale":
            self._save_review()

    def _choose_focus(self, key: str) -> None:
        if self.focus_kind == "commands":
            actions = {
                "new": self.action_new_session,
                "context": self.action_context,
                "setup": self.action_setup,
                "runtime": lambda: self._open_runtime_panel("runtime"),
                "entity": lambda: self._open_runtime_panel("entity"),
                "messages": lambda: self._open_runtime_panel("messages"),
                "why": lambda: self._open_runtime_panel("why"),
                "work": lambda: self._open_focus("work"),
                "check": self.action_check_work,
                "review": self.action_review,
                "handoff": self.action_handoff,
                "evidence": self.action_evidence,
                "answer": lambda: self._open_focus("answer"),
                "project": self.action_switch_project,
                "claude": lambda: self._launch_provider("claude"),
                "codex": lambda: self._launch_provider("codex"),
                "sessions": self.action_launcher,
                "refresh": self.action_refresh,
            }
            self._show("home")
            actions[key]()
            if self.view == "home":
                self.query_one("#ask", Input).focus()
        elif self.focus_kind == "providers":
            self._show("home")
            self._launch_provider(key)
            self.query_one("#ask", Input).focus()
        elif self.focus_kind == "work":
            self.focus_work_ref = key
            self.action_select_work()
        elif self.focus_kind == "project":
            if self.coordination_id:
                try:
                    switch_multi_project(self.store, self.coordination_id, key)
                    self.session_id = key
                    self.review_target = None
                    self._open_home()
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    self.query_one("#focus-detail", Static).update(
                        f"Project switch refused: {exc}"
                    )

    def _answer(self, question: str) -> None:
        if question.startswith("/"):
            command = question[1:].strip().lower()
            options = {item[0] for item in COMMANDS}
            if command in options:
                self._choose_focus_command(command)
            else:
                self._open_focus("commands")
            return
        if self.session_id is None:
            return
        self.query_one("#home-ai", Static).update(
            "Counterfoil  Reading this session's bounded local context…"
        )
        self.run_worker(
            self._ask_async(self.session_id, question), group="guide", exclusive=True
        )

    def _choose_focus_command(self, command: str) -> None:
        self.focus_kind = "commands"
        self._choose_focus(command)

    async def _ask_async(self, session_id: str, question: str) -> None:
        try:
            # Cancellation holds the single-job lock until the owned process is
            # terminated and reaped. A replacement never overlaps old guide work.
            async with self._guide_lock:
                cancellation = threading.Event()
                job = asyncio.create_task(
                    asyncio.to_thread(
                        ask_guide,
                        self.store,
                        session_id,
                        question,
                        cancel_event=cancellation,
                    )
                )
                try:
                    answer = await asyncio.shield(job)
                except asyncio.CancelledError:
                    cancellation.set()
                    # Repeated cancellation must not release ownership early.
                    while not job.done():
                        try:
                            await asyncio.shield(job)
                        except asyncio.CancelledError:
                            continue
                        except (OSError, ValueError, KeyError, TypeError):
                            break
                    if job.done() and not job.cancelled():
                        job.exception()
                    raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if self.session_id == session_id:
                self.query_one("#home-ai", Static).update(
                    f"Counterfoil  Guide unavailable: {exc}"
                )
                self.query_one("#home-next", Static).update(
                    "Suggested   Use / actions or Ctrl+P"
                )
            return
        if self.session_id == session_id:
            self.guide_answer = answer
            self.guide_session_id = session_id
            citations = " ".join(f"[{item}]" for item in answer.citations)
            self.query_one("#home-ai", Static).update(
                f"Counterfoil  {shorten(answer.summary, width=125, placeholder='…')}\n"
                f"Sources  {citations or 'none cited'}"
            )
            proposal = answer.next_action + " · " + answer.reason
            self.query_one("#home-next", Static).update(
                f"Suggested   {shorten(proposal, width=90, placeholder='…')}"
            )
            unknown = answer.unknowns[0] if answer.unknowns else "No further limits supplied"
            self.query_one("#home-unknown", Static).update(
                f"Limits   {shorten(unknown, width=110, placeholder='…')}"
            )

    @staticmethod
    def _format_answer(answer: GuideAnswer) -> str:
        return (
            f"Provider {answer.provider} · citations {', '.join(answer.citations)}\n\n"
            f"{answer.summary}\n\nNext: {answer.next_action} · {answer.reason}\n\n"
            "Unknown:\n"
            + "\n".join(f"• {item}" for item in answer.unknowns)
            + "\n\nAI proposals never execute a Counterfoil action."
        )

    def action_tab(self) -> None:
        if self.view == "launcher":
            if self.entry_project:
                self.only_current = not self.only_current
                self._refresh_launcher()
                self.query_one("#session-list", OptionList).focus()
        elif self.view == "home":
            self._open_focus("work")
        elif self.view == "context":
            if self.context_detail_open:
                self.query_one("#context-scroll").focus()
            else:
                target = (
                    "#context-list"
                    if self.focused.id == "context-filter"
                    else "#context-filter"
                )
                self.query_one(target).focus()
        elif self.view == "focus":
            if self.focus_kind == "commands":
                target = "#focus-list" if self.focused.id == "focus-filter" else "#focus-filter"
                self.query_one(target).focus()
        elif self.view == "runtime":
            listing = self.query_one("#runtime-list", OptionList)
            if not listing.has_class("hidden") and self.focused.id == "runtime-input":
                listing.focus()
            else:
                self.query_one("#runtime-input", Input).focus()
        else:
            self.screen.focus_next()

    def action_back(self) -> None:
        if self.view.startswith("workspace-pick-") or self.view in {
            "workspace-custom",
            "workspace-project-create",
        }:
            self._show("workspace")
            self.query_one("#workspace-list", OptionList).focus()
        elif self.view == "launcher" and not self.query_one("#launcher-filter").has_class(
            "hidden"
        ):
            field = self.query_one("#launcher-filter", Input)
            field.value = ""
            field.add_class("hidden")
            self.query_one("#session-list", OptionList).focus()
        elif self.view == "launcher":
            self._show("workspace")
            self.query_one("#workspace-list", OptionList).focus()
        elif self.view == "focus":
            if self.focus_return == "launcher":
                self._show("launcher")
                self.query_one("#session-list", OptionList).focus()
            else:
                self._show("home")
                self.query_one("#ask", Input).focus()
        elif self.view == "setup":
            if self.setup_applying:
                return
            confirmation = self.query_one("#setup-confirm", Input)
            if not confirmation.has_class("hidden"):
                confirmation.add_class("hidden")
                self.query_one(
                    "#setup-scroll" if self.setup_detail_open else "#setup-list"
                ).focus()
            elif self.setup_detail_open:
                self.setup_detail_open = False
                self._set_setup_layout()
                self.query_one("#setup-list").focus()
            else:
                self._show(self.setup_return)
                self.query_one(
                    "#session-list" if self.setup_return == "launcher" else "#ask"
                ).focus()
        elif self.view == "context":
            if self.context_detail_open:
                self.context_detail_open = False
                self._set_context_layout()
                self.query_one("#context-list", OptionList).focus()
            else:
                self._show("home")
                self.query_one("#ask", Input).focus()
        elif self.view == "runtime":
            confirmation = self.query_one("#runtime-confirm", Input)
            if not confirmation.has_class("hidden"):
                confirmation.add_class("hidden")
                self.query_one("#runtime-input", Input).focus()
            elif self.runtime_state and self.runtime_state.panel != "conversation":
                self._open_runtime_panel("conversation")
                self.query_one("#runtime-input", Input).focus()
        elif self.view in {"create", "home", "bootstrap"}:
            self.action_launcher()
        elif self.view == "review":
            self.review_target = None
            self._show("home")
            self.query_one("#ask", Input).focus()

    def action_launcher(self) -> None:
        self._show("launcher")
        self._refresh_launcher()
        self.query_one("#session-list", OptionList).focus()

    def action_refresh(self) -> None:
        if self.view == "workspace":
            self._refresh_workspace(invalidate_plan=True)
        elif self.session_id is None or self.view == "launcher":
            self._refresh_launcher()
        else:
            self._refresh_home()
            self._notice("Refreshed exact project state")

    def action_providers(self) -> None:
        if self.view == "home":
            self._open_focus("providers")

    def action_select_work(self) -> None:
        if self.session_id is None:
            return
        if self.view != "focus" or self.focus_kind != "work":
            self._open_focus("work")
            return
        if self.focus_work_ref is None:
            self.query_one("#focus-detail", Static).update("Choose exact work first")
            return
        self.store.select_work(self.session_id, self.focus_work_ref)
        self._show("home")
        self._refresh_home()
        self._notice(f"Selected {self.focus_work_ref} for the next launch")
        self.query_one("#ask", Input).focus()

    def action_check_work(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        ref = session.get("work_ref")
        if not ref:
            self._notice("Select work explicitly before checking")
            return
        try:
            result = assessment.assess(
                self.store.project_ref_for_session(self.session_id) or Path(session["project"]),
                ref,
                sources=selected_sources(
                    session,
                    ref,
                    project_ref=self.store.project_ref_for_session(self.session_id),
                ),
                persist=True,
            )
            self._refresh_home()
            self._notice(
                f"Saved assessment {result['id']} · {len(result['findings'])} finding(s)"
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Check refused: {exc}")

    def action_handoff(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        ref = session.get("work_ref")
        if not ref:
            self._notice("Select work explicitly before previewing a handoff")
            return
        try:
            project = self.store.project_ref_for_session(self.session_id)
            if project is not None and project.kind == "internal":
                raise ValueError("Internal handoff requires a project-scoped handoff service")
            result = preview_handoff(project or Path(session["project"]), ref, 256_000)
            self._notice(
                f"Handoff {'ready' if result.get('ready') else 'blocked'}: "
                + str(result.get("reason", "Review and freshness requirements checked"))
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Handoff preview refused: {exc}")

    def action_evidence(self) -> None:
        if self.session_id:
            self._open_focus("evidence")

    def action_review(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        ref = session.get("work_ref")
        if not ref:
            self._notice("Select work explicitly before reviewing")
            return
        try:
            history = assessment.assessment_history(
                self.store.project_ref_for_session(self.session_id) or Path(session["project"]),
                ref,
            )
            if not history:
                raise ValueError("No saved assessment; run Check first")
            latest = history[0]
            if latest["stale"] or latest.get("review") is not None:
                raise ValueError("Latest assessment is stale or already reviewed; run Check")
            self.review_target = (latest["id"], latest["digest"])
            self.query_one("#review-target", Static).update(
                f"{ref}\nassessment {latest['id']} · exact digest {latest['digest']}"
            )
            self.query_one("#review-notice", Static).update("")
            self._show("review")
            self.query_one("#review-verdict", Select).focus()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Review unavailable: {exc}")

    def _save_review(self) -> None:
        if self.session_id is None or self.review_target is None:
            return
        assessment_id, digest = self.review_target
        verdict = self.query_one("#review-verdict", Select).value
        reviewer = self.query_one("#reviewer", Input).value
        rationale = self.query_one("#review-rationale", Input).value
        try:
            if not isinstance(verdict, str):
                raise ValueError("Choose a verdict")
            session = self.store.for_launch(self.session_id)
            project = self.store.project_ref_for_session(self.session_id) or Path(
                session["project"]
            )
            result = assessment.review_assessment(
                project, assessment_id, verdict, reviewer, rationale, expected_digest=digest
            )
            self.review_target = None
            self._show("home")
            self._refresh_home()
            self._notice(f"Saved review {result['id']} · {verdict}")
            self.query_one("#ask", Input).focus()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Review refused: {exc}")

    def action_switch_project(self) -> None:
        if self.coordination_id:
            self._open_focus("project")
        else:
            self._notice("This is a single-project session")

    def _launch_provider(self, provider: str) -> None:
        if self.session_id is None:
            return
        try:
            with self.suspend():
                code = launch(self.store, self.session_id, provider)
            self._refresh_home()
            self._notice(f"{provider} exited with code {code}; Counterfoil restored")
        except (OSError, ValueError, RuntimeError) as exc:
            self._notice(f"Provider launch refused: {exc}")


def run_tui(
    store: Store,
    project: Path | None = None,
    *,
    invocation_id: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Run the terminal UI; the caller chooses the plain fallback first.

    ``environment`` is the launch environment the CLI edge passes in; ``None`` is an empty
    mapping (nothing is named), so positional callers need not pass one. A
    ``COUNTERFOIL_SESSION_ID`` in it binds the start (a refusal raises before the app
    renders); the runtime path chosen by ``invocation_id`` ignores it.
    """
    if invocation_id is None:
        CounterfoilTui(store, project, environment=environment).run()
    else:
        if project is None:
            raise ValueError("Runtime TUI requires an exact selected project")
        from .runtime_tui_adapter import runtime_tui_entry

        state, services = runtime_tui_entry(project, invocation_id)
        CounterfoilTui(store, project, runtime_state=state, runtime_services=services).run()
    return 0
