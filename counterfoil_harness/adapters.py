"""Model-neutral proposal interface. A prompt adapter is not an authority boundary."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from .kernel import Harness, Record, Ref, Store, canonical


@dataclass(frozen=True)
class Proposal:
    body_json: str
    expected_revision: int
    idempotency_key: str
    read_versions: tuple[Ref, ...]

    @classmethod
    def create(
        cls,
        body: dict[str, Any],
        *,
        expected: int,
        key: str,
        reads: tuple[Ref, ...],
    ) -> Proposal:
        return cls(canonical(body), expected, key, reads)


class Reasoner(Protocol):
    """Provider implements reasoning; the host validates proposed records."""

    def propose(self, capsule: dict[str, Any]) -> tuple[Proposal, ...]: ...


def step(
    store: Store,
    work_id: str,
    reasoner: Reasoner,
    *,
    max_proposals: int = 8,
) -> tuple[Record, ...]:
    """One bounded turn; committed prefixes survive failure or interruption.

    This is not an atomic multi-record proposal batch. A host must retain each
    proposal's key when retrying, inspect accepted writes, and reconcile conflicts.
    """
    if type(max_proposals) is not int or max_proposals < 1:
        raise ValueError("max_proposals must be positive")
    capsule = Harness(store).capsule(work_id)
    proposals = reasoner.propose(capsule)
    if len(proposals) > max_proposals:
        raise ValueError("Reasoner exceeded this turn's proposal budget")
    for proposal in proposals:
        if json.loads(proposal.body_json).get("work_id") != work_id:
            raise ValueError("Proposal cannot change a different work capsule")
    accepted = []
    for proposal in proposals:
        accepted.append(
            store.commit(
                json.loads(proposal.body_json),
                expected=proposal.expected_revision,
                key=proposal.idempotency_key,
                read_versions=proposal.read_versions,
            )
        )
    return tuple(accepted)
