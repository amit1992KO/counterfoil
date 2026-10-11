"""Bounded replica-local drainage for durable Evergreen runtime mailboxes."""

from __future__ import annotations

import math
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from .runtime import RuntimeManager
from .runtime_contracts import MessageState
from .runtime_messages import MessageReceipt, MessageService

_MAX_DRAIN_LIMIT = 1_000
_TERMINAL_STATES = frozenset({MessageState.RESOLVED, MessageState.REFUSED, MessageState.FAILED})


def _limit(value: object) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_DRAIN_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_DRAIN_LIMIT}")
    return value


@dataclass(frozen=True)
class DrainReceipt:
    project_id: str
    replica_id: str
    limit: int
    processed: int
    receipts: tuple[MessageReceipt, ...]
    provider_required: tuple[str, ...]
    recovered: bool

    @property
    def claimed_count(self) -> int:
        return self.processed

    @property
    def terminal_count(self) -> int:
        return sum(receipt.state in _TERMINAL_STATES for receipt in self.receipts)

    @property
    def pending_count(self) -> int:
        return sum(receipt.state is MessageState.PENDING for receipt in self.receipts)


class RuntimeScheduler:
    """Drain only the durable pending index for one ``RuntimeStore`` replica."""

    def __init__(
        self,
        manager: RuntimeManager,
        messages: MessageService | None = None,
        *,
        lease_owner: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not isinstance(manager, RuntimeManager):
            raise ValueError("RuntimeScheduler requires a RuntimeManager")
        selected_messages = manager.messages if messages is None else messages
        if (
            not isinstance(selected_messages, MessageService)
            or selected_messages is not manager.messages
            or selected_messages.store is not manager.store
        ):
            raise ValueError("RuntimeScheduler message service belongs to another manager")
        if lease_owner is None:
            lease_owner = f"scheduler:{uuid.uuid4()}"
        if not isinstance(lease_owner, str) or not lease_owner or len(lease_owner) > 160:
            raise ValueError("Invalid scheduler lease owner")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.manager = manager
        self.messages = selected_messages
        self.lease_owner = lease_owner
        self._clock = clock

    def _now(self) -> float:
        observed = self._clock()
        if type(observed) not in {int, float} or not math.isfinite(observed) or observed < 0:
            raise ValueError("Trusted scheduler clock must return a nonnegative timestamp")
        return float(observed)

    def drain(self, limit: int = 100) -> DrainReceipt:
        return self._drain(_limit(limit), recovered=False)

    def recover(self) -> DrainReceipt:
        """Resume pre-claim and expired-lease work from this replica's pending index."""
        return self._drain(100, recovered=True)

    def _drain(self, limit: int, *, recovered: bool) -> DrainReceipt:
        receipts: list[MessageReceipt] = []
        provider_required: list[str] = []
        for _ in range(limit):
            observed = self._now()
            claimed = self.messages.claim_next(self.lease_owner, now_at=observed)
            if claimed is None:
                break
            runtime = self.manager.activate(claimed.envelope.target)
            try:
                handled = runtime.handle_message(
                    claimed,
                    self.lease_owner,
                    now_at=observed,
                    clock=self._now,
                )
            finally:
                self.manager.release(claimed.envelope.target)
            result = handled.result
            if result is not None and result.get("requires_provider") is True:
                provider_required.append(handled.envelope.message_id)
            receipts.append(handled)
        return DrainReceipt(
            project_id=self.manager.store.project_id,
            replica_id=self.manager.store.replica_id,
            limit=limit,
            processed=len(receipts),
            receipts=tuple(receipts),
            provider_required=tuple(provider_required),
            recovered=recovered,
        )


__all__ = ["DrainReceipt", "RuntimeScheduler"]
