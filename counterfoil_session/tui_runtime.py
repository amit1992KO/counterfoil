"""Pure runtime workbench state and literal rendering helpers.

This module is a display projection only. It neither owns durable runtime data nor
starts providers. Service and Textual adapters may supply validated values later.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol

from .runtime_contracts import RuntimeAddress
from .runtime_facade import (
    InvocationFocusRequest,
    MigrationApplyRequest,
    PageRequest,
    ProjectionLookupRequest,
    RuntimeAuthContext,
)

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+\-=]{0,255}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")

_REGISTRATION_STATES = frozenset({"active", "incomplete", "tombstoned"})
_ACTIVATION_STATES = frozenset({"dormant", "active-local", "unknown"})
_PROVIDER_STATES = frozenset(
    {"none", "starting", "active", "suspended", "failed", "unsupported"}
)
_TRANSPORT_PHASES = frozenset(
    {"prepared", "launcher-accepted", "provider-unobserved", "suspended", "failed"}
)
_PANELS = frozenset({"conversation", "runtime", "entity", "messages", "why"})
_PAGE_PHASES = frozenset({"idle", "initial-loading", "ready", "next-loading", "error"})
_EVENT_KINDS = frozenset(
    {
        "turn",
        "assistant-output",
        "approval-request",
        "tool",
        "subagent",
        "authentication",
        "checkpoint",
        "error",
        "provider-event",
        "handoff",
        "message",
        "target-read",
        "user",
    }
)


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def _optional_identifier(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _identifier(value, label)


def _text(value: object, label: str, *, maximum: int = 8_000) -> str:
    if not isinstance(value, str) or len(value.encode("utf-8")) > maximum:
        raise ValueError(f"Invalid {label}")
    return value


def _reference(value: object, label: str) -> str:
    result = _text(value, label, maximum=4_000)
    if not result or result != result.strip():
        raise ValueError(f"Invalid {label}")
    return result


def _tuple(value: object, label: str) -> tuple[object, ...]:
    if not isinstance(value, tuple):
        raise ValueError(f"{label} must be an immutable tuple")
    return value


def _mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be an object")
    return value


def _exact_fields(
    value: object,
    required: frozenset[str],
    label: str,
    optional: frozenset[str] = frozenset(),
) -> Mapping[str, object]:
    data = _mapping(value, label)
    fields = frozenset(data)
    if not required <= fields or fields - required - optional:
        raise ValueError(f"Invalid {label} fields")
    return data


def literal_text(value: str) -> str:
    """Return terminal-safe literal text without interpreting markup or ANSI."""
    value = _ANSI.sub("␛", value)
    return "".join(
        character if character in {"\n", "\t"} or ord(character) >= 32 else "�"
        for character in value
    )


def _fit(value: str, width: int) -> str:
    if width < 1:
        raise ValueError("width must be positive")
    value = literal_text(value).replace("\n", " ")
    if len(value) <= width:
        return value
    if width <= 3:
        return value[:width]
    return value[: width - 1] + "…"


def _suffix(value: str, maximum: int = 14) -> str:
    return value if len(value) <= maximum else "…" + value[-(maximum - 1) :]


@dataclass(frozen=True)
class DisplayRow:
    key: str
    primary: str
    secondary: str = ""
    details: tuple[str, ...] = ()
    target_runtime: RuntimeAddress | None = None
    target_entity_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.key, "row key")
        _text(self.primary, "row primary")
        _text(self.secondary, "row secondary")
        _tuple(self.details, "row details")
        for detail in self.details:
            _text(detail, "row detail")
        if self.target_runtime is not None and not isinstance(
            self.target_runtime, RuntimeAddress
        ):
            raise ValueError("target_runtime must be a complete RuntimeAddress")
        _optional_identifier(self.target_entity_id, "target_entity_id")
        if (self.target_runtime is None) != (self.target_entity_id is None):
            raise ValueError("target runtime and entity identity must be supplied together")


@dataclass(frozen=True)
class RuntimeDisplay:
    address: RuntimeAddress
    entity_id: str
    label: str
    kind: str
    registration_state: str
    activation_state: str
    provider_state: str
    structural_revision: int
    tombstoned: bool

    def __post_init__(self) -> None:
        if not isinstance(self.address, RuntimeAddress):
            raise ValueError("address must be a complete RuntimeAddress")
        _identifier(self.entity_id, "entity_id")
        _reference(self.label, "label")
        _identifier(self.kind, "kind")
        if self.registration_state not in _REGISTRATION_STATES:
            raise ValueError("Invalid registration_state")
        if self.activation_state not in _ACTIVATION_STATES:
            raise ValueError("Invalid activation_state")
        if self.provider_state not in _PROVIDER_STATES:
            raise ValueError("Invalid provider_state")
        if type(self.structural_revision) is not int or self.structural_revision < 0:
            raise ValueError("structural_revision must be a non-negative integer")
        if type(self.tombstoned) is not bool:
            raise ValueError("tombstoned must be a boolean")


@dataclass(frozen=True)
class ConversationItem:
    sequence: int
    item_id: str
    visible_thread_id: str
    invocation_id: str
    predecessor_invocation_id: str | None
    governing_runtime: RuntimeAddress
    entity_id: str
    provider: str | None
    provider_version: str | None
    native_conversation_id: str | None
    native_event_id: str | None
    native_event_digest: str | None
    kind: str
    actor: str
    text: str
    observed_at: str
    provider_owned: bool

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("sequence must be a positive integer")
        for field_name in ("item_id", "visible_thread_id", "invocation_id", "entity_id"):
            _identifier(getattr(self, field_name), field_name)
        _optional_identifier(self.predecessor_invocation_id, "predecessor_invocation_id")
        if not isinstance(self.governing_runtime, RuntimeAddress):
            raise ValueError("governing_runtime must be a complete RuntimeAddress")
        _optional_identifier(self.provider, "provider")
        if self.provider_version is not None:
            _reference(self.provider_version, "provider_version")
        _optional_identifier(self.native_conversation_id, "native_conversation_id")
        _optional_identifier(self.native_event_id, "native_event_id")
        if self.native_event_digest is not None and not _DIGEST.fullmatch(
            self.native_event_digest
        ):
            raise ValueError("Invalid native_event_digest")
        if (self.native_event_id is None) != (self.native_event_digest is None):
            raise ValueError("native event identity and digest must be supplied together")
        if self.kind not in _EVENT_KINDS:
            object.__setattr__(self, "kind", "provider-event")
        _identifier(self.actor, "actor")
        _text(self.text, "conversation text")
        _reference(self.observed_at, "observed_at")
        if type(self.provider_owned) is not bool:
            raise ValueError("provider_owned must be a boolean")


@dataclass(frozen=True)
class ConversationSegment:
    invocation_id: str
    predecessor_invocation_id: str | None
    runtime: RuntimeAddress
    entity_id: str
    provider: str | None
    native_conversation_id: str | None
    items: tuple[ConversationItem, ...]


@dataclass(frozen=True)
class PageState:
    query_key: str
    phase: str
    rows: tuple[DisplayRow, ...]
    next_cursor: str | None
    complete: bool
    limits: tuple[str, ...]
    error: str | None
    request_epoch: int
    inflight_cursor: str | None

    def __post_init__(self) -> None:
        _reference(self.query_key, "query_key")
        if self.phase not in _PAGE_PHASES:
            raise ValueError("Invalid page phase")
        _tuple(self.rows, "page rows")
        if not all(isinstance(row, DisplayRow) for row in self.rows):
            raise ValueError("page rows must contain DisplayRow values")
        if self.next_cursor is not None:
            _reference(self.next_cursor, "next_cursor")
        if type(self.complete) is not bool:
            raise ValueError("complete must be a boolean")
        _tuple(self.limits, "page limits")
        for limit in self.limits:
            _reference(limit, "page limit")
        if self.error is not None:
            _reference(self.error, "page error")
        if type(self.request_epoch) is not int or self.request_epoch < 0:
            raise ValueError("request_epoch must be a non-negative integer")
        if self.inflight_cursor is not None:
            _reference(self.inflight_cursor, "inflight_cursor")


@dataclass(frozen=True)
class ProjectionInputDisplay:
    source_id: str
    revision: int
    reason: str
    freshness: str

    def __post_init__(self) -> None:
        _identifier(self.source_id, "source_id")
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("revision must be a non-negative integer")
        _reference(self.reason, "selection reason")
        _reference(self.freshness, "freshness")


@dataclass(frozen=True)
class ProjectionOmissionDisplay:
    source_id: str
    boundary: str
    use_name: str | None
    reason: str

    def __post_init__(self) -> None:
        _identifier(self.source_id, "source_id")
        if self.boundary not in {"launch-required", "use-required", "optional"}:
            raise ValueError("Invalid omission boundary")
        _optional_identifier(self.use_name, "use_name")
        _reference(self.reason, "omission reason")


@dataclass(frozen=True)
class ProjectionDisplay:
    projection_id: str
    digest: str
    byte_count: int
    runtime: RuntimeAddress
    entity_id: str
    invocation_id: str
    sources: tuple[ProjectionInputDisplay, ...]
    omissions: tuple[ProjectionOmissionDisplay, ...]
    delivery_evidence: tuple[str, ...]

    def __post_init__(self) -> None:
        _identifier(self.projection_id, "projection_id")
        if not isinstance(self.digest, str) or not _DIGEST.fullmatch(self.digest):
            raise ValueError("Invalid projection digest")
        if type(self.byte_count) is not int or self.byte_count < 0:
            raise ValueError("byte_count must be a non-negative integer")
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        _identifier(self.entity_id, "entity_id")
        _identifier(self.invocation_id, "invocation_id")
        _tuple(self.sources, "projection sources")
        _tuple(self.omissions, "projection omissions")
        _tuple(self.delivery_evidence, "delivery evidence")
        if not all(isinstance(item, ProjectionInputDisplay) for item in self.sources):
            raise ValueError("sources must contain ProjectionInputDisplay values")
        if not all(isinstance(item, ProjectionOmissionDisplay) for item in self.omissions):
            raise ValueError("omissions must contain ProjectionOmissionDisplay values")
        for evidence in self.delivery_evidence:
            _reference(evidence, "delivery evidence")
            if evidence not in {
                "projection-persisted",
                "transport-write-observed",
                "native-event-observed",
            }:
                raise ValueError("Unsupported delivery evidence")


@dataclass(frozen=True)
class StagedUseDisplay:
    invocation_id: str
    projection_id: str
    operation: str
    status: str
    blockers: tuple[str, ...]
    recovery_action: str | None

    def __post_init__(self) -> None:
        _identifier(self.invocation_id, "invocation_id")
        _identifier(self.projection_id, "projection_id")
        _identifier(self.operation, "operation")
        if self.status not in {"allowed", "missing-required", "stale-required"}:
            raise ValueError("Invalid staged-use status")
        _tuple(self.blockers, "staged-use blockers")
        for blocker in self.blockers:
            _reference(blocker, "staged-use blocker")
        if self.recovery_action is not None:
            _reference(self.recovery_action, "recovery_action")
        if self.status == "allowed" and (self.blockers or self.recovery_action is not None):
            raise ValueError("Allowed staged use cannot retain blockers or recovery")
        if self.status != "allowed" and self.recovery_action is None:
            raise ValueError("Blocked staged use requires one recovery action")


@dataclass(frozen=True)
class RuntimeViewState:
    visible_thread_id: str | None = None
    active_invocation_id: str | None = None
    active_invocation_revision: int = 0
    active_runtime: RuntimeDisplay | None = None
    active_native_conversation_id: str | None = None
    conversation: tuple[ConversationItem, ...] = ()
    panel: str = "conversation"
    page: PageState | None = None
    projection: ProjectionDisplay | None = None
    staged_use: StagedUseDisplay | None = None
    transport_phase: str = "prepared"
    notice: str | None = None
    request_epoch: int = 0

    def __post_init__(self) -> None:
        _optional_identifier(self.visible_thread_id, "visible_thread_id")
        _optional_identifier(self.active_invocation_id, "active_invocation_id")
        if (
            type(self.active_invocation_revision) is not int
            or self.active_invocation_revision < 0
        ):
            raise ValueError("active_invocation_revision must be a non-negative integer")
        if self.active_runtime is not None and not isinstance(
            self.active_runtime, RuntimeDisplay
        ):
            raise ValueError("active_runtime must be RuntimeDisplay")
        _optional_identifier(
            self.active_native_conversation_id, "active_native_conversation_id"
        )
        _tuple(self.conversation, "conversation")
        if not all(isinstance(item, ConversationItem) for item in self.conversation):
            raise ValueError("conversation must contain ConversationItem values")
        if self.panel not in _PANELS:
            raise ValueError("Invalid panel")
        if self.transport_phase not in _TRANSPORT_PHASES:
            raise ValueError("Invalid transport_phase")
        if self.notice is not None:
            _reference(self.notice, "notice")
        if type(self.request_epoch) is not int or self.request_epoch < 0:
            raise ValueError("request_epoch must be a non-negative integer")

    @classmethod
    def opened(
        cls,
        visible_thread_id: str,
        invocation_id: str,
        active_runtime: RuntimeDisplay,
        first_item: ConversationItem | None = None,
    ) -> RuntimeViewState:
        conversation = () if first_item is None else (first_item,)
        native_id = None if first_item is None else first_item.native_conversation_id
        return cls(
            visible_thread_id=visible_thread_id,
            active_invocation_id=invocation_id,
            active_runtime=active_runtime,
            active_native_conversation_id=native_id,
            conversation=conversation,
        )


@dataclass(frozen=True)
class FocusReceipt:
    visible_thread_id: str
    invocation_id: str
    predecessor_invocation_id: str
    runtime: RuntimeDisplay
    transport_phase: str
    native_conversation_id: str | None

    def __post_init__(self) -> None:
        _identifier(self.visible_thread_id, "visible_thread_id")
        _identifier(self.invocation_id, "invocation_id")
        _identifier(self.predecessor_invocation_id, "predecessor_invocation_id")
        if not isinstance(self.runtime, RuntimeDisplay):
            raise ValueError("runtime must be RuntimeDisplay")
        if self.transport_phase not in _TRANSPORT_PHASES:
            raise ValueError("Invalid transport_phase")
        _optional_identifier(self.native_conversation_id, "native_conversation_id")


@dataclass(frozen=True)
class RuntimeAction:
    command: str
    panel: str
    label: str
    read_only: bool
    activates_runtime: bool
    starts_provider: bool


@dataclass(frozen=True)
class LayoutState:
    width: int
    height: int
    ordinary_work_primary: bool
    side_by_side_diagnostics: bool
    header_lines: int
    conversation_lines: int


@dataclass(frozen=True)
class ConfirmationState:
    operation: str
    digest: str
    prefix: str
    phase: str
    error: str | None = None
    recovery_action: str | None = None

    def __post_init__(self) -> None:
        if self.operation not in {"setup", "migration"}:
            raise ValueError("Invalid confirmation operation")
        if not _DIGEST.fullmatch(self.digest):
            raise ValueError("Invalid confirmation digest")
        if self.prefix != self.digest[:12]:
            raise ValueError("Confirmation prefix does not match digest")
        if self.phase not in {"awaiting", "confirmed", "applying", "failed"}:
            raise ValueError("Invalid confirmation phase")
        if self.error is not None:
            _reference(self.error, "confirmation error")
        if self.recovery_action is not None:
            _reference(self.recovery_action, "confirmation recovery_action")


@dataclass(frozen=True)
class RuntimePageResult:
    rows: tuple[DisplayRow, ...]
    next_cursor: str | None
    complete: bool
    limits: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _tuple(self.rows, "runtime page rows")
        if not all(isinstance(row, DisplayRow) for row in self.rows):
            raise ValueError("runtime page rows must contain DisplayRow values")
        if self.next_cursor is not None:
            _reference(self.next_cursor, "runtime page cursor")
        if type(self.complete) is not bool:
            raise ValueError("runtime page complete must be a boolean")
        _tuple(self.limits, "runtime page limits")
        for limit in self.limits:
            _reference(limit, "runtime page limit")
        if not self.complete and self.next_cursor is None:
            raise ValueError("an incomplete runtime page requires an opaque next cursor")
        if self.complete and self.next_cursor is not None:
            raise ValueError("a complete runtime page cannot retain a next cursor")


@dataclass(frozen=True)
class RuntimeFocusResult:
    receipt: FocusReceipt
    handoff_item: ConversationItem

    def __post_init__(self) -> None:
        if not isinstance(self.receipt, FocusReceipt) or not isinstance(
            self.handoff_item, ConversationItem
        ):
            raise ValueError("focus result requires exact frozen receipt and handoff values")


@dataclass(frozen=True)
class RuntimeMigrationPreview:
    digest: str
    summary: tuple[str, ...]
    recovery_action: str

    def __post_init__(self) -> None:
        if not _DIGEST.fullmatch(self.digest):
            raise ValueError("Invalid migration digest")
        _tuple(self.summary, "migration summary")
        if not self.summary:
            raise ValueError("migration preview requires a summary")
        for line in self.summary:
            _reference(line, "migration summary line")
        _reference(self.recovery_action, "migration recovery_action")


class RuntimeTuiPort(Protocol):
    """Runtime DTO boundary consumed by the TUI; implementations own service mapping."""

    auth: RuntimeAuthContext

    def runtime_status(self, address: RuntimeAddress) -> RuntimeDisplay: ...

    def entity_children(self, request: PageRequest) -> RuntimePageResult: ...

    def message_page(self, request: PageRequest) -> RuntimePageResult: ...

    def projection_why(
        self, request: ProjectionLookupRequest
    ) -> tuple[ProjectionDisplay, StagedUseDisplay | None]: ...

    def invocation_focus(self, request: InvocationFocusRequest) -> RuntimeFocusResult: ...

    def migration_preview(self) -> RuntimeMigrationPreview: ...

    def migration_apply(self, request: MigrationApplyRequest) -> str: ...


_ACTIONS = {
    command: RuntimeAction(command, command[1:], label, True, False, False)
    for command, label in (
        ("/runtime", "Runtime status"),
        ("/entity", "Entities"),
        ("/messages", "Messages"),
        ("/why", "Projection evidence"),
    )
}


def action_for(command: str) -> RuntimeAction:
    try:
        return _ACTIONS[command]
    except KeyError as exc:
        raise ValueError("Unknown runtime action") from exc


def layout_for(width: int, height: int) -> LayoutState:
    if type(width) is not int or type(height) is not int or width < 40 or height < 12:
        raise ValueError("Runtime TUI requires at least 40x12 cells")
    header_lines = 2 if width >= 80 else 3
    reserved = header_lines + 1 + 2 + 2
    return LayoutState(
        width=width,
        height=height,
        ordinary_work_primary=True,
        side_by_side_diagnostics=width >= 100,
        header_lines=header_lines,
        conversation_lines=max(1, height - reserved),
    )


def conversation_segments(
    items: tuple[ConversationItem, ...],
) -> tuple[ConversationSegment, ...]:
    _tuple(items, "conversation items")
    segments: list[ConversationSegment] = []
    current: list[ConversationItem] = []
    for entry in items:
        if current and current[-1].invocation_id != entry.invocation_id:
            segments.append(_segment(tuple(current)))
            current = []
        current.append(entry)
    if current:
        segments.append(_segment(tuple(current)))
    return tuple(segments)


def _segment(items: tuple[ConversationItem, ...]) -> ConversationSegment:
    first = items[0]
    return ConversationSegment(
        invocation_id=first.invocation_id,
        predecessor_invocation_id=first.predecessor_invocation_id,
        runtime=first.governing_runtime,
        entity_id=first.entity_id,
        provider=first.provider,
        native_conversation_id=first.native_conversation_id,
        items=items,
    )


def _known_invocation(state: RuntimeViewState, invocation_id: str) -> ConversationItem | None:
    return next(
        (item for item in state.conversation if item.invocation_id == invocation_id),
        None,
    )


def append_conversation_item(
    state: RuntimeViewState,
    entry: ConversationItem,
    *,
    request_epoch: int | None = None,
) -> RuntimeViewState:
    if request_epoch is not None and request_epoch != state.request_epoch:
        raise ValueError("stale request epoch")
    if entry.visible_thread_id != state.visible_thread_id:
        raise ValueError("visible thread identity conflict")
    if entry.native_event_id is not None:
        for existing in state.conversation:
            if existing.native_event_id == entry.native_event_id:
                if existing.native_event_digest == entry.native_event_digest:
                    return state
                raise ValueError("native event digest conflict")
    if state.conversation and entry.sequence <= state.conversation[-1].sequence:
        raise ValueError("conversation sequence must increase monotonically")
    known = _known_invocation(state, entry.invocation_id)
    if known is None:
        if entry.invocation_id != state.active_invocation_id:
            raise ValueError("event invocation is not known")
        if (
            state.active_runtime is None
            or entry.governing_runtime != state.active_runtime.address
        ):
            raise ValueError("event runtime identity conflict")
    else:
        if (
            entry.governing_runtime != known.governing_runtime
            or entry.entity_id != known.entity_id
        ):
            raise ValueError("event invocation attribution conflict")
        if (
            known.native_conversation_id is not None
            and entry.native_conversation_id is not None
            and entry.native_conversation_id != known.native_conversation_id
        ):
            raise ValueError("native conversation identity conflict")
    return replace(state, conversation=state.conversation + (entry,))


def change_visible_focus(
    state: RuntimeViewState,
    receipt: FocusReceipt,
    handoff_item: ConversationItem,
) -> RuntimeViewState:
    if receipt.visible_thread_id != state.visible_thread_id:
        raise ValueError("focus receipt has the wrong visible thread")
    if receipt.predecessor_invocation_id != state.active_invocation_id:
        raise ValueError("focus receipt has the wrong predecessor")
    if (
        handoff_item.visible_thread_id != receipt.visible_thread_id
        or handoff_item.invocation_id != receipt.invocation_id
        or handoff_item.predecessor_invocation_id != receipt.predecessor_invocation_id
        or handoff_item.governing_runtime != receipt.runtime.address
        or handoff_item.entity_id != receipt.runtime.entity_id
    ):
        raise ValueError("handoff item does not match the focus receipt")
    if state.conversation and handoff_item.sequence <= state.conversation[-1].sequence:
        raise ValueError("conversation sequence must increase monotonically")
    return replace(
        state,
        active_invocation_id=receipt.invocation_id,
        active_runtime=receipt.runtime,
        active_native_conversation_id=receipt.native_conversation_id,
        conversation=state.conversation + (handoff_item,),
        panel="conversation",
        page=None,
        projection=None,
        staged_use=None,
        transport_phase=receipt.transport_phase,
        notice=None,
        request_epoch=state.request_epoch + 1,
    )


def page_reset(query_key: str, request_epoch: int) -> PageState:
    return PageState(query_key, "idle", (), None, False, (), None, request_epoch, None)


def page_started(
    page: PageState,
    *,
    request_epoch: int,
    cursor: str | None = None,
) -> PageState:
    if request_epoch != page.request_epoch:
        raise ValueError("request epoch does not match page")
    if page.phase in {"initial-loading", "next-loading"}:
        if cursor == page.inflight_cursor:
            return page
        raise ValueError("another page request is already in flight")
    if cursor is not None and cursor != page.next_cursor:
        raise ValueError("page cursor does not match the next opaque cursor")
    if cursor is None and page.rows:
        raise ValueError("initial page request cannot merge existing rows")
    return replace(
        page,
        phase="next-loading" if cursor is not None else "initial-loading",
        error=None,
        inflight_cursor=cursor,
    )


def page_succeeded(
    page: PageState,
    *,
    request_epoch: int,
    rows: tuple[DisplayRow, ...],
    next_cursor: str | None,
    complete: bool,
    limits: tuple[str, ...] = (),
) -> PageState:
    if request_epoch != page.request_epoch:
        return page
    if page.phase not in {"initial-loading", "next-loading"}:
        raise ValueError("page has no matching request in flight")
    _tuple(rows, "page result rows")
    _tuple(limits, "page result limits")
    prior = page.rows if page.phase == "next-loading" else ()
    keys = {row.key for row in prior}
    if any(row.key in keys for row in rows):
        raise ValueError("page result repeats an existing row")
    return replace(
        page,
        phase="ready",
        rows=prior + rows,
        next_cursor=next_cursor,
        complete=complete,
        limits=limits,
        error=None,
        inflight_cursor=None,
    )


def page_failed(page: PageState, *, request_epoch: int, error: str) -> PageState:
    if request_epoch != page.request_epoch:
        return page
    if page.phase not in {"initial-loading", "next-loading"}:
        raise ValueError("page has no matching request in flight")
    return replace(
        page, phase="error", error=_reference(error, "page error"), inflight_cursor=None
    )


def render_status_line(
    value: RuntimeDisplay,
    invocation_id: str,
    transport_phase: str,
    width: int,
) -> str:
    _identifier(invocation_id, "invocation_id")
    if transport_phase not in _TRANSPORT_PHASES:
        raise ValueError("Invalid transport_phase")
    registration = (
        "tombstoned" if value.tombstoned else f"registered {value.registration_state}"
    )
    identity = (
        f"p:{_suffix(value.address.project_id, 12)}/"
        f"r:{_suffix(value.address.replica_id, 12)} · "
        f"e:{_suffix(value.entity_id, 12)} · rt:{_suffix(value.address.runtime_id, 12)} "
        f"· i:{_suffix(invocation_id, 12)}"
    )
    status = (
        f"{registration} · {value.activation_state} · provider {value.provider_state} "
        f"· {transport_phase}"
    )
    return "\n".join((_fit(identity, width), _fit(status, width)))


def render_conversation(items: tuple[ConversationItem, ...], width: int) -> str:
    if not items:
        return "No visible conversation items. Ordinary work remains available."
    lines: list[str] = []
    for segment in conversation_segments(items):
        provider = segment.provider or "manual"
        lines.append(
            _fit(
                f"── {segment.entity_id} / {segment.invocation_id} · {provider} ──",
                width,
            )
        )
        for entry in segment.items:
            ownership = " · provider-owned" if entry.provider_owned else ""
            lines.append(
                _fit(
                    f"{entry.actor} [{entry.kind}{ownership}] {literal_text(entry.text)}",
                    width,
                )
            )
    return "\n".join(lines)


def render_runtime(value: RuntimeDisplay | None, width: int) -> str:
    if value is None:
        return "Runtime identity is not available. Refresh runtime status."
    rows = (
        f"Project: {value.address.project_id}",
        f"Replica: {value.address.replica_id}",
        f"Runtime: {value.address.runtime_id}",
        f"Entity: {value.entity_id} ({value.kind})",
        f"Registration: {value.registration_state}",
        f"Activation: {value.activation_state}",
        f"Provider: {value.provider_state}",
        f"Structure revision: {value.structural_revision}",
    )
    return "\n".join(_fit(row, width) for row in rows)


def _render_page(page: PageState, width: int, empty_label: str) -> str:
    if page.phase == "idle":
        return f"{empty_label} not requested. Enter to load."
    lines: list[str] = []
    if page.phase == "initial-loading":
        return f"Loading {page.query_key}…"
    for row in page.rows:
        lines.append(_fit(f"{row.primary}  {row.secondary}".rstrip(), width))
        lines.extend(_fit(f"  {detail}", width) for detail in row.details)
    if not page.rows and page.phase == "ready":
        lines.append("No visible items in this bounded query.")
    if page.phase == "next-loading":
        lines.append(f"Loading more {page.query_key}…")
    if page.phase == "error":
        lines.append(f"Error: {page.error}. Retry this exact query.")
    lines.extend(_fit(f"Limit: {limit}", width) for limit in page.limits)
    if not page.complete and page.phase not in {"initial-loading", "next-loading"}:
        lines.append("More · bounded query is incomplete")
    elif page.complete:
        lines.append("Complete for this bounded query")
    return "\n".join(lines)


def render_entities(page: PageState, width: int) -> str:
    return _render_page(page, width, "Entity page")


def render_messages(page: PageState, width: int) -> str:
    return _render_page(page, width, "Message page")


def render_staged_use(value: StagedUseDisplay | None, width: int) -> str:
    if value is None:
        return "No staged use is selected."
    if value.status == "allowed":
        return _fit(f"{value.operation}: allowed", width)
    lines = [
        _fit(f"Blocked operation: {value.operation} · {value.status}", width),
        _fit(f"Recovery: {value.recovery_action}", width),
        "Other work remains available.",
    ]
    return "\n".join(lines)


def render_why(
    projection: ProjectionDisplay | None,
    staged_use: StagedUseDisplay | None,
    width: int,
) -> str:
    if projection is None:
        return "Projection evidence is not available. Refresh /why."
    lines = [
        _fit(
            f"{projection.entity_id} · {projection.invocation_id} · {projection.projection_id}",
            width,
        ),
        _fit(f"Digest: {projection.digest} · {projection.byte_count} exact bytes", width),
    ]
    lines.extend(
        _fit(
            f"Source: {source.source_id}@{source.revision} · "
            f"{source.reason} · {source.freshness}",
            width,
        )
        for source in projection.sources
    )
    lines.extend(
        _fit(
            f"Omitted: {omission.source_id} · {omission.boundary}"
            + (f"/{omission.use_name}" if omission.use_name else "")
            + f" · {omission.reason}",
            width,
        )
        for omission in projection.omissions
    )
    if staged_use is not None:
        lines.extend(render_staged_use(staged_use, width).splitlines())
    lines.extend(
        _fit(f"Delivery evidence: {evidence}", width)
        for evidence in projection.delivery_evidence
    )
    return "\n".join(lines)


def _runtime_from_mapping(value: object) -> RuntimeDisplay:
    data = _exact_fields(
        value,
        frozenset(
            {
                "address",
                "entity_id",
                "label",
                "kind",
                "registration_state",
                "activation_state",
                "provider_state",
                "structural_revision",
                "tombstoned",
            }
        ),
        "runtime response",
    )
    return RuntimeDisplay(
        address=RuntimeAddress.from_dict(data["address"]),
        entity_id=data["entity_id"],  # type: ignore[arg-type]
        label=data["label"],  # type: ignore[arg-type]
        kind=data["kind"],  # type: ignore[arg-type]
        registration_state=data["registration_state"],  # type: ignore[arg-type]
        activation_state=data["activation_state"],  # type: ignore[arg-type]
        provider_state=data["provider_state"],  # type: ignore[arg-type]
        structural_revision=data["structural_revision"],  # type: ignore[arg-type]
        tombstoned=data["tombstoned"],  # type: ignore[arg-type]
    )


def state_from_runtime_response(value: object) -> RuntimeViewState:
    data = _exact_fields(
        value,
        frozenset(
            {
                "visible_thread_id",
                "active_invocation_id",
                "transport_phase",
                "runtime",
            }
        ),
        "runtime state response",
        frozenset({"active_invocation_revision"}),
    )
    return RuntimeViewState(
        visible_thread_id=data["visible_thread_id"],  # type: ignore[arg-type]
        active_invocation_id=data["active_invocation_id"],  # type: ignore[arg-type]
        active_invocation_revision=data.get("active_invocation_revision", 0),  # type: ignore[arg-type]
        active_runtime=_runtime_from_mapping(data["runtime"]),
        transport_phase=data["transport_phase"],  # type: ignore[arg-type]
    )


def _projection_input(value: object) -> ProjectionInputDisplay:
    data = _exact_fields(
        value,
        frozenset({"source_id", "revision", "reason", "freshness"}),
        "projection source",
    )
    return ProjectionInputDisplay(
        data["source_id"],  # type: ignore[arg-type]
        data["revision"],  # type: ignore[arg-type]
        data["reason"],  # type: ignore[arg-type]
        data["freshness"],  # type: ignore[arg-type]
    )


def _projection_omission(value: object) -> ProjectionOmissionDisplay:
    data = _exact_fields(
        value,
        frozenset({"source_id", "boundary", "use_name", "reason"}),
        "projection omission",
    )
    return ProjectionOmissionDisplay(
        data["source_id"],  # type: ignore[arg-type]
        data["boundary"],  # type: ignore[arg-type]
        data["use_name"],  # type: ignore[arg-type]
        data["reason"],  # type: ignore[arg-type]
    )


def _staged_use(
    value: object,
    *,
    invocation_id: str,
    projection_id: str,
) -> StagedUseDisplay:
    data = _exact_fields(
        value,
        frozenset({"operation", "status", "blockers", "recovery_action"}),
        "staged use",
    )
    blockers = data["blockers"]
    if not isinstance(blockers, list):
        raise ValueError("staged-use blockers must be a JSON array")
    return StagedUseDisplay(
        invocation_id=invocation_id,
        projection_id=projection_id,
        operation=data["operation"],  # type: ignore[arg-type]
        status=data["status"],  # type: ignore[arg-type]
        blockers=tuple(blockers),  # type: ignore[arg-type]
        recovery_action=data["recovery_action"],  # type: ignore[arg-type]
    )


def state_from_projection_response(state: RuntimeViewState, value: object) -> RuntimeViewState:
    data = _exact_fields(
        value,
        frozenset(
            {
                "projection_id",
                "digest",
                "byte_count",
                "runtime",
                "entity_id",
                "invocation_id",
                "sources",
                "omissions",
                "delivery_evidence",
                "staged_use",
            }
        ),
        "projection response",
    )
    sources = data["sources"]
    omissions = data["omissions"]
    evidence = data["delivery_evidence"]
    if (
        not isinstance(sources, list)
        or not isinstance(omissions, list)
        or not isinstance(evidence, list)
    ):
        raise ValueError("projection collections must be JSON arrays")
    projection_id = _identifier(data["projection_id"], "projection_id")
    invocation_id = _identifier(data["invocation_id"], "invocation_id")
    projection = ProjectionDisplay(
        projection_id=projection_id,
        digest=data["digest"],  # type: ignore[arg-type]
        byte_count=data["byte_count"],  # type: ignore[arg-type]
        runtime=RuntimeAddress.from_dict(data["runtime"]),
        entity_id=data["entity_id"],  # type: ignore[arg-type]
        invocation_id=invocation_id,
        sources=tuple(_projection_input(item) for item in sources),
        omissions=tuple(_projection_omission(item) for item in omissions),
        delivery_evidence=tuple(evidence),  # type: ignore[arg-type]
    )
    if (
        state.active_runtime is None
        or projection.runtime != state.active_runtime.address
        or projection.entity_id != state.active_runtime.entity_id
        or projection.invocation_id != state.active_invocation_id
    ):
        raise ValueError("projection response does not match the active invocation")
    staged = _staged_use(
        data["staged_use"],
        invocation_id=invocation_id,
        projection_id=projection_id,
    )
    return replace(state, projection=projection, staged_use=staged)


def begin_confirmation(operation: str, digest: str) -> ConfirmationState:
    return ConfirmationState(operation, digest, digest[:12], "awaiting")


def confirm_exact(state: ConfirmationState, entered: str) -> ConfirmationState:
    if state.phase != "awaiting":
        raise ValueError("confirmation is not awaiting input")
    if entered not in {state.prefix, state.digest}:
        return replace(state, error=f"Text does not match this {state.operation} digest.")
    return replace(state, phase="confirmed", error=None)


def _capture_item(
    sequence: int,
    invocation_id: str,
    predecessor: str | None,
    runtime: RuntimeDisplay,
    text: str,
) -> ConversationItem:
    return ConversationItem(
        sequence=sequence,
        item_id=f"capture-item-{sequence}",
        visible_thread_id="thread-capture",
        invocation_id=invocation_id,
        predecessor_invocation_id=predecessor,
        governing_runtime=runtime.address,
        entity_id=runtime.entity_id,
        provider=None,
        provider_version=None,
        native_conversation_id=None,
        native_event_id=None,
        native_event_digest=None,
        kind="handoff" if predecessor else "user",
        actor="counterfoil",
        text=text,
        observed_at=f"2026-09-22T08:00:0{sequence}+00:00",
        provider_owned=False,
    )


def build_capture_state(scene: str) -> RuntimeViewState:
    """Build deterministic, offline state for future captures 14-16."""
    if scene not in {"entity-runtime", "runtime-messages", "staged-context"}:
        raise ValueError("Unknown runtime capture scene")
    address_a = RuntimeAddress("project-capture", "replica-capture", "runtime-a")
    address_b = RuntimeAddress("project-capture", "replica-capture", "runtime-b")
    runtime_a = RuntimeDisplay(
        address_a, "entity-a", "Campaign A", "campaign", "active", "dormant", "none", 3, False
    )
    runtime_b = RuntimeDisplay(
        address_b, "entity-b", "Campaign B", "campaign", "active", "dormant", "none", 3, False
    )
    conversation = (
        _capture_item(1, "invocation-a1", None, runtime_a, "Prepared ordinary work in A."),
        _capture_item(
            2,
            "invocation-b1",
            "invocation-a1",
            runtime_b,
            "Focus changed A → B; provider unobserved.",
        ),
        _capture_item(
            3,
            "invocation-a2",
            "invocation-b1",
            runtime_a,
            "Returned to A in a fresh terminal handoff.",
        ),
    )
    state = RuntimeViewState(
        visible_thread_id="thread-capture",
        active_invocation_id="invocation-a2",
        active_runtime=runtime_a,
        conversation=conversation,
        transport_phase="provider-unobserved",
        request_epoch=3,
    )
    if scene == "entity-runtime":
        return state
    if scene == "runtime-messages":
        page = PageState(
            "messages:runtime-b",
            "ready",
            (
                DisplayRow(
                    "message-1",
                    "Campaign A → Campaign B",
                    "pending",
                    ("target dormant", "provider not started"),
                ),
            ),
            None,
            True,
            ("replica-local · 1 visible",),
            None,
            3,
            None,
        )
        return replace(state, panel="messages", page=page)
    projection = ProjectionDisplay(
        "projection-a2",
        "d" * 64,
        432,
        address_a,
        "entity-a",
        "invocation-a2",
        (ProjectionInputDisplay("record-1", 3, "selected-priority", "current"),),
        (
            ProjectionOmissionDisplay(
                "record-9", "use-required", "publish-campaign", "stale requirement"
            ),
        ),
        ("projection-persisted",),
    )
    staged = StagedUseDisplay(
        "invocation-a2",
        "projection-a2",
        "publish-campaign",
        "stale-required",
        ("record-9@2",),
        "Build a fresh projection.",
    )
    return replace(state, panel="why", projection=projection, staged_use=staged)


__all__ = [
    "ConfirmationState",
    "ConversationItem",
    "ConversationSegment",
    "DisplayRow",
    "FocusReceipt",
    "LayoutState",
    "PageState",
    "ProjectionDisplay",
    "ProjectionInputDisplay",
    "ProjectionOmissionDisplay",
    "RuntimeAction",
    "RuntimeDisplay",
    "RuntimeFocusResult",
    "RuntimeMigrationPreview",
    "RuntimePageResult",
    "RuntimeTuiPort",
    "RuntimeViewState",
    "StagedUseDisplay",
    "action_for",
    "append_conversation_item",
    "begin_confirmation",
    "build_capture_state",
    "change_visible_focus",
    "confirm_exact",
    "conversation_segments",
    "layout_for",
    "literal_text",
    "page_failed",
    "page_reset",
    "page_started",
    "page_succeeded",
    "render_conversation",
    "render_entities",
    "render_messages",
    "render_runtime",
    "render_staged_use",
    "render_status_line",
    "render_why",
    "state_from_projection_response",
    "state_from_runtime_response",
]
