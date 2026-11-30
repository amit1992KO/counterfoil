"""Bounded target-attributed retrieval and exact named-use gates."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from typing import Any

from .runtime_contracts import (
    AttributedInputPin,
    ProjectionSourceKind,
    RequirementBoundary,
    RetrievalPage,
    RuntimeAddress,
    SupplementReceipt,
    UseDecision,
)
from .runtime_store import RuntimePage, RuntimeReadView


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _limit(value: object, label: str = "limit", maximum: int = 1_000) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{label} must be between 1 and {maximum}")
    return value


def _encode_cursor(context: dict[str, object], inner: str) -> str:
    encoded = _canonical({**context, "inner": inner}).encode("utf-8")
    return base64.urlsafe_b64encode(encoded).decode("ascii")


def _decode_cursor(cursor: str | None, context: dict[str, object]) -> str | None:
    if cursor is None:
        return None
    if not isinstance(cursor, str) or not cursor or len(cursor) > 8_000:
        raise ValueError("Invalid retrieval cursor")
    try:
        raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
        decoded = json.loads(raw)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid retrieval cursor") from exc
    if not isinstance(decoded, dict) or decoded != {**context, "inner": decoded.get("inner")}:
        raise ValueError("Retrieval cursor does not match this operation")
    inner = decoded.get("inner")
    if not isinstance(inner, str) or not inner:
        raise ValueError("Invalid retrieval cursor")
    return inner


def _record_pin(address: RuntimeAddress, record: dict[str, Any]) -> AttributedInputPin:
    return AttributedInputPin(
        address,
        ProjectionSourceKind.RECORD,
        record["id"],
        record["revision"],
        _digest(record),
    )


class RetrievalService:
    def __init__(self, view: RuntimeReadView):
        if not isinstance(view, RuntimeReadView):
            raise ValueError("RetrievalService requires a RuntimeReadView")
        if view.address != view.governing_address:
            raise ValueError("RetrievalService must start from the governing view")
        self.view = view

    def _target(self, target: RuntimeAddress, operation: str) -> RuntimeReadView:
        if not isinstance(target, RuntimeAddress):
            raise ValueError("A complete target runtime is required")
        if (target.project_id, target.replica_id) != (
            self.view.address.project_id,
            self.view.address.replica_id,
        ):
            raise ValueError("Retrieval target must be in the governing project replica")
        return (
            self.view
            if target == self.view.address
            else self.view.for_target(target, operation)
        )

    def _context(
        self,
        operation: str,
        target: RuntimeAddress,
        limit: int,
        **fields: object,
    ) -> dict[str, object]:
        return {
            "schema": "counterfoil-retrieval-cursor-v1",
            "operation": operation,
            "governing": self.view.governing_address.as_dict(),
            "target": target.as_dict(),
            "invocation_id": self.view.principal.invocation_id,
            "limit": limit,
            **fields,
        }

    def _page(
        self,
        target: RuntimeAddress,
        result: RuntimePage,
        context: dict[str, object],
        source_kind: ProjectionSourceKind,
    ) -> RetrievalPage:
        pins: list[AttributedInputPin] = []
        for item in result.items:
            if source_kind is ProjectionSourceKind.RECORD:
                pins.append(_record_pin(target, item))
            else:
                sequence = item["sequence"]
                pins.append(
                    AttributedInputPin(
                        target,
                        source_kind,
                        f"relationship:{sequence}",
                        sequence,
                        _digest(item),
                    )
                )
        cursor = (
            None if result.next_cursor is None else _encode_cursor(context, result.next_cursor)
        )
        return RetrievalPage(
            governing_runtime=self.view.governing_address,
            target_runtime=target,
            items=result.items,
            next_cursor=cursor,
            complete=result.complete,
            source_revisions=tuple(pins),
            limits={"page_items": context["limit"], "bounded": True},
        )

    def get_record(self, target: RuntimeAddress, record_id: str) -> RetrievalPage:
        target_view = self._target(target, "get")
        record = target_view.get_record_head(record_id)
        items = () if record is None else (record,)
        pins = () if record is None else (_record_pin(target, record),)
        return RetrievalPage(
            self.view.governing_address,
            target,
            items,
            None,
            True,
            pins,
            {"page_items": 1, "bounded": True, "missing_is_not_inaccessibility_proof": True},
        )

    def page_history(
        self,
        target: RuntimeAddress,
        record_id: str,
        cursor: str | None,
        limit: int,
    ) -> RetrievalPage:
        limit = _limit(limit)
        context = self._context("history", target, limit, record_id=record_id)
        inner = _decode_cursor(cursor, context)
        result = self._target(target, "history").page_history(record_id, inner, limit)
        return self._page(target, result, context, ProjectionSourceKind.RECORD)

    def page_relationships(
        self,
        target: RuntimeAddress,
        cursor: str | None,
        limit: int,
        *,
        kind: str | None = None,
    ) -> RetrievalPage:
        limit = _limit(limit)
        context = self._context("relationships", target, limit, kind=kind)
        inner = _decode_cursor(cursor, context)
        result = self._target(target, "relationships").page_edges(inner, limit, kind)
        return self._page(target, result, context, ProjectionSourceKind.RELATIONSHIP)

    def search_page(
        self,
        target: RuntimeAddress,
        query: str,
        cursor: str | None,
        limit: int,
    ) -> RetrievalPage:
        limit = _limit(limit)
        if not isinstance(query, str) or query.count(":") != 1:
            raise ValueError("Runtime search query must be one exact field:value expression")
        field, value = query.split(":", 1)
        if field not in {"record_id", "semantic_class", "kind"}:
            raise ValueError("Full-text search is unsupported; use an exact indexed field")
        context = self._context("search", target, limit, query=query)
        inner = _decode_cursor(cursor, context)
        result = self._target(target, "search").search_records(field, value, inner, limit)
        return self._page(target, result, context, ProjectionSourceKind.RECORD)

    def complete_staged_read(
        self,
        projection_id: str,
        use_name: str,
        *,
        byte_budget: int,
    ) -> SupplementReceipt:
        byte_budget = _limit(byte_budget, "byte budget", 2_000_000)
        built = self.view.get_projection(projection_id)
        pins = tuple(
            item.pin
            for item in built.receipt.inputs
            if item.boundary is RequirementBoundary.USE_REQUIRED
            and item.use_name == use_name
            and not item.selected
            and item.reason_code == "omitted-use-required-overflow"
        )
        if not pins:
            raise ValueError("Named use has no pending staged requirements")
        records = [self.view.read_attributed_record(pin) for pin in pins]
        content = (
            "COUNTERFOIL_CONTEXT_SUPPLEMENT_V1\n"
            + "\n".join(
                _canonical(
                    {
                        "source": pin.as_dict(),
                        "content": record,
                        "authority": "information-only",
                    }
                )
                for pin, record in zip(pins, records, strict=True)
            )
            + "\n"
        )
        if len(content.encode("utf-8")) > byte_budget:
            raise ValueError("Supplement is incomplete at the declared byte budget")
        requirement_set_digest = _digest([pin.as_dict() for pin in pins])
        return self.view.persist_supplement(
            projection_id,
            use_name,
            requirement_set_digest,
            pins,
            content,
        )


class UseGate:
    def __init__(self, view: RuntimeReadView):
        if not isinstance(view, RuntimeReadView) or view.address != view.governing_address:
            raise ValueError("UseGate requires the governing RuntimeReadView")
        self.view = view

    def check(
        self,
        invocation_id: str,
        use_name: str,
        projection_id: str | None = None,
    ) -> UseDecision:
        if invocation_id != self.view.principal.invocation_id:
            raise ValueError("Invocation does not match the saved principal")
        built = (
            self.view.latest_projection(invocation_id)
            if projection_id is None
            else self.view.get_projection(projection_id)
        )
        required = tuple(
            item
            for item in built.receipt.inputs
            if item.boundary is RequirementBoundary.USE_REQUIRED
            and item.use_name == use_name
            and item.reason_code != "omitted-not-applicable"
        )
        pins = tuple(
            item.pin
            for item in required
            if not item.selected and item.reason_code == "omitted-use-required-overflow"
        )
        requirement_set_digest = _digest([pin.as_dict() for pin in pins])
        supplement = (
            None
            if not pins
            else self.view.supplement_for_use(
                built.receipt.projection_id,
                use_name,
                requirement_set_digest,
            )
        )
        blockers = tuple(pin.source_id for pin in pins)
        if supplement is not None and (
            supplement.requirement_set_digest != requirement_set_digest
            or supplement.source_revisions != pins
            or _digest([pin.as_dict() for pin in supplement.source_revisions])
            != requirement_set_digest
        ):
            raise ValueError("Stored supplement does not match the exact requirement set")
        stale = self.view.stale_named_use_requirements(
            built.receipt.projection_id,
            use_name,
        )
        if stale:
            return UseDecision(
                "stale-required",
                invocation_id,
                built.receipt.projection_id,
                use_name,
                stale,
                "Build a fresh projection and repeat any required staged read.",
            )
        if pins and supplement is None:
            return UseDecision(
                "missing-required",
                invocation_id,
                built.receipt.projection_id,
                use_name,
                blockers,
                "Complete the exact staged read for this named use.",
            )
        return UseDecision(
            "allowed",
            invocation_id,
            built.receipt.projection_id,
            use_name,
            (),
            None,
        )


__all__ = ["RetrievalService", "UseGate"]
