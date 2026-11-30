"""Production facade composition over exact, provider-free runtime services."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .invocations import (
    FocusChangeRequest,
    InvocationService,
    InvocationState,
    OpenInvocationRequest,
    ProjectionReference,
    RuntimeStoreInvocationLedger,
)
from .projection import ProjectionBuilder
from .runtime_contracts import (
    InvocationPrincipal,
    MessageEnvelope,
    MessageKind,
    ProjectionRequest,
    RecordReference,
    RecordScope,
    RevisionReference,
    WorkReference,
)
from .runtime_facade import FacadeError, IdentifierRequest
from .runtime_messages import MessageService
from .runtime_registry import RuntimeRegistry
from .runtime_store import RuntimeReadView, RuntimeStore

if TYPE_CHECKING:
    from .runtime_facade import (
        ExistingRuntimeReads,
        InvocationFocusRequest,
        InvocationPrepareRequest,
        MessageImportRequest,
        MessageSubmission,
        ProjectionBuildRequest,
        RuntimeAuthContext,
        TerminalOpenRequest,
        TerminalPrepareRequest,
    )


class ProductionRuntimeMutations:
    """Use authenticated local operation scope and stored invocation authority.

    Root bootstrap is an explicit local mutation with a fixed principal. No request
    supplies scopes or owner grants. Focus preserves the prior principal's grants.
    Terminal preparation produces an exact manual preview, never delivery evidence.
    """

    def __init__(
        self,
        auth: RuntimeAuthContext,
        store: RuntimeStore,
        reads: ExistingRuntimeReads,
        registry: RuntimeRegistry,
        messages: MessageService,
    ) -> None:
        self.auth = auth
        self.store = store
        self.reads = reads
        self.registry = registry
        self.messages = messages
        self._invocations: InvocationService | None = None

    def _service(self) -> InvocationService:
        if self._invocations is None:
            self._invocations = InvocationService(RuntimeStoreInvocationLedger(self.store))
        return self._invocations

    def _view(self, invocation_id: str) -> RuntimeReadView:
        return self.store.saved_invocation_view(invocation_id)

    def _receipt(self, receipt: Any, schema: str) -> dict[str, object]:
        value = receipt.as_dict()
        for name in (
            "terminal_evidence_json",
            "terminal_acquisition_token",
            "provider_session_id",
        ):
            value.pop(name, None)
        return {
            "schema": schema,
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            **value,
            "provider_started": False,
        }

    def message_enqueue(self, request: MessageSubmission) -> dict[str, object]:
        view = self._view(request.invocation_id)
        source = self.registry.require_registered(view.address.runtime_id)
        data = request.as_dict()
        envelope = MessageEnvelope.new(
            message_id=request.message_id,
            retry_key=request.retry_key,
            source=view.address,
            source_entity_id=source.entity_id,
            target=request.target,
            target_entity_id=request.target_entity_id,
            kind=MessageKind(request.kind),
            payload=data["payload"],
            related_work_refs=tuple(WorkReference(ref) for ref in data["related_work_refs"]),
            related_record_refs=tuple(
                RecordReference(ref) for ref in data["related_record_refs"]
            ),
            source_revision=None
            if data["source_revision"] is None
            else RevisionReference.from_dict(data["source_revision"]),
            expected_target_revision=None
            if data["expected_target_revision"] is None
            else RevisionReference.from_dict(data["expected_target_revision"]),
            response_to_message_id=data["response_to_message_id"],
        )
        receipt = self.messages.enqueue(envelope)
        return dict(self.reads.message_status(IdentifierRequest(receipt.envelope.message_id)))

    def message_import(self, request: MessageImportRequest) -> dict[str, object]:
        from .runtime_contracts import CrossReplicaEnvelope

        data = request.as_dict()
        receipt = self.messages.import_envelope(
            MessageEnvelope.from_dict(data["envelope"]),
            CrossReplicaEnvelope.from_dict(data["routing"]),
        )
        return dict(self.reads.message_status(IdentifierRequest(receipt.envelope.message_id)))

    def projection_build(self, request: ProjectionBuildRequest) -> dict[str, object]:
        data = request.as_dict()
        root = self.registry.project_runtime()
        with self.store.transaction(write=True) as database:
            prior = database.execute(
                "SELECT 1 FROM runtime_invocations WHERE invocation_id=?",
                (request.invocation_id,),
            ).fetchone()
            if prior is None:
                if request.runtime != root.address or data["agent_id"] is not None:
                    raise FacadeError(
                        "authority-required", 403, "Saved invocation authority is required"
                    )
                principal = InvocationPrincipal(
                    agent_id=None,
                    invocation_id=request.invocation_id,
                    permitted_scopes=frozenset(
                        {
                            RecordScope.PROJECT_COMMON,
                            RecordScope.ENTITY_SPECIFIC,
                            RecordScope.INVOCATION_SPECIFIC,
                        }
                    ),
                    owner_refs=() if root.owner_ref is None else (root.owner_ref,),
                )
                self.store.save_invocation_in_transaction(database, root.address, principal)
        view = self._view(request.invocation_id)
        built = ProjectionBuilder().build(
            view,
            ProjectionRequest.from_dict(
                {
                    key: data[key]
                    for key in (
                        "runtime",
                        "agent_id",
                        "work_ref",
                        "purpose",
                        "input_byte_budget",
                    )
                }
            ),
        )
        receipt = built.receipt.as_dict()
        receipt.pop("inputs", None)
        receipt.pop("record_pins", None)
        return {
            "schema": "counterfoil-runtime-projection-receipt-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            **receipt,
        }

    def _reference(
        self, view: RuntimeReadView, projection_id: str, digest: str
    ) -> ProjectionReference:
        built = view.get_projection(projection_id, digest)
        path = self.store.path.parent / "invocation-projections" / (projection_id + ".txt")
        with view.guard_projection_launch(built):
            return ProjectionReference.materialize(built, path)

    def invocation_prepare(self, request: InvocationPrepareRequest) -> dict[str, object]:
        view = self._view(request.invocation_id)
        target = self.registry.require_registered(request.target.runtime_id)
        if view.address != request.target or target.entity_id != request.target_entity_id:
            raise FacadeError(
                "identity-mismatch", 400, "Invocation target identity does not match"
            )
        reference = self._reference(view, request.projection_id, request.expected_digest)
        receipt = self._service().open(
            OpenInvocationRequest(request.retry_key, request.visible_thread_id, reference)
        )
        return self._receipt(receipt, "counterfoil-runtime-invocation-receipt-v1")

    def invocation_focus(self, request: InvocationFocusRequest) -> dict[str, object]:
        service = self._service()
        current = service.get(request.invocation_id)
        target = self.registry.require_registered(request.target.runtime_id)
        if target.entity_id != request.target_entity_id:
            raise FacadeError("identity-mismatch", 400, "Focus target identity does not match")
        # A stable retry-bound identity lets the authoritative ledger resolve retries.
        invocation_id = "focus:" + hashlib.sha256(request._canonical.encode()).hexdigest()
        try:
            prior_focus = service.get(invocation_id)
        except ValueError:
            prior_focus = None
        if prior_focus is not None:
            receipt = service.change_focus(
                FocusChangeRequest(
                    request.retry_key,
                    request.invocation_id,
                    request.expected_revision,
                    "Explicit local runtime focus selection",
                    prior_focus.projection,
                )
            )
            return self._receipt(receipt, "counterfoil-runtime-invocation-receipt-v1")
        if current.revision != request.expected_revision or current.state not in {
            InvocationState.PREPARED,
            InvocationState.TERMINAL_LAUNCH_ACCEPTED,
        }:
            raise FacadeError(
                "revision-conflict", 409, "Invocation focus revision or state changed"
            )
        previous = self._view(request.invocation_id)
        principal = replace(previous.principal, invocation_id=invocation_id)
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(database, target.address, principal)
        view = self._view(invocation_id)
        old_request = previous.get_projection(
            current.projection.projection_id, current.projection.digest
        ).receipt.request
        built = ProjectionBuilder().build(view, replace(old_request, runtime=target.address))
        reference = self._reference(view, built.receipt.projection_id, built.receipt.digest)
        receipt = service.change_focus(
            FocusChangeRequest(
                request.retry_key,
                request.invocation_id,
                request.expected_revision,
                "Explicit local runtime focus selection",
                reference,
            )
        )
        return self._receipt(receipt, "counterfoil-runtime-invocation-receipt-v1")

    def terminal_prepare(self, request: TerminalPrepareRequest) -> dict[str, object]:
        receipt = self._service().get(request.invocation_id)
        if (
            receipt.revision != request.expected_revision
            or receipt.state is not InvocationState.PREPARED
        ):
            raise FacadeError(
                "revision-conflict", 409, "Invocation is not prepared at the expected revision"
            )
        from .runtime_terminal import _environment, _open_projection, _projection_launch_guard

        view = self._view(request.invocation_id)
        with _open_projection(receipt, self.auth.project_root):
            with _projection_launch_guard(receipt, view):
                environment = dict(_environment(receipt))
        return {
            **self._receipt(receipt, "counterfoil-terminal-handoff-preview-v1"),
            "transport": "manual-terminal",
            "delivery": "unknown",
            "status": "manual-preview",
            "reason_code": "capability-selection-required",
            "next_action": "Select a supported provider capability before opening a terminal.",
            "retry_key": request.retry_key,
            "terminal_opened": False,
            "project_cwd": str(self.auth.project_root),
            "environment": environment,
            "capabilities": "not-supplied",
            "command_choices": [],
        }

    def terminal_open(self, request: TerminalOpenRequest) -> dict[str, object]:
        from .provider_capabilities import capabilities_for
        from .runtime_terminal import MacOSTerminalLauncher, RuntimeTerminalService

        # The stored authority and launch guard are revalidated by the core service.
        self._view(request.invocation_id)
        handoff = RuntimeTerminalService(self._service(), MacOSTerminalLauncher()).open(
            invocation_id=request.invocation_id,
            expected_revision=request.expected_revision,
            retry_key=request.retry_key,
            project_cwd=self.auth.project_root,
            capabilities=(capabilities_for(request.provider, request.provider_version),),
        )
        return {
            "schema": "counterfoil-terminal-open-receipt-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            **handoff.as_dict(),
            "status": "launcher-accepted",
            "terminal_opened": "unobserved",
            "provider_started": False,
            "delivery": "launcher-accepted",
        }
