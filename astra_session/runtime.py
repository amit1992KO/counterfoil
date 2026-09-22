"""Lazy, reconstructable actors for replica-local Evergreen runtimes."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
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
        self.store = store
        self.registry = registry
        self.messages = messages
        self.address = address
        self.head_limit = _limit(head_limit, "head")
        self.pending_limit = _limit(pending_limit, "pending")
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
        """Reconstruct only this address's bounded current state."""
        with self._lock:
            if self._snapshot is not None:
                return self
            with self.store.transaction() as database:
                identity = self.registry.require_registered_in_transaction(
                    database, self.address.runtime_id
                )
                if identity.address != self.address:
                    raise ValueError("Runtime address identity mismatch")
                if identity.state not in {"active", "dormant"}:
                    raise ValueError(f"Runtime is {identity.state}")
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
        payload = receipt.envelope.payload
        if payload.get("requires_provider") is True:
            self.store.save_provider_work(
                self.address,
                receipt.envelope.message_id,
                {
                    "digest": receipt.digest,
                    "envelope": receipt.envelope.as_dict(),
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
                },
                now_at=now_at,
            )
        elif receipt.envelope.kind in {MessageKind.COMMAND, MessageKind.EDIT_REQUEST}:
            handled = self.messages.apply_local(
                receipt.envelope.message_id,
                lease_owner,
                now_at=now_at,
            )
        else:
            handled = self.messages.acknowledge(
                receipt.envelope.message_id,
                lease_owner,
                {"status": "handled", "kind": receipt.envelope.kind.value},
                now_at=now_at,
            )
        self._checkpoint_state = {
            "last_message_id": handled.envelope.message_id,
            "last_message_state": handled.state.value,
            "requires_provider": payload.get("requires_provider") is True,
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
    ) -> None:
        if not isinstance(store, RuntimeStore):
            raise ValueError("RuntimeManager requires a RuntimeStore")
        if not isinstance(registry, RuntimeRegistry) or registry.store is not store:
            raise ValueError("RuntimeManager registry belongs to another store")
        if not isinstance(messages, MessageService) or messages.store is not store:
            raise ValueError("RuntimeManager message service belongs to another store")
        if messages.registry is not registry:
            raise ValueError("RuntimeManager message service uses another registry")
        self.store = store
        self.registry = registry
        self.messages = messages
        self.head_limit = _limit(head_limit, "head")
        self.pending_limit = _limit(pending_limit, "pending")
        self._actors: dict[RuntimeAddress, EntityRuntime] = {}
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
                return current.activate()
            runtime = EntityRuntime(
                self.store,
                self.registry,
                self.messages,
                address,
                head_limit=self.head_limit,
                pending_limit=self.pending_limit,
            ).activate()
            self._actors[address] = runtime
            return runtime

    def release(self, address: RuntimeAddress) -> None:
        if not isinstance(address, RuntimeAddress):
            raise ValueError("A complete RuntimeAddress is required")
        self.store._address(address)
        with self._lock:
            runtime = self._actors.get(address)
            if runtime is None:
                return
            runtime.deactivate()
            del self._actors[address]


__all__ = [
    "ActivationSnapshot",
    "EntityRuntime",
    "PendingRuntimeWork",
    "RuntimeCheckpoint",
    "RuntimeHead",
    "RuntimeManager",
]
