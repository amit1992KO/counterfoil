"""Lazy, reconstructable actors for replica-local Evergreen runtimes."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from .runtime_contracts import MessageKind, MessageState, RuntimeAddress
from .runtime_messages import MessageReceipt, MessageService
from .runtime_registry import RuntimeEntity, RuntimeRegistry
from .runtime_store import RuntimeStore

_MAX_ACTIVATION_ITEMS = 1_000


def _limit(value: object, label: str) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_ACTIVATION_ITEMS:
        raise ValueError(f"{label} limit must be between 1 and {_MAX_ACTIVATION_ITEMS}")
    return value


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _json_object(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        decoded = json.loads(encoded)
    except (RecursionError, TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"{label} must be a JSON object")
    return _freeze(decoded)


@dataclass(frozen=True)
class RuntimeHead:
    record_id: str
    revision: int
    scope: str
    semantic_class: str
    sequence: int


@dataclass(frozen=True)
class PendingRuntimeWork:
    work_id: str
    kind: str
    state: str
    sequence: int | None


@dataclass(frozen=True)
class RuntimeCheckpoint:
    generation: int
    state: Mapping[str, Any]
    updated_at: str


@dataclass(frozen=True)
class ActivationSnapshot:
    identity: RuntimeEntity
    heads: tuple[RuntimeHead, ...]
    heads_complete: bool
    pending_work: tuple[PendingRuntimeWork, ...]
    pending_work_complete: bool
    checkpoint: RuntimeCheckpoint | None


@dataclass(frozen=True)
class MessageHandlingOutcome:
    """Validated local handler result; raw message payloads cannot construct this state."""

    result: Mapping[str, Any]
    requires_provider: bool = False

    def __post_init__(self) -> None:
        if type(self.requires_provider) is not bool:
            raise ValueError("requires_provider must be a boolean")
        object.__setattr__(self, "result", _json_object(self.result, "handler result"))


MessageHandler = Callable[[MessageReceipt], MessageHandlingOutcome]


def _default_handler(receipt: MessageReceipt) -> MessageHandlingOutcome:
    return MessageHandlingOutcome(result={"kind": receipt.envelope.kind.value})


class EntityRuntime:
    """A short-lived actor whose durable truth remains in ``RuntimeStore``."""

    def __init__(
        self,
        store: RuntimeStore,
        registry: RuntimeRegistry,
        messages: MessageService,
        address: RuntimeAddress,
        *,
        head_limit: int = 100,
        pending_limit: int = 100,
        handler: MessageHandler = _default_handler,
    ) -> None:
        if not isinstance(store, RuntimeStore):
            raise ValueError("EntityRuntime requires a RuntimeStore")
        if not isinstance(registry, RuntimeRegistry) or registry.store is not store:
            raise ValueError("EntityRuntime registry belongs to another store")
        if not isinstance(messages, MessageService) or messages.store is not store:
            raise ValueError("EntityRuntime message service belongs to another store")
        if messages.registry is not registry:
            raise ValueError("EntityRuntime message service uses another registry")
        if not isinstance(address, RuntimeAddress):
            raise ValueError("EntityRuntime requires a complete RuntimeAddress")
        if not callable(handler):
            raise ValueError("EntityRuntime handler must be callable")
        self.store = store
        self.registry = registry
        self.messages = messages
        self.address = address
        self.head_limit = _limit(head_limit, "head")
        self.pending_limit = _limit(pending_limit, "pending")
        self._handler = handler
        self._lock = threading.RLock()
        self._snapshot: ActivationSnapshot | None = None
        self._transient: dict[str, Any] = {}
        self._checkpoint_state: dict[str, object] = {
            "last_message_id": None,
            "last_message_state": None,
            "requires_provider": False,
        }

    @property
    def is_active(self) -> bool:
        return self._snapshot is not None

    @property
    def snapshot(self) -> ActivationSnapshot:
        if self._snapshot is None:
            raise ValueError("Runtime is not active")
        return self._snapshot

    @property
    def identity(self) -> RuntimeEntity:
        return self.snapshot.identity

    @property
    def heads(self) -> tuple[RuntimeHead, ...]:
        return self.snapshot.heads

    @property
    def heads_complete(self) -> bool:
        return self.snapshot.heads_complete

    @property
    def pending_work(self) -> tuple[PendingRuntimeWork, ...]:
        return self.snapshot.pending_work

    @property
    def pending_work_complete(self) -> bool:
        return self.snapshot.pending_work_complete

    @property
    def restored_checkpoint(self) -> RuntimeCheckpoint | None:
        return self.snapshot.checkpoint

    @property
    def transient(self) -> Mapping[str, Any]:
        return MappingProxyType(dict(self._transient))

    def activate(self) -> EntityRuntime:
        """Revalidate every acquisition and reconstruct bounded state only when cold."""
        with self._lock:
            with self.store.transaction() as database:
                identity = self.registry.require_registered_in_transaction(
                    database, self.address.runtime_id
                )
                if identity.address != self.address:
                    raise ValueError("Runtime address identity mismatch")
                if identity.state not in {"active", "dormant"}:
                    raise ValueError(f"Runtime is {identity.state}")
                if self._snapshot is not None:
                    self._snapshot = replace(self._snapshot, identity=identity)
                    return self
                loaded = self.store.load_runtime_state_in_transaction(
                    database,
                    self.address,
                    head_limit=self.head_limit,
                    pending_limit=self.pending_limit,
                )
            checkpoint_value = loaded["checkpoint"]
            checkpoint = None
            if isinstance(checkpoint_value, dict):
                checkpoint = RuntimeCheckpoint(
                    generation=checkpoint_value["generation"],
                    state=_freeze(checkpoint_value["state"]),
                    updated_at=checkpoint_value["updated_at"],
                )
                self._checkpoint_state = dict(checkpoint_value["state"])
            self._snapshot = ActivationSnapshot(
                identity=identity,
                heads=tuple(
                    RuntimeHead(
                        record_id=row["id"],
                        revision=row["revision"],
                        scope=row["scope"],
                        semantic_class=row["semantic_class"],
                        sequence=row["sequence"],
                    )
                    for row in loaded["heads"]
                ),
                heads_complete=loaded["heads_complete"],
                pending_work=tuple(
                    PendingRuntimeWork(
                        work_id=row["work_id"],
                        kind=row["kind"],
                        state=row["state"],
                        sequence=row["sequence"],
                    )
                    for row in loaded["pending_work"]
                ),
                pending_work_complete=loaded["pending_complete"],
                checkpoint=checkpoint,
            )
            return self

    def note_transient(self, name: str, value: object) -> None:
        """Attach process-local scratch state that is never checkpointed."""
        if not isinstance(name, str) or not name or name != name.strip():
            raise ValueError("Transient name must be nonempty")
        if not self.is_active:
            raise ValueError("Runtime is not active")
        self._transient[name] = _freeze(value)

    def handle_message(
        self,
        receipt: MessageReceipt,
        lease_owner: str,
        *,
        now_at: float,
    ) -> MessageReceipt:
        """Apply deterministic local work or stage a provider-required handoff."""
        if not self.is_active:
            raise ValueError("Runtime is not active")
        if not isinstance(receipt, MessageReceipt):
            raise ValueError("A claimed MessageReceipt is required")
        if receipt.state is not MessageState.PROCESSING:
            raise ValueError("Message must be claimed before runtime handling")
        if receipt.envelope.target != self.address:
            raise ValueError("Message target does not match the active runtime")
        if receipt.lease_owner != lease_owner:
            raise ValueError("Message lease owner does not match the runtime handler")
        if receipt.envelope.kind in {MessageKind.COMMAND, MessageKind.EDIT_REQUEST}:
            handled = self.messages.apply_local(
                receipt.envelope.message_id,
                lease_owner,
                now_at=now_at,
            )
        else:
            outcome = self._handler(receipt)
            if not isinstance(outcome, MessageHandlingOutcome):
                raise ValueError("Runtime handler must return MessageHandlingOutcome")
            handler_result = _thaw(outcome.result)
            if outcome.requires_provider:
                self.store.save_provider_work(
                    self.address,
                    receipt.envelope.message_id,
                    {
                        "digest": receipt.digest,
                        "envelope": receipt.envelope.as_dict(),
                        "handler_result": handler_result,
                        "requires_provider": True,
                    },
                )
                handled = self.messages.acknowledge(
                    receipt.envelope.message_id,
                    lease_owner,
                    {
                        "status": "requires-provider",
                        "requires_provider": True,
                        "work_message_id": receipt.envelope.message_id,
                        "handler_result": handler_result,
                    },
                    now_at=now_at,
                )
            else:
                handled = self.messages.acknowledge(
                    receipt.envelope.message_id,
                    lease_owner,
                    {
                        "status": "handled",
                        "kind": receipt.envelope.kind.value,
                        "handler_result": handler_result,
                    },
                    now_at=now_at,
                )
        requires_provider = bool(
            handled.result is not None and handled.result.get("requires_provider") is True
        )
        self._checkpoint_state = {
            "last_message_id": handled.envelope.message_id,
            "last_message_state": handled.state.value,
            "requires_provider": requires_provider,
        }
        return handled

    def checkpoint(self) -> RuntimeCheckpoint:
        """Persist current resumable actor metadata before release."""
        if not self.is_active:
            raise ValueError("Runtime is not active")
        saved = self.store.save_runtime_checkpoint(self.address, self._checkpoint_state)
        return RuntimeCheckpoint(
            generation=saved["generation"],
            state=_freeze(saved["state"]),
            updated_at=saved["updated_at"],
        )

    def deactivate(self) -> RuntimeCheckpoint:
        """Checkpoint first; failed persistence deliberately leaves the actor active."""
        with self._lock:
            saved = self.checkpoint()
            self._snapshot = None
            self._transient.clear()
            return saved


class RuntimeManager:
    """Per-process activation cache keyed only by complete runtime address."""

    def __init__(
        self,
        store: RuntimeStore,
        registry: RuntimeRegistry,
        messages: MessageService,
        *,
        head_limit: int = 100,
        pending_limit: int = 100,
        handler: MessageHandler = _default_handler,
    ) -> None:
        if not isinstance(store, RuntimeStore):
            raise ValueError("RuntimeManager requires a RuntimeStore")
        if not isinstance(registry, RuntimeRegistry) or registry.store is not store:
            raise ValueError("RuntimeManager registry belongs to another store")
        if not isinstance(messages, MessageService) or messages.store is not store:
            raise ValueError("RuntimeManager message service belongs to another store")
        if messages.registry is not registry:
            raise ValueError("RuntimeManager message service uses another registry")
        if not callable(handler):
            raise ValueError("RuntimeManager handler must be callable")
        self.store = store
        self.registry = registry
        self.messages = messages
        self.head_limit = _limit(head_limit, "head")
        self.pending_limit = _limit(pending_limit, "pending")
        self.handler = handler
        self._actors: dict[RuntimeAddress, EntityRuntime] = {}
        self._acquisitions: dict[RuntimeAddress, int] = {}
        self._lock = threading.RLock()
        self.store.ensure_runtime_state_schema()

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._actors)

    def activate(self, address: RuntimeAddress) -> EntityRuntime:
        if not isinstance(address, RuntimeAddress):
            raise ValueError("A complete RuntimeAddress is required")
        self.store._address(address)
        with self._lock:
            current = self._actors.get(address)
            if current is not None:
                current.activate()
                self._acquisitions[address] += 1
                return current
            runtime = EntityRuntime(
                self.store,
                self.registry,
                self.messages,
                address,
                head_limit=self.head_limit,
                pending_limit=self.pending_limit,
                handler=self.handler,
            ).activate()
            self._actors[address] = runtime
            self._acquisitions[address] = 1
            return runtime

    def release(self, address: RuntimeAddress) -> None:
        if not isinstance(address, RuntimeAddress):
            raise ValueError("A complete RuntimeAddress is required")
        self.store._address(address)
        with self._lock:
            runtime = self._actors.get(address)
            if runtime is None:
                return
            acquisitions = self._acquisitions[address]
            if acquisitions > 1:
                self._acquisitions[address] = acquisitions - 1
                return
            runtime.deactivate()
            del self._actors[address]
            del self._acquisitions[address]


__all__ = [
    "ActivationSnapshot",
    "EntityRuntime",
    "MessageHandler",
    "MessageHandlingOutcome",
    "PendingRuntimeWork",
    "RuntimeCheckpoint",
    "RuntimeHead",
    "RuntimeManager",
]
