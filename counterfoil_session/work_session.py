"""Immutable values and state rules for one managed work attempt.

This module validates lifecycle evidence. It does not perform Git operations or
claim that a transition's external side effects occurred.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .git_workspace import RepositorySnapshot

EVENT_SCHEMA = "counterfoil-work-session-event-v1"
GENESIS_DIGEST = "0" * 64
MAX_PAYLOAD_BYTES = 65_536
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_PROJECT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_RETRY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REF = re.compile(r"refs/heads/[A-Za-z0-9._/+\-]+\Z")
_REMOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_UTC_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:\+00:00|Z)\Z")


class WorkSessionState(StrEnum):
    PLANNED = "planned"
    PROVISIONING = "provisioning"
    ACTIVE = "active"
    QUIESCING = "quiescing"
    READY = "ready"
    INTEGRATING = "integrating"
    CANDIDATE_READY = "candidate-ready"
    PUBLISHING = "publishing"
    INTEGRATED_LOCAL = "integrated-local"
    FINISHED = "finished"
    ABANDONED = "abandoned"


_TRANSITIONS: dict[WorkSessionState, frozenset[WorkSessionState]] = {
    WorkSessionState.PLANNED: frozenset({WorkSessionState.PROVISIONING}),
    WorkSessionState.PROVISIONING: frozenset({WorkSessionState.ACTIVE}),
    WorkSessionState.ACTIVE: frozenset({WorkSessionState.QUIESCING}),
    WorkSessionState.QUIESCING: frozenset({WorkSessionState.READY}),
    WorkSessionState.READY: frozenset({WorkSessionState.INTEGRATING}),
    WorkSessionState.INTEGRATING: frozenset({WorkSessionState.CANDIDATE_READY}),
    WorkSessionState.CANDIDATE_READY: frozenset(
        {WorkSessionState.PUBLISHING, WorkSessionState.INTEGRATED_LOCAL}
    ),
    WorkSessionState.PUBLISHING: frozenset({WorkSessionState.INTEGRATED_LOCAL}),
    WorkSessionState.INTEGRATED_LOCAL: frozenset({WorkSessionState.FINISHED}),
    WorkSessionState.FINISHED: frozenset(),
    WorkSessionState.ABANDONED: frozenset(),
}
_BLOCKERS = frozenset({"blocked-active", "blocked-checks", "blocked-conflict", "stale"})
MANAGED_LAUNCH_PHASES = (
    "work-session-started",
    "loadout-pinned",
    "launch-reserved",
    "launch-rendered",
    "spawn-requested",
    "provider-spawned",
)
_AUXILIARY = frozenset(
    {
        "start-plan",
        "provision-intent",
        "checkout",
        "launch-association",
        "quiescence",
        *MANAGED_LAUNCH_PHASES,
        "spawn-failed",
        "frozen-work-head",
        "check-result",
        "integration-candidate",
        "candidate-intent",
        "candidate-created",
        "finish-intent",
        "local-integration-intent",
        "local-integration",
        "remote-publication",
        "finish-receipt",
        "blocker-cleared",
        "recovery-required",
        "recovered",
        "cleanup",
    }
)
EVENT_KINDS = frozenset(state.value for state in WorkSessionState) | _BLOCKERS | _AUXILIARY
_IDENTITY_FIELDS = frozenset(
    {
        "work_session_id",
        "project_id",
        "project_path",
        "work_ref",
        "integration_ref",
        "publication",
        "remote",
    }
)
_INTERNAL_IDENTITY_FIELDS = _IDENTITY_FIELDS | frozenset(
    {
        "schema",
        "project_kind",
        "root_policy_digest",
        "root_manifest_sha256",
        "declaration_sha256",
        "work_sha256",
        "replica_id",
    }
)
_EVENT_FIELDS = frozenset(
    {
        "schema",
        "work_session_id",
        "sequence",
        "previous_digest",
        "revision",
        "kind",
        "request_digest",
        "retry_key",
        "at",
        "payload",
        "digest",
    }
)


def valid_work_session_id(value: object) -> bool:
    """The same bounded ID is accepted by saved-session binding and the journal."""
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


@dataclass(frozen=True)
class StartPlan:
    """A write-free, canonical compare-and-swap proposal for one start."""

    project_id: str
    work_ref: str
    work_sha256: str
    policy_digest: str
    publication: str
    remote: str | None
    retry_key: str
    work_session_id: str
    branch_ref: str
    worktree_path: str
    state_root: str
    repository: RepositorySnapshot
    findings: tuple[str, ...]
    digest: str
    project_kind: str = "main"
    root_project_id: str | None = None
    source_pins: dict[str, dict[str, str | int]] | None = None
    replica_id: str | None = None

    @property
    def root_policy_digest(self) -> str:
        return self.policy_digest

    @property
    def root_manifest_sha256(self) -> str | None:
        if self.source_pins is None:
            return None
        return str(self.source_pins["root_manifest"]["sha256"])

    @property
    def declaration_sha256(self) -> str | None:
        if self.source_pins is None:
            return None
        return str(self.source_pins["declaration"]["sha256"])

    @property
    def ready(self) -> bool:
        return not self.findings

    def as_dict(self) -> dict[str, Any]:
        value = {
            "schema": (
                "counterfoil-work-session-start-plan-v2"
                if self.project_kind == "internal"
                else "counterfoil-work-session-start-plan-v1"
            ),
            "project_id": self.project_id,
            "work_ref": self.work_ref,
            "work_sha256": self.work_sha256,
            "policy_digest": self.policy_digest,
            "publication": self.publication,
            "remote": self.remote,
            "retry_key": self.retry_key,
            "work_session_id": self.work_session_id,
            "branch_ref": self.branch_ref,
            "worktree_path": self.worktree_path,
            "state_root": self.state_root,
            "repository": self.repository.as_dict(),
            "findings": list(self.findings),
            "ready": self.ready,
            "digest": self.digest,
        }
        if self.project_kind == "internal":
            value.update(
                project_kind=self.project_kind,
                root_project_id=self.root_project_id,
                root_policy_digest=self.policy_digest,
                source_pins=self.source_pins,
                replica_id=self.replica_id,
            )
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> StartPlan:
        from .git_workspace import RepositorySnapshot

        value = _thaw_json(value)
        schema = value.get("schema")
        if schema not in {
            "counterfoil-work-session-start-plan-v1",
            "counterfoil-work-session-start-plan-v2",
        }:
            raise ValueError("Invalid start plan schema")
        if schema.endswith("v2") and (
            value.get("project_kind") != "internal"
            or not isinstance(value.get("source_pins"), dict)
            or not isinstance(value.get("replica_id"), str)
        ):
            raise ValueError("Invalid internal start plan")
        digest = value["digest"]
        canonical = _canonical({key: item for key, item in value.items() if key != "digest"})
        if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != digest:
            raise ValueError("Start plan digest differs from journaled bytes")
        return cls(
            value["project_id"],
            value["work_ref"],
            value["work_sha256"],
            value["policy_digest"],
            value["publication"],
            value["remote"],
            value["retry_key"],
            value["work_session_id"],
            value["branch_ref"],
            value["worktree_path"],
            value["state_root"],
            RepositorySnapshot.from_dict(dict(value["repository"])),
            tuple(value["findings"]),
            digest,
            value.get("project_kind", "main"),
            value.get("root_project_id"),
            value.get("source_pins"),
            value.get("replica_id"),
        )


@dataclass(frozen=True)
class StartReceipt:
    """Published identities and evidence; no provider execution is implied."""

    work_session_id: str
    saved_session_id: str
    project_id: str
    work_ref: str
    worktree_path: str
    checkout_device: int
    checkout_inode: int
    common_dir: str
    common_device: int
    common_inode: int
    branch_ref: str
    base_oid: str
    head_oid: str
    replica_id: str
    policy_digest: str
    publication: str
    remote: str | None
    plan_digest: str
    project_kind: str = "main"
    root_policy_digest: str | None = None
    root_manifest_sha256: str | None = None
    declaration_sha256: str | None = None
    work_sha256: str | None = None

    def as_dict(self) -> dict[str, Any]:
        fields = dict(self.__dict__)
        if self.project_kind == "main":
            for key in (
                "project_kind",
                "root_policy_digest",
                "root_manifest_sha256",
                "declaration_sha256",
                "work_sha256",
            ):
                fields.pop(key)
        return {
            "schema": (
                "counterfoil-work-session-start-receipt-v2"
                if self.project_kind == "internal"
                else "counterfoil-work-session-start-receipt-v1"
            ),
            **fields,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> StartReceipt:
        if value.get("schema") not in {
            "counterfoil-work-session-start-receipt-v1",
            "counterfoil-work-session-start-receipt-v2",
        }:
            raise ValueError("Invalid start receipt schema")
        if value["schema"].endswith("v2") and (
            value.get("project_kind") != "internal"
            or not isinstance(value.get("root_policy_digest"), str)
            or not isinstance(value.get("root_manifest_sha256"), str)
            or not isinstance(value.get("declaration_sha256"), str)
            or not isinstance(value.get("work_sha256"), str)
        ):
            raise ValueError("Invalid internal start receipt")
        return cls(**{key: item for key, item in value.items() if key != "schema"})


@dataclass(frozen=True)
class FinishPlan:
    """Exact checked candidate and repository/lifecycle pins for publication."""

    work_session_id: str
    project_id: str
    project_kind: str
    replica_id: str
    saved_session_id: str
    state_root: str
    worktree_path: str
    work_head: str
    main_oid: str
    remote_oid: str | None
    candidate_path: str | None
    candidate_oid: str | None
    candidate_tree: str | None
    publication: str
    remote: str | None
    integration_ref: str
    policy_digest: str
    assessment: dict[str, Any] | None
    checks: tuple[dict[str, Any], ...]
    findings: tuple[str, ...]
    revision: int
    digest: str

    @property
    def ready(self) -> bool:
        return not self.findings and self.candidate_oid is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "counterfoil-work-session-finish-plan-v1",
            **{
                key: _thaw_json(value)
                for key, value in self.__dict__.items()
                if key != "digest"
            },
            "checks": [_thaw_json(check) for check in self.checks],
            "findings": list(self.findings),
            "ready": self.ready,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> FinishPlan:
        if value.get("schema") != "counterfoil-work-session-finish-plan-v1":
            raise ValueError("Invalid finish plan schema")
        body = {key: item for key, item in value.items() if key != "digest"}
        if hashlib.sha256(_canonical(body).encode()).hexdigest() != value.get("digest"):
            raise ValueError("Finish plan digest mismatch")
        if body.get("ready") != (not body["findings"] and body["candidate_oid"] is not None):
            raise ValueError("Finish plan readiness mismatch")
        fields = {key: item for key, item in value.items() if key not in {"schema", "ready"}}
        fields["checks"] = tuple(fields["checks"])
        fields["findings"] = tuple(fields["findings"])
        return cls(**fields)


@dataclass(frozen=True)
class FinishReceipt:
    work_session_id: str
    project_id: str
    candidate_oid: str
    candidate_tree: str
    local_oid: str
    remote_oid: str | None
    remote_proven: bool
    publication: str
    integration_ref: str
    work_head: str
    plan_digest: str
    disclosure: str
    digest: str

    def as_dict(self) -> dict[str, Any]:
        return {"schema": "counterfoil-work-session-finish-receipt-v1", **self.__dict__}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> FinishReceipt:
        if value.get("schema") != "counterfoil-work-session-finish-receipt-v1":
            raise ValueError("Invalid finish receipt schema")
        fields = {key: item for key, item in value.items() if key != "schema"}
        digest = fields.pop("digest")
        if hashlib.sha256(_canonical(fields).encode()).hexdigest() != digest:
            raise ValueError("Finish receipt digest mismatch")
        return cls(**fields, digest=digest)


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _bounded_text(value: object, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError(f"Invalid {label}")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"Invalid {label}")
    return value


def _freeze_json(value: Any, depth: int = 0) -> Any:
    if depth > 16:
        raise ValueError("Lifecycle payload nesting exceeds limit")
    if value is None or type(value) in {str, bool, int}:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str or not key or len(key) > 200:
                raise ValueError("Invalid lifecycle payload key")
            result[key] = _freeze_json(item, depth + 1)
        return MappingProxyType(result)
    if type(value) in {list, tuple}:
        if len(value) > 4096:
            raise ValueError("Lifecycle payload array exceeds limit")
        return tuple(_freeze_json(item, depth + 1) for item in value)
    raise ValueError("Lifecycle payload must contain JSON values")


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


@dataclass(frozen=True)
class WorkSessionIdentity:
    work_session_id: str
    project_id: str
    project_path: str
    work_ref: str
    integration_ref: str
    publication: str
    remote: str | None = None
    project_kind: str = "main"
    root_policy_digest: str | None = None
    root_manifest_sha256: str | None = None
    declaration_sha256: str | None = None
    work_sha256: str | None = None
    replica_id: str | None = None

    def __post_init__(self) -> None:
        if not valid_work_session_id(self.work_session_id):
            raise ValueError("Invalid work-session ID")
        if not isinstance(self.project_id, str) or not _PROJECT_ID.fullmatch(self.project_id):
            raise ValueError("Invalid work-session project ID")
        path = _bounded_text(self.project_path, "work-session project path", 4096)
        if not Path(path).is_absolute() or ".." in Path(path).parts or path == "/":
            raise ValueError("Work-session project path must be exact and absolute")
        _bounded_text(self.work_ref, "work reference", 500)
        if (
            not isinstance(self.integration_ref, str)
            or len(self.integration_ref) > 255
            or not _REF.fullmatch(self.integration_ref)
        ):
            raise ValueError("Invalid integration ref")
        branch = self.integration_ref.removeprefix("refs/heads/")
        if (
            ".." in branch
            or "//" in branch
            or any(
                not part or part.startswith((".", "-")) or part.endswith((".", ".lock"))
                for part in branch.split("/")
            )
        ):
            raise ValueError("Invalid integration ref")
        if not isinstance(self.publication, str) or self.publication not in {
            "local-only",
            "remote-required",
        }:
            raise ValueError("Invalid publication policy")
        if self.publication == "local-only" and self.remote is not None:
            raise ValueError("Local-only work session cannot name a remote")
        if self.publication == "remote-required" and (
            not isinstance(self.remote, str) or not _REMOTE.fullmatch(self.remote)
        ):
            raise ValueError("Remote-required work session needs a remote")
        if self.remote is not None and (
            ".." in self.remote or self.remote.endswith((".", ".lock"))
        ):
            raise ValueError("Invalid work-session remote")
        if self.project_kind not in {"main", "internal"}:
            raise ValueError("Invalid work-session project kind")
        if self.project_kind == "internal" and any(
            not isinstance(value, str) or not value
            for value in (
                self.root_policy_digest,
                self.root_manifest_sha256,
                self.declaration_sha256,
                self.work_sha256,
                self.replica_id,
            )
        ):
            raise ValueError(
                "Internal work session needs pinned policy, declaration, and replica"
            )

    def as_dict(self) -> dict[str, Any]:
        value = {
            "work_session_id": self.work_session_id,
            "project_id": self.project_id,
            "project_path": self.project_path,
            "work_ref": self.work_ref,
            "integration_ref": self.integration_ref,
            "publication": self.publication,
            "remote": self.remote,
        }
        if self.project_kind == "internal":
            value.update(
                schema="counterfoil-work-session-identity-v2",
                project_kind=self.project_kind,
                root_policy_digest=self.root_policy_digest,
                root_manifest_sha256=self.root_manifest_sha256,
                declaration_sha256=self.declaration_sha256,
                work_sha256=self.work_sha256,
                replica_id=self.replica_id,
            )
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> WorkSessionIdentity:
        if type(value) is not dict or frozenset(value) not in {
            _IDENTITY_FIELDS,
            _INTERNAL_IDENTITY_FIELDS,
        }:
            raise ValueError("Invalid work-session identity fields")
        if "schema" in value:
            if value["schema"] != "counterfoil-work-session-identity-v2":
                raise ValueError("Invalid internal work-session identity schema")
            return cls(**{key: item for key, item in value.items() if key != "schema"})
        return cls(**value)


@dataclass(frozen=True)
class LifecycleEvent:
    schema: str
    work_session_id: str
    sequence: int
    previous_digest: str
    revision: int
    kind: str
    request_digest: str
    retry_key: str
    at: str
    payload: Mapping[str, Any] = field(compare=True)
    digest: str = field(compare=True)

    def __post_init__(self) -> None:
        if self.schema != EVENT_SCHEMA or not valid_work_session_id(self.work_session_id):
            raise ValueError("Invalid lifecycle event schema or identity")
        if type(self.sequence) is not int or self.sequence < 1 or self.sequence > 99_999_999:
            raise ValueError("Invalid lifecycle sequence")
        if type(self.revision) is not int or self.revision != self.sequence:
            raise ValueError("Invalid lifecycle revision")
        if not isinstance(self.previous_digest, str) or not _DIGEST.fullmatch(
            self.previous_digest
        ):
            raise ValueError("Invalid previous lifecycle digest")
        if not isinstance(self.kind, str) or self.kind not in EVENT_KINDS:
            raise ValueError("Invalid lifecycle event kind")
        if not isinstance(self.request_digest, str) or not _DIGEST.fullmatch(
            self.request_digest
        ):
            raise ValueError("Invalid lifecycle request digest")
        if not isinstance(self.retry_key, str) or not _RETRY_KEY.fullmatch(self.retry_key):
            raise ValueError("Invalid lifecycle retry key")
        if not isinstance(self.at, str) or not _UTC_TIME.fullmatch(self.at):
            raise ValueError("Lifecycle timestamp must be UTC")
        try:
            if datetime.fromisoformat(
                self.at.replace("Z", "+00:00")
            ).utcoffset() != UTC.utcoffset(None):
                raise ValueError("Lifecycle timestamp must be UTC")
        except ValueError as exc:
            raise ValueError("Invalid lifecycle timestamp") from exc
        if not isinstance(self.payload, Mapping):
            raise ValueError("Lifecycle payload must be an object")
        frozen = _freeze_json(self.payload)
        payload = _thaw_json(frozen)
        if len(_canonical(payload).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("Lifecycle payload exceeds byte bound")
        object.__setattr__(self, "payload", frozen)
        if not isinstance(self.digest, str) or not _DIGEST.fullmatch(self.digest):
            raise ValueError("Invalid lifecycle digest")
        if self.digest != self._computed_digest():
            raise ValueError("Lifecycle digest does not match event")

    def _without_digest(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "work_session_id": self.work_session_id,
            "sequence": self.sequence,
            "previous_digest": self.previous_digest,
            "revision": self.revision,
            "kind": self.kind,
            "request_digest": self.request_digest,
            "retry_key": self.retry_key,
            "at": self.at,
            "payload": _thaw_json(self.payload),
        }

    def _computed_digest(self) -> str:
        return hashlib.sha256(_canonical(self._without_digest()).encode("utf-8")).hexdigest()

    def as_dict(self) -> dict[str, Any]:
        return self._without_digest() | {"digest": self.digest}

    def to_json(self) -> str:
        return _canonical(self.as_dict())

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> LifecycleEvent:
        if type(value) is not dict or set(value) != _EVENT_FIELDS:
            raise ValueError("Invalid lifecycle event fields")
        return cls(**value)

    @classmethod
    def from_json(cls, value: str) -> LifecycleEvent:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid lifecycle event JSON") from exc
        event = cls.from_dict(parsed)
        if value != event.to_json():
            raise ValueError("Lifecycle event JSON is not canonical")
        return event

    @classmethod
    def new(
        cls,
        *,
        work_session_id: str,
        sequence: int,
        previous_digest: str,
        kind: str,
        request_digest: str,
        retry_key: str,
        payload: Mapping[str, Any],
        at: str | None = None,
    ) -> LifecycleEvent:
        fields = {
            "schema": EVENT_SCHEMA,
            "work_session_id": work_session_id,
            "sequence": sequence,
            "previous_digest": previous_digest,
            "revision": sequence,
            "kind": kind,
            "request_digest": request_digest,
            "retry_key": retry_key,
            "at": at or datetime.now(UTC).isoformat(),
            "payload": _thaw_json(_freeze_json(payload)),
        }
        digest = hashlib.sha256(_canonical(fields).encode("utf-8")).hexdigest()
        return cls(**fields, digest=digest)


@dataclass(frozen=True)
class WorkSessionView:
    identity: WorkSessionIdentity
    state: WorkSessionState
    revision: int
    events: tuple[LifecycleEvent, ...]
    blocker: str | None = None
    recovery_required: bool = False


def derive_view(events: Sequence[LifecycleEvent]) -> WorkSessionView:
    """Recompute the only authoritative state from an ordered digest chain."""
    if not events:
        raise ValueError("Work-session journal has no planned event")
    first = events[0]
    if first.kind != WorkSessionState.PLANNED.value or set(first.payload) != {"identity"}:
        raise ValueError("First lifecycle event must establish identity")
    identity = WorkSessionIdentity.from_dict(_thaw_json(first.payload["identity"]))
    if first.work_session_id != identity.work_session_id:
        raise ValueError("Lifecycle identity mismatch")
    state = WorkSessionState.PLANNED
    blocker: str | None = None
    recovery_required = False
    managed_phase_count = 0
    managed_spawn_failed = False
    previous = GENESIS_DIGEST
    for number, event in enumerate(events, 1):
        if (
            event.sequence != number
            or event.revision != number
            or event.previous_digest != previous
            or event.work_session_id != identity.work_session_id
        ):
            raise ValueError("Lifecycle sequence or digest chain is broken")
        previous = event.digest
        if number == 1:
            continue
        if event.kind in MANAGED_LAUNCH_PHASES:
            if (
                state is not WorkSessionState.ACTIVE
                or managed_spawn_failed
                or managed_phase_count >= len(MANAGED_LAUNCH_PHASES)
                or event.kind != MANAGED_LAUNCH_PHASES[managed_phase_count]
            ):
                raise ValueError("Managed launch phase is out of order or inactive")
            managed_phase_count += 1
        if event.kind == "spawn-failed":
            requested = next(
                (
                    prior
                    for prior in reversed(events[: number - 1])
                    if prior.kind == "spawn-requested"
                ),
                None,
            )
            payload = event.payload
            if (
                state is not WorkSessionState.ACTIVE
                or managed_phase_count != MANAGED_LAUNCH_PHASES.index("spawn-requested") + 1
                or managed_spawn_failed
                or event.payload.get("no_process") is not True
                or set(payload)
                != {
                    "launch_id",
                    "saved_session_id",
                    "command_digest",
                    "no_process",
                    "error_type",
                    "errno",
                }
                or not all(
                    type(payload.get(key)) is str and 0 < len(payload[key]) <= 80
                    for key in ("launch_id", "saved_session_id", "error_type")
                )
                or type(payload.get("command_digest")) is not str
                or not _DIGEST.fullmatch(payload["command_digest"])
                or not (payload.get("errno") is None or type(payload.get("errno")) is int)
                or requested is None
                or event.request_digest != requested.request_digest
                or payload.get("launch_id") != requested.payload.get("launch_id")
                or payload.get("command_digest") != requested.payload.get("command_digest")
            ):
                raise ValueError(
                    "Managed spawn failure must reconcile one requested no-process launch"
                )
            managed_spawn_failed = True
        if state is WorkSessionState.ABANDONED or (
            state is WorkSessionState.FINISHED and event.kind != "cleanup"
        ):
            raise ValueError("Terminal lifecycle cannot accept more events")
        if event.kind in {item.value for item in WorkSessionState}:
            next_state = WorkSessionState(event.kind)
            allowed = _TRANSITIONS[state]
            if next_state is WorkSessionState.ABANDONED and state not in {
                WorkSessionState.FINISHED,
                WorkSessionState.ABANDONED,
            }:
                pass
            elif next_state not in allowed:
                raise ValueError(
                    f"Illegal lifecycle transition: {state.value} -> {next_state.value}"
                )
            if next_state is not WorkSessionState.ABANDONED and (blocker or recovery_required):
                raise ValueError("Clear lifecycle blocker or recovery before transition")
            if state is WorkSessionState.CANDIDATE_READY:
                expected = (
                    WorkSessionState.PUBLISHING
                    if identity.publication == "remote-required"
                    else WorkSessionState.INTEGRATED_LOCAL
                )
                if next_state is not expected and next_state is not WorkSessionState.ABANDONED:
                    raise ValueError("Lifecycle publication edge does not match policy")
            state = next_state
        elif event.kind in _BLOCKERS:
            if state in {WorkSessionState.FINISHED, WorkSessionState.ABANDONED}:
                raise ValueError("Terminal lifecycle cannot be blocked")
            blocker = event.kind
        elif event.kind == "blocker-cleared":
            if blocker is None:
                raise ValueError("No lifecycle blocker to clear")
            blocker = None
        elif event.kind == "recovery-required":
            if state in {WorkSessionState.FINISHED, WorkSessionState.ABANDONED}:
                raise ValueError("Terminal lifecycle cannot require recovery")
            recovery_required = True
        elif event.kind == "recovered":
            if not recovery_required:
                raise ValueError("No lifecycle recovery to clear")
            recovery_required = False
        elif event.kind == "cleanup":
            if state is not WorkSessionState.FINISHED:
                raise ValueError("Cleanup requires a finished lifecycle")
        elif state in {WorkSessionState.FINISHED, WorkSessionState.ABANDONED}:
            raise ValueError("Terminal lifecycle cannot accept more evidence")
    return WorkSessionView(
        identity, state, len(events), tuple(events), blocker, recovery_required
    )
