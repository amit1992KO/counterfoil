"""Project-scoped terminal launcher and workbench.

The TUI presents existing Astra state. Domain writes continue through the same
store, assessment and handoff functions as the CLI.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Header, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from . import assessment
from .guide import GuideAnswer, ask_guide
from .handoff import preview_handoff
from .launch import launch
from .review_cli import selected_sources
from .store import Store
from .tui_state import (
    SessionChoice,
    create_multi_session,
    new_single_session,
    read_multi_session,
    session_choices,
    switch_multi_project,
)


class AstraTui(App[None]):
    """One-session-at-a-time TUI, including explicit coordination switching."""

    CSS = """
    Screen { background: #edf2f5; color: #1d3042; }
    Header { background: #233b4d; color: white; }
    Footer { background: #233b4d; color: white; }
    #launcher, #workbench { padding: 1 2; height: 1fr; }
    .hidden { display: none; }
    .title { text-style: bold; height: 2; color: #245cd4; }
    .scope { height: auto; color: #455f70; margin-bottom: 1; }
    .controls { height: auto; margin-bottom: 1; }
    .controls Button { margin-right: 1; }
    #session-list { height: 1fr; border: round #bacbd7; }
    #session-detail { height: 4; padding: 1; background: #ffffff; }
    #new-form { border: round #a9c1d1; padding: 1; height: auto; }
    #new-form Input { margin-bottom: 1; }
    #work-body { height: 1fr; }
    #work-list { width: 34%; min-width: 22; border: round #bacbd7; }
    #work-side { width: 1fr; padding-left: 1; }
    #work-detail { height: auto; min-height: 8; padding: 1; background: #ffffff; }
    #evidence { height: 1fr; padding: 1; margin-top: 1; background: #ffffff; }
    #ask { margin-top: 1; }
    #notice { height: auto; min-height: 2; color: #8c5b16; }
    #project-switch { width: 1fr; max-width: 78; }
    #review-form { border: round #a9c1d1; padding: 1; height: auto; }
    #review-form Input { margin-bottom: 1; }
    """

    BINDINGS = [
        Binding("q", "detach", "Detach"),
        Binding("escape", "launcher", "Sessions"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "select_work", "Select work"),
        Binding("c", "check_work", "Check"),
        Binding("h", "handoff", "Handoff"),
        Binding("v", "review", "Review"),
        Binding("e", "evidence", "Evidence"),
        Binding("m", "switch_project", "Project"),
        Binding("ctrl+p", "commands", "Commands"),
    ]

    def __init__(self, store: Store, project: Path | None = None) -> None:
        super().__init__()
        self.store = store
        self.entry_project = project.resolve() if project else None
        self.only_current = self.entry_project is not None
        self.choices: list[SessionChoice] = []
        self.work_rows: list[dict] = []
        self.session_id: str | None = None
        self.coordination_id: str | None = None
        self.form_kind: str | None = None
        self.showing_evidence = False
        self.review_target: tuple[str, str] | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Vertical(id="launcher"):
            yield Static("Choose or create a session", classes="title")
            yield Static(id="launcher-scope", classes="scope")
            with Horizontal(classes="controls"):
                yield Button("This project", id="this-project")
                yield Button("All projects", id="all-projects")
                yield Button("New single", id="new-single", variant="primary")
                yield Button("New multi", id="new-multi")
            yield OptionList(id="session-list")
            yield Static(
                "Select a saved session; no provider starts automatically.", id="session-detail"
            )
            with Vertical(id="new-form", classes="hidden"):
                yield Static("Create a fresh session", id="form-title", classes="title")
                yield Input(placeholder="Purpose (optional)", id="new-purpose")
                yield Input(placeholder="Exact project path", id="new-projects")
                with Horizontal(classes="controls"):
                    yield Button("Create", id="create-session", variant="primary")
                    yield Button("Cancel", id="cancel-create")
        with Vertical(id="workbench", classes="hidden"):
            yield Static(id="work-title", classes="title")
            yield Static(id="work-scope", classes="scope")
            yield Select([], prompt="Active project", id="project-switch", classes="hidden")
            with Horizontal(id="work-body"):
                yield OptionList(id="work-list")
                with Vertical(id="work-side"):
                    yield Static(id="work-detail")
                    yield Static(id="evidence")
            yield Input(placeholder="Ask Astra a question or type / for commands", id="ask")
            with Vertical(id="review-form", classes="hidden"):
                yield Static(id="review-target")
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
                yield Input(placeholder="Rationale", id="review-rationale")
                with Horizontal(classes="controls"):
                    yield Button("Save review", id="save-review", variant="primary")
                    yield Button("Cancel", id="cancel-review")
            with Horizontal(classes="controls"):
                yield Button("Select work", id="select-work")
                yield Button("Check", id="check-work")
                yield Button("Review", id="review")
                yield Button("Handoff preview", id="handoff")
                yield Button("Claude", id="launch-claude")
                yield Button("Codex", id="launch-codex")
                yield Button("Sessions", id="back-sessions")
            yield Static(id="notice")
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_launcher()
        self._set_layout()

    def on_resize(self) -> None:
        self._set_layout()

    def _set_layout(self) -> None:
        narrow = self.size.width < 80
        body = self.query_one("#work-body", Horizontal)
        body.styles.layout = "vertical" if narrow else "horizontal"
        work_list = self.query_one("#work-list", OptionList)
        work_list.styles.width = "100%" if narrow else "34%"
        work_list.styles.height = 8 if narrow else "1fr"
        self.query_one("#evidence").display = self.showing_evidence or not narrow

    def _notice(self, message: str) -> None:
        self.query_one("#notice", Static).update(message)
        self.notify(message, timeout=5)

    def _refresh_launcher(self) -> None:
        self.choices = session_choices(
            self.store, self.entry_project if self.only_current else None
        )
        scope = (
            f"This project · {self.entry_project}"
            if self.only_current and self.entry_project
            else "All saved projects · choose an exact session or create a fresh one"
        )
        self.query_one("#launcher-scope", Static).update(scope)
        listing = self.query_one("#session-list", OptionList)
        listing.clear_options()
        for choice in self.choices:
            label = choice.purpose or "Untitled session"
            suffix = (
                f" · {choice.member_count} projects"
                if choice.kind == "multi-project"
                else f" · {Path(choice.project).name}"
            )
            listing.add_option(Option(f"{label}{suffix}   [{choice.id}]", id=choice.id))
        if self.choices:
            listing.highlighted = 0
        if not self.choices:
            self.query_one("#session-detail", Static).update(
                "No saved sessions in this scope. Create one to begin."
            )

    def _show_form(self, kind: str) -> None:
        self.form_kind = kind
        self.query_one("#new-form").remove_class("hidden")
        self.query_one("#form-title", Static).update(
            "New single-project session"
            if kind == "single"
            else "New multi-project coordination session"
        )
        projects = self.query_one("#new-projects", Input)
        projects.placeholder = (
            "Exact project path"
            if kind == "single"
            else "Two or more exact project paths separated by ;"
        )
        projects.value = (
            str(self.entry_project) if kind == "single" and self.entry_project else ""
        )
        self.query_one("#new-purpose", Input).focus()

    def _create(self) -> None:
        purpose = self.query_one("#new-purpose", Input).value.strip()
        paths = [
            Path(value.strip()).expanduser()
            for value in self.query_one("#new-projects", Input).value.split(";")
            if value.strip()
        ]
        try:
            if self.form_kind == "single":
                if len(paths) != 1:
                    raise ValueError("Enter exactly one adopted project path")
                session = new_single_session(self.store, paths[0], purpose)
                self.coordination_id = None
                self.session_id = session["id"]
            elif self.form_kind == "multi":
                coordination = create_multi_session(self.store, paths, purpose)
                self.coordination_id = coordination["id"]
                self.session_id = coordination["active_session_id"]
            else:
                raise ValueError("Choose a session type first")
            self.query_one("#new-form").add_class("hidden")
            self._open_workbench()
        except (OSError, ValueError, KeyError) as exc:
            self.query_one("#session-detail", Static).update(
                f"Cannot create session: {exc}. Adopt a project first with astra init PATH."
            )

    def _open_choice(self, choice_id: str) -> None:
        choice = next((item for item in self.choices if item.id == choice_id), None)
        if choice is None:
            return
        try:
            if choice.kind == "multi-project":
                coordination = read_multi_session(self.store, choice.id)
                self.coordination_id = choice.id
                self.session_id = coordination["active_session_id"]
            else:
                self.coordination_id = None
                self.session_id = choice.id
            self._open_workbench()
        except (OSError, ValueError, KeyError) as exc:
            self.query_one("#session-detail", Static).update(f"Cannot open session: {exc}")

    def _open_workbench(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        self.query_one("#launcher").add_class("hidden")
        self.query_one("#workbench").remove_class("hidden")
        self.query_one("#work-title", Static).update(
            f"Astra · {session.get('purpose') or 'Untitled session'}"
        )
        self._refresh_workbench()
        self._answer("Orient me: current scope, evidence, limits, and next useful action.")
        self.query_one("#ask", Input).focus()

    def _refresh_workbench(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        project = Path(session["project"])
        self.query_one("#work-scope", Static).update(
            f"Project: {project}  ·  Session: {self.session_id}  ·  "
            f"Method r{session['method_revision']}  ·  "
            f"Next launch: {session.get('work_ref') or 'no work selected'}"
        )
        selector = self.query_one("#project-switch", Select)
        if self.coordination_id:
            coordination = read_multi_session(self.store, self.coordination_id)
            selector.set_options(
                [
                    (Path(member["project"]).name, member["session_id"])
                    for member in coordination["members"]
                ]
            )
            selector.value = self.session_id
            selector.remove_class("hidden")
        else:
            selector.add_class("hidden")
        try:
            listing = assessment.work_listing(project)
            self.work_rows = listing["works"]
            list_widget = self.query_one("#work-list", OptionList)
            list_widget.clear_options()
            for row in self.work_rows:
                marker = "●" if row["work_ref"] == session.get("work_ref") else " "
                list_widget.add_option(
                    Option(f"{marker} {row['title']}  [{row['work_ref']}]", id=row["work_ref"])
                )
            if self.work_rows:
                list_widget.highlighted = next(
                    (
                        index
                        for index, row in enumerate(self.work_rows)
                        if row["work_ref"] == session.get("work_ref")
                    ),
                    0,
                )
            self._update_work_detail(session.get("work_ref"))
            coverage = listing.get("coverage", {})
            omitted = coverage.get("omitted", [])
            if omitted:
                self._notice(f"Work observation is partial: {len(omitted)} omitted path(s)")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.work_rows = []
            self.query_one("#work-detail", Static).update(f"Work unavailable: {exc}")
            self.query_one("#evidence", Static).update("No evidence loaded.")

    def _highlighted_work(self) -> str | None:
        listing = self.query_one("#work-list", OptionList)
        index = listing.highlighted
        if index is None or not 0 <= index < len(self.work_rows):
            return None
        return self.work_rows[index]["work_ref"]

    def _update_work_detail(self, work_ref: str | None) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        project = Path(session["project"])
        row = next((item for item in self.work_rows if item["work_ref"] == work_ref), None)
        if row is None:
            self.query_one("#work-detail", Static).update(
                "Choose work to inspect. Highlighting does not change the next launch."
            )
            self.query_one("#evidence", Static).update("No work evidence selected.")
            return
        selected = row["work_ref"] == session.get("work_ref")
        self.query_one("#work-detail", Static).update(
            f"{row['title']}\n"
            f"Owner: {row['owner']} · Lane: {row['lane']}\n"
            f"Reference: {row['work_ref']}\n"
            f"Next launch assignment: {'selected' if selected else 'unchanged'}\n\n"
            "Ask Astra what changed, or inspect the evidence below."
        )
        try:
            history = assessment.assessment_history(project, row["work_ref"])
            if not history:
                summary = "No saved assessment. A check must be requested explicitly."
            else:
                latest = history[0]
                review = latest.get("review") or {}
                summary = (
                    f"Latest assessment: {latest['id']}\n"
                    f"Digest: {latest['digest'][:18]}…\n"
                    f"Freshness: {'stale' if latest['stale'] else 'current'}\n"
                    f"Review: {review.get('verdict', 'none')}\n"
                    f"Findings: {len(latest['findings'])}\n"
                    + "\n".join(latest.get("stale_reasons", [])[:3])
                )
            self.query_one("#evidence", Static).update(summary)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#evidence", Static).update(f"Evidence unavailable: {exc}")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "session-list":
            if event.option.id:
                self._open_choice(event.option.id)
        elif event.option_list.id == "work-list":
            self._update_work_detail(event.option.id)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "work-list":
            self._update_work_detail(event.option.id)
        elif event.option_list.id == "session-list":
            choice = next((item for item in self.choices if item.id == event.option.id), None)
            if choice:
                self.query_one("#session-detail", Static).update(
                    f"{choice.kind} · {choice.id}\n{choice.project}\n"
                    f"Purpose: {choice.purpose or 'none recorded'}"
                    f" · Created: {choice.created_at}"
                )

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "project-switch" or not self.coordination_id:
            return
        if not isinstance(event.value, str) or event.value == self.session_id:
            return
        try:
            switch_multi_project(self.store, self.coordination_id, event.value)
            self.session_id = event.value
            self.review_target = None
            self.query_one("#review-form").add_class("hidden")
            self._open_workbench()
        except (OSError, ValueError, KeyError) as exc:
            self._notice(f"Project switch refused: {exc}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        if button == "this-project":
            self.only_current = self.entry_project is not None
            self._refresh_launcher()
        elif button == "all-projects":
            self.only_current = False
            self._refresh_launcher()
        elif button == "new-single":
            self._show_form("single")
        elif button == "new-multi":
            self._show_form("multi")
        elif button == "create-session":
            self._create()
        elif button == "cancel-create":
            self.query_one("#new-form").add_class("hidden")
        elif button == "back-sessions":
            self.action_launcher()
        elif button == "select-work":
            self.action_select_work()
        elif button == "check-work":
            self.action_check_work()
        elif button == "handoff":
            self.action_handoff()
        elif button == "review":
            self.action_review()
        elif button == "save-review":
            self._save_review()
        elif button == "cancel-review":
            self.query_one("#review-form").add_class("hidden")
        elif button in {"launch-claude", "launch-codex"}:
            self._launch_provider(button.removeprefix("launch-"))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "new-projects":
            self._create()
        elif event.input.id == "ask":
            question = event.value.strip()
            event.input.value = ""
            if question:
                self._answer(question)

    def _answer(self, question: str) -> None:
        if question.startswith("/"):
            command = question[1:].strip().lower()
            actions = {
                "check": self.action_check_work,
                "select": self.action_select_work,
                "handoff": self.action_handoff,
                "review": self.action_review,
                "sessions": self.action_launcher,
                "evidence": self.action_evidence,
            }
            if command in actions:
                actions[command]()
            else:
                self._notice("Commands: /check /review /select /handoff /evidence /sessions")
            return
        if self.session_id is None:
            return
        self.query_one("#work-detail", Static).update("Asking the AI guide…")
        self.run_worker(
            self._ask_async(self.session_id, question), group="guide", exclusive=True
        )

    async def _ask_async(self, session_id: str, question: str) -> None:
        try:
            answer = await asyncio.to_thread(ask_guide, self.store, session_id, question)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.query_one("#work-detail", Static).update(f"AI guide unavailable: {exc}")
            return
        if self.session_id == session_id:
            self.query_one("#work-detail", Static).update(self._format_answer(answer))

    @staticmethod
    def _format_answer(answer: GuideAnswer) -> str:
        limits = "\n".join(f"• {item}" for item in answer.unknowns)
        return (
            f"AI guide · {answer.provider} · citations: {', '.join(answer.citations)}\n\n"
            f"{answer.summary}\n\n"
            f"Proposed: {answer.next_action} · {answer.reason}\n"
            + (f"\nStill unknown:\n{limits}" if limits else "")
            + "\n\nAI proposals never execute an Astra action."
        )

    def action_launcher(self) -> None:
        self.query_one("#workbench").add_class("hidden")
        self.query_one("#launcher").remove_class("hidden")
        self._refresh_launcher()

    def action_refresh(self) -> None:
        if self.query_one("#workbench").has_class("hidden"):
            self._refresh_launcher()
        else:
            self._refresh_workbench()

    def action_select_work(self) -> None:
        if self.session_id is None or not (ref := self._highlighted_work()):
            self._notice("Highlight an exact work item first")
            return
        self.store.select_work(self.session_id, ref)
        self._refresh_workbench()
        self._notice(f"Selected {ref} for the next provider launch")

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
                Path(session["project"]),
                ref,
                sources=selected_sources(session, ref),
                persist=True,
            )
            self._refresh_workbench()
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
            result = preview_handoff(Path(session["project"]), ref, 256_000)
            self._notice(
                f"Handoff {'ready' if result.get('ready') else 'blocked'}: "
                + str(result.get("reason", "Review and freshness requirements checked"))
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Handoff preview refused: {exc}")

    def action_evidence(self) -> None:
        self.showing_evidence = not self.showing_evidence
        panel = self.query_one("#evidence")
        panel.display = self.showing_evidence or self.size.width >= 80

    def action_review(self) -> None:
        if self.session_id is None:
            return
        session = self.store.for_launch(self.session_id)
        ref = session.get("work_ref")
        if not ref:
            self._notice("Select work explicitly before reviewing")
            return
        try:
            history = assessment.assessment_history(Path(session["project"]), ref)
            if not history:
                raise ValueError("No saved assessment; run Check first")
            latest = history[0]
            if latest["stale"] or latest.get("review") is not None:
                raise ValueError("Latest assessment is stale or already reviewed; run Check")
            self.review_target = (latest["id"], latest["digest"])
            self.query_one("#review-target", Static).update(
                f"Review {ref} · assessment {latest['id']} · exact digest {latest['digest']}"
            )
            self.query_one("#review-form").remove_class("hidden")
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
            project = Path(self.store.for_launch(self.session_id)["project"])
            result = assessment.review_assessment(
                project,
                assessment_id,
                verdict,
                reviewer,
                rationale,
                expected_digest=digest,
            )
            self.review_target = None
            self.query_one("#review-form").add_class("hidden")
            self._refresh_workbench()
            self._notice(f"Saved review {result['id']} · {verdict}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._notice(f"Review refused: {exc}")

    def action_switch_project(self) -> None:
        if self.coordination_id:
            self.query_one("#project-switch", Select).focus()
        else:
            self._notice("This is a single-project session")

    def action_commands(self) -> None:
        self.query_one("#ask", Input).focus()
        self._notice("Type /check, /review, /select, /handoff, /evidence, or a question")

    def _launch_provider(self, provider: str) -> None:
        if self.session_id is None:
            return
        try:
            with self.suspend():
                code = launch(self.store, self.session_id, provider)
            self._refresh_workbench()
            self._notice(f"{provider} exited with code {code}; Astra restored")
        except (OSError, ValueError, RuntimeError) as exc:
            self._notice(f"Provider launch refused: {exc}")

    def action_detach(self) -> None:
        self.exit()


def run_tui(store: Store, project: Path | None = None) -> int:
    """Run the full-screen TUI; caller chooses a plain fallback before import."""
    AstraTui(store, project).run()
    return 0
