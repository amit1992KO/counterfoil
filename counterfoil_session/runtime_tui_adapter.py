"""Explicit exact-invocation TUI composition over the shared runtime facade."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from .invocations import ProjectionReference
from .project import directory_identity, load_project, safe_path
from .project_scope import ProjectRef
from .replica import load_replica
from .runtime_contracts import RuntimeAddress
from .runtime_facade import (
    InvocationFocusRequest,
    MigrationApplyRequest,
    PageRequest,
    ProjectionLookupRequest,
    RuntimeFacade,
    open_project_runtime_facade,
)
from .tui_runtime import (
    ConversationItem,
    DisplayRow,
    FocusReceipt,
    ProjectionDisplay,
    ProjectionInputDisplay,
    ProjectionOmissionDisplay,
    RuntimeDisplay,
    RuntimeFocusResult,
    RuntimeMigrationPreview,
    RuntimePageResult,
    RuntimeViewState,
    StagedUseDisplay,
)


def _phase(state: str) -> str:
    if state == "terminal-launch-accepted":
        return "launcher-accepted"
    if state in {"suspended", "completed"}:
        return "suspended"
    if state in {"terminal-opening", "terminal-uncertain", "failed"}:
        return "failed"
    return "prepared"


def _display(value: dict[str, Any]) -> RuntimeDisplay:
    state = value["state"]
    return RuntimeDisplay(
        address=RuntimeAddress.from_dict(value["runtime"]),
        entity_id=value["entity_id"],
        label=value["entity_id"],
        kind=value["kind"],
        registration_state=state if state in {"active", "tombstoned"} else "incomplete",
        activation_state="unknown",  # A different process's cache is not observed.
        provider_state="unsupported",  # No native provider observation is composed.
        structural_revision=value["structural_revision"],
        tombstoned=value["tombstoned"],
    )


def _main_runtime_ref(project: Path) -> ProjectRef:
    """The adopted runtime boundary permits Git and non-Git main projects."""
    supplied = project.expanduser().absolute()
    directory_identity(supplied)
    canonical = supplied.resolve(strict=True)
    if canonical != supplied:
        raise ValueError("Runtime TUI requires an exact canonical project directory")
    manifest = load_project(canonical)
    replica = load_replica(canonical, expected_project_id=manifest["project_id"])
    return ProjectRef(
        canonical,
        manifest["project_id"],
        "main",
        None,
        safe_path(canonical, ".counterfoil/project.json"),
        safe_path(canonical, manifest["guide_file"]),
        (),
        replica.replica_id,
        safe_path(canonical, ".counterfoil/state"),
    )


class FacadeRuntimeTuiPort:
    """Keep one selected project and a saved invocation; reads grant no authority."""

    def __init__(self, project: ProjectRef, invocation_id: str) -> None:
        if project.kind != "main":
            raise ValueError("Runtime TUI requires the main project's migrated runtime")
        if _main_runtime_ref(project.repository) != project:
            raise ValueError("Runtime TUI project reference changed")
        self.project_ref = project
        self.invocation_id = invocation_id
        self._sequence = 0
        facade = open_project_runtime_facade(project.repository, mutation=False)
        self.auth = facade.auth
        if (self.auth.project_id, self.auth.replica_id) != (
            project.project_id,
            project.require_replica(),
        ):
            raise ValueError("Runtime TUI project replica identity changed")
        self._facade()

    def _facade(self, *, mutation: bool = False) -> RuntimeFacade:
        if _main_runtime_ref(self.project_ref.repository) != self.project_ref:
            raise ValueError("Runtime TUI project reference changed")
        facade = open_project_runtime_facade(self.project_ref.repository, mutation=mutation)
        if facade.auth != self.auth:
            raise ValueError("Runtime TUI project authority changed")
        # Both the durable invocation receipt and saved principal must agree.
        receipt = facade.invocation_status(self.invocation_id).as_dict()
        view = facade.reads.store.saved_invocation_view(self.invocation_id)
        projection = ProjectionReference.from_dict(receipt["projection"])
        if (
            RuntimeAddress.from_dict(receipt["runtime"]) != view.address
            or projection.runtime != view.address
            or receipt["invocation_id"] != view.principal.invocation_id
            or projection.invocation_id != view.principal.invocation_id
            or receipt["agent_id"] != view.principal.agent_id
            or projection.agent_id != view.principal.agent_id
            or receipt["work_ref"] != projection.work_ref
        ):
            raise ValueError("Runtime TUI saved invocation identity differs")
        return facade

    def initial_state(self) -> RuntimeViewState:
        facade = self._facade()
        receipt = facade.invocation_status(self.invocation_id).as_dict()
        address = RuntimeAddress.from_dict(receipt["runtime"])
        state = RuntimeViewState(
            visible_thread_id=receipt["visible_thread_id"],
            active_invocation_id=self.invocation_id,
            active_invocation_revision=receipt["revision"],
            active_runtime=_display(facade.runtime_status(address).as_dict()),
            transport_phase=_phase(receipt["state"]),
            notice="Saved runtime attribution; provider history and execution are unobserved.",
        )
        projection, staged = self.projection_why(
            ProjectionLookupRequest(
                self.invocation_id,
                receipt["projection"]["projection_id"],
                receipt["projection"]["digest"],
            )
        )
        return replace(state, projection=projection, staged_use=staged)

    def runtime_status(self, address: RuntimeAddress) -> RuntimeDisplay:
        return _display(self._facade().runtime_status(address).as_dict())

    def entity_children(self, request: PageRequest) -> RuntimePageResult:
        body = self._facade().entity_children(request).as_dict()
        return RuntimePageResult(
            rows=tuple(
                DisplayRow(
                    key=item["runtime"]["runtime_id"],
                    primary=item["entity_id"],
                    secondary=item["state"],
                    target_runtime=RuntimeAddress.from_dict(item["runtime"]),
                    target_entity_id=item["entity_id"],
                )
                for item in body["items"]
            ),
            next_cursor=body["next_cursor"],
            complete=body["complete"],
        )

    def message_page(self, request: PageRequest) -> RuntimePageResult:
        body = self._facade().message_page(request).as_dict()
        return RuntimePageResult(
            rows=tuple(
                DisplayRow(
                    key=item["envelope"]["message_id"],
                    primary=item["envelope"]["kind"],
                    secondary=item["state"],
                )
                for item in body["items"]
            ),
            next_cursor=body["next_cursor"],
            complete=body["complete"],
        )

    def projection_why(
        self, request: ProjectionLookupRequest
    ) -> tuple[ProjectionDisplay, StagedUseDisplay | None]:
        if request.invocation_id != self.invocation_id:
            raise ValueError("Runtime TUI projection belongs to another invocation")
        facade = self._facade()
        receipt = facade.invocation_status(self.invocation_id).as_dict()
        body = facade.projection_why(request).as_dict()
        runtime = self.runtime_status(RuntimeAddress.from_dict(receipt["runtime"]))
        omissions = tuple(
            ProjectionOmissionDisplay(
                item["source_id"], item["boundary"], item["use_name"], item["reason_text"]
            )
            for item in body["items"]
            if not item["selected"]
        )
        if not body["complete"]:
            omissions += (
                ProjectionOmissionDisplay(
                    "page:remaining",
                    "optional",
                    None,
                    "More projection metadata exists; use the CLI opaque cursor to inspect it.",
                ),
            )
        return (
            ProjectionDisplay(
                request.projection_id,
                request.expected_digest,
                body["projection"]["byte_count"],
                runtime.address,
                runtime.entity_id,
                self.invocation_id,
                tuple(
                    ProjectionInputDisplay(
                        item["source_id"],
                        item["revision"],
                        item["reason_text"],
                        "historical pin; use-gate required before a named use",
                    )
                    for item in body["items"]
                    if item["selected"]
                ),
                omissions,
                ("projection-persisted",),
            ),
            None,
        )

    def invocation_focus(self, request: InvocationFocusRequest) -> RuntimeFocusResult:
        if request.invocation_id != self.invocation_id:
            raise ValueError("Runtime TUI focus predecessor identity changed")
        result = self._facade(mutation=True).invocation_focus(request).as_dict()
        runtime = _display(
            self._facade().runtime_status(RuntimeAddress.from_dict(result["runtime"])).as_dict()
        )
        self.invocation_id = result["invocation_id"]
        self._sequence += 1
        return RuntimeFocusResult(
            FocusReceipt(
                result["visible_thread_id"],
                result["invocation_id"],
                result["predecessor_invocation_id"],
                runtime,
                _phase(result["state"]),
                None,
            ),
            ConversationItem(
                self._sequence,
                result["invocation_id"],
                result["visible_thread_id"],
                result["invocation_id"],
                result["predecessor_invocation_id"],
                runtime.address,
                runtime.entity_id,
                None,
                None,
                None,
                None,
                None,
                "handoff",
                "counterfoil",
                "Explicit runtime focus prepared; no provider started.",
                result["updated_at"],
                False,
            ),
        )

    def migration_preview(self) -> RuntimeMigrationPreview:
        body = self._facade().migration_preview().as_dict()
        return RuntimeMigrationPreview(
            body["expected_digest"],
            ("Explicit migration preview; an already migrated runtime is not reinstalled.",),
            "Preserve the migration journal and retry only the reviewed exact digest.",
        )

    def migration_apply(self, request: MigrationApplyRequest) -> str:
        body = self._facade(mutation=True).migration_apply(request).as_dict()
        return f"Migration result: {body.get('status', body.get('applied', 'unobserved'))}"


def runtime_tui_entry(
    project: Path, invocation_id: str
) -> tuple[RuntimeViewState, FacadeRuntimeTuiPort]:
    port = FacadeRuntimeTuiPort(_main_runtime_ref(project), invocation_id)
    return port.initial_state(), port
