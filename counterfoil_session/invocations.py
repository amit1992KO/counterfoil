"""Strict Counterfoil-owned attribution for one runtime-bound invocation at a time.

Provider conversations are deliberately not managed here.  A plain terminal handoff leaves the
provider name, version, and provider-owned session identity unknown.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Protocol, Self

from .runtime_contracts import BuiltProjection, InvocationPrincipal, RuntimeAddress
from .runtime_store import RuntimeReadView, RuntimeStore

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{label} must be a valid identifier")
    return value


def _optional_identifier(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _identifier(value, label)


def _reference(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2_000
        or any(character in value for character in ("\x00", "\r", "\n"))
    ):
        raise ValueError(f"{label} must be bounded single-line text")
    return value


def _optional_reference(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _reference(value, label)


def _sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _nonnegative(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def _timestamp(value: object, label: str) -> str:
    text = _reference(value, label)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include a timezone")
    return text


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _request_digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class InvocationState(StrEnum):
    PREPARED = "prepared"
    TERMINAL_OPENING = "terminal-opening"
    TERMINAL_LAUNCH_ACCEPTED = "terminal-launch-accepted"
    TERMINAL_UNCERTAIN = "terminal-uncertain"
    CHECKPOINTED = "checkpointed"
    COMPLETED = "completed"
    FAILED = "failed"


_NORMAL_TRANSITION_STATES = {
    InvocationState.PREPARED,
    InvocationState.TERMINAL_LAUNCH_ACCEPTED,
}


class TerminalReconciliationOutcome(StrEnum):
    ABANDONED = "abandoned"


@dataclass(frozen=True)
class ProjectionReference:
    """Exact persisted-projection authority; prompt bytes never enter invocation receipts."""

    invocation_id: str
    runtime: RuntimeAddress
    projection_id: str
    path: str
    digest: str
    byte_count: int
    agent_id: str | None
    work_ref: str | None

    def __post_init__(self) -> None:
        _identifier(self.invocation_id, "invocation_id")
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        _identifier(self.projection_id, "projection_id")
        path = Path(_reference(self.path, "projection path"))
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("projection path must be an absolute normalized path")
        _sha256(self.digest, "projection digest")
        _nonnegative(self.byte_count, "projection byte count")
        _optional_identifier(self.agent_id, "agent_id")
        _optional_reference(self.work_ref, "work_ref")

    def as_dict(self) -> dict[str, object]:
        return {
            "invocation_id": self.invocation_id,
            "runtime": self.runtime.as_dict(),
            "projection_id": self.projection_id,
            "path": self.path,
            "digest": self.digest,
            "byte_count": self.byte_count,
            "agent_id": self.agent_id,
            "work_ref": self.work_ref,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        fields = {
            "invocation_id",
            "runtime",
            "projection_id",
            "path",
            "digest",
            "byte_count",
            "agent_id",
            "work_ref",
        }
        if not isinstance(value, dict) or set(value) != fields:
            raise ValueError("ProjectionReference has an invalid field set")
        return cls(
            invocation_id=_identifier(value["invocation_id"], "invocation_id"),
            runtime=RuntimeAddress.from_dict(value["runtime"]),
            projection_id=_identifier(value["projection_id"], "projection_id"),
            path=_reference(value["path"], "projection path"),
            digest=_sha256(value["digest"], "projection digest"),
            byte_count=_nonnegative(value["byte_count"], "projection byte count"),
            agent_id=_optional_identifier(value["agent_id"], "agent_id"),
            work_ref=_optional_reference(value["work_ref"], "work_ref"),
        )

    @classmethod
    def materialize(cls, built: BuiltProjection, path: Path) -> Self:
        """Publish exact persisted projection bytes as a private terminal handoff file."""
        if not isinstance(built, BuiltProjection):
            raise ValueError("built must be an exact BuiltProjection")
        receipt = built.receipt
        if receipt.status != "ready":
            raise ValueError("blocked projection cannot be materialized for launch")
        if receipt.invocation_id is None:
            raise ValueError("projection must name its governing invocation")
        if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
            raise ValueError("projection path must be an absolute normalized Path")
        prompt_bytes = built.prompt.encode("utf-8")
        observed = hashlib.sha256(prompt_bytes).hexdigest()
        if observed != receipt.digest or len(prompt_bytes) != receipt.byte_count:
            raise ValueError("projection bytes do not match the persisted projection receipt")
        parent = path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if parent.is_symlink() or not parent.is_dir() or parent.resolve(strict=True) != parent:
            raise ValueError("projection directory must be an exact non-symlink directory")
        temporary: Path | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=parent
            )
            temporary = Path(temporary_name)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(prompt_bytes)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                pass
            else:
                directory_fd = os.open(parent, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        if path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError("projection path must be an exact non-symlink file")
        if path.stat().st_mode & 0o777 != 0o600:
            raise ValueError("projection file must have private mode 0600")
        published = path.read_bytes()
        if published != prompt_bytes:
            raise ValueError("projection path is already bound to different bytes")
        return cls(
            invocation_id=receipt.invocation_id,
            runtime=receipt.runtime,
            projection_id=receipt.projection_id,
            path=str(path),
            digest=receipt.digest,
            byte_count=receipt.byte_count,
            agent_id=receipt.agent_id,
            work_ref=receipt.work_ref,
        )


@dataclass(frozen=True)
class OpenInvocationRequest:
    retry_key: str
    visible_thread_id: str
    projection: ProjectionReference

    def __post_init__(self) -> None:
        _identifier(self.retry_key, "retry_key")
        _identifier(self.visible_thread_id, "visible_thread_id")
        if not isinstance(self.projection, ProjectionReference):
            raise ValueError("projection must be a ProjectionReference")

    def as_dict(self) -> dict[str, object]:
        return {
            "retry_key": self.retry_key,
            "visible_thread_id": self.visible_thread_id,
            "projection": self.projection.as_dict(),
        }


@dataclass(frozen=True)
class FocusChangeRequest:
    retry_key: str
    current_invocation_id: str
    expected_revision: int
    reason: str
    projection: ProjectionReference

    def __post_init__(self) -> None:
        _identifier(self.retry_key, "retry_key")
        _identifier(self.current_invocation_id, "current_invocation_id")
        _nonnegative(self.expected_revision, "expected_revision")
        _reference(self.reason, "focus reason")
        if not isinstance(self.projection, ProjectionReference):
            raise ValueError("projection must be a ProjectionReference")
        if self.projection.invocation_id == self.current_invocation_id:
            raise ValueError("focus change requires a new invocation_id")

    def as_dict(self) -> dict[str, object]:
        return {
            "retry_key": self.retry_key,
            "current_invocation_id": self.current_invocation_id,
            "expected_revision": self.expected_revision,
            "reason": self.reason,
            "projection": self.projection.as_dict(),
        }


@dataclass(frozen=True)
class InvocationReceipt:
    invocation_id: str
    runtime: RuntimeAddress
    projection: ProjectionReference
    agent_id: str | None
    work_ref: str | None
    visible_thread_id: str
    predecessor_invocation_id: str | None
    provider: str | None
    provider_version: str | None
    provider_session_id: str | None
    state: InvocationState
    revision: int
    request_digest: str
    created_at: str
    updated_at: str
    checkpoint_reason: str | None = None
    checkpointed_at: str | None = None
    completed_at: str | None = None
    result_ref: str | None = None
    terminal_handoff_id: str | None = None
    terminal_reference: str | None = None
    terminal_accepted_at: str | None = None
    terminal_handoff_digest: str | None = None
    terminal_evidence_json: str | None = None
    terminal_acquisition_token: str | None = None
    terminal_reconciliation_ref: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.invocation_id, "invocation_id")
        if not isinstance(self.runtime, RuntimeAddress):
            raise ValueError("runtime must be a complete RuntimeAddress")
        if not isinstance(self.projection, ProjectionReference):
            raise ValueError("projection must be a ProjectionReference")
        if (
            self.projection.invocation_id != self.invocation_id
            or self.projection.runtime != self.runtime
            or self.projection.agent_id != self.agent_id
            or self.projection.work_ref != self.work_ref
        ):
            raise ValueError("projection authority does not match invocation attribution")
        _optional_identifier(self.agent_id, "agent_id")
        _optional_reference(self.work_ref, "work_ref")
        _identifier(self.visible_thread_id, "visible_thread_id")
        _optional_identifier(self.predecessor_invocation_id, "predecessor_invocation_id")
        _optional_identifier(self.provider, "provider")
        _optional_reference(self.provider_version, "provider_version")
        _optional_identifier(self.provider_session_id, "provider_session_id")
        if self.provider_version is not None and self.provider is None:
            raise ValueError("provider_version requires a provider identity")
        if self.provider_session_id is not None and (
            self.provider is None or self.provider_version is None
        ):
            raise ValueError("provider_session_id requires provider and version identities")
        if not isinstance(self.state, InvocationState):
            raise ValueError("state must be an InvocationState")
        _nonnegative(self.revision, "revision")
        _sha256(self.request_digest, "request_digest")
        _timestamp(self.created_at, "created_at")
        _timestamp(self.updated_at, "updated_at")
        _optional_reference(self.checkpoint_reason, "checkpoint_reason")
        if self.checkpointed_at is not None:
            _timestamp(self.checkpointed_at, "checkpointed_at")
        if self.completed_at is not None:
            _timestamp(self.completed_at, "completed_at")
        _optional_reference(self.result_ref, "result_ref")
        _optional_identifier(self.terminal_handoff_id, "terminal_handoff_id")
        _optional_reference(self.terminal_reference, "terminal_reference")
        if self.terminal_accepted_at is not None:
            _timestamp(self.terminal_accepted_at, "terminal_accepted_at")
        if self.terminal_handoff_digest is not None:
            _sha256(self.terminal_handoff_digest, "terminal_handoff_digest")
        if self.terminal_evidence_json is not None:
            evidence = _reference(self.terminal_evidence_json, "terminal_evidence_json")
            try:
                decoded = json.loads(evidence)
            except json.JSONDecodeError as exc:
                raise ValueError("terminal_evidence_json must be canonical JSON") from exc
            if _canonical(decoded) != evidence:
                raise ValueError("terminal_evidence_json must be canonical JSON")
        _optional_identifier(self.terminal_acquisition_token, "terminal_acquisition_token")
        _optional_reference(self.terminal_reconciliation_ref, "terminal_reconciliation_ref")

    def as_dict(self) -> dict[str, object]:
        return {
            "invocation_id": self.invocation_id,
            "runtime": self.runtime.as_dict(),
            "projection": self.projection.as_dict(),
            "agent_id": self.agent_id,
            "work_ref": self.work_ref,
            "visible_thread_id": self.visible_thread_id,
            "predecessor_invocation_id": self.predecessor_invocation_id,
            "provider": self.provider,
            "provider_version": self.provider_version,
            "provider_session_id": self.provider_session_id,
            "state": self.state.value,
            "revision": self.revision,
            "request_digest": self.request_digest,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "checkpoint_reason": self.checkpoint_reason,
            "checkpointed_at": self.checkpointed_at,
            "completed_at": self.completed_at,
            "result_ref": self.result_ref,
            "terminal_handoff_id": self.terminal_handoff_id,
            "terminal_reference": self.terminal_reference,
            "terminal_accepted_at": self.terminal_accepted_at,
            "terminal_handoff_digest": self.terminal_handoff_digest,
            "terminal_evidence_json": self.terminal_evidence_json,
            "terminal_acquisition_token": self.terminal_acquisition_token,
            "terminal_reconciliation_ref": self.terminal_reconciliation_ref,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        expected = {
            "invocation_id",
            "runtime",
            "projection",
            "agent_id",
            "work_ref",
            "visible_thread_id",
            "predecessor_invocation_id",
            "provider",
            "provider_version",
            "provider_session_id",
            "state",
            "revision",
            "request_digest",
            "created_at",
            "updated_at",
            "checkpoint_reason",
            "checkpointed_at",
            "completed_at",
            "result_ref",
            "terminal_handoff_id",
            "terminal_reference",
            "terminal_accepted_at",
            "terminal_handoff_digest",
            "terminal_evidence_json",
            "terminal_acquisition_token",
            "terminal_reconciliation_ref",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("InvocationReceipt has an invalid field set")
        try:
            state = InvocationState(value["state"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid invocation state") from exc
        return cls(
            invocation_id=_identifier(value["invocation_id"], "invocation_id"),
            runtime=RuntimeAddress.from_dict(value["runtime"]),
            projection=ProjectionReference.from_dict(value["projection"]),
            agent_id=_optional_identifier(value["agent_id"], "agent_id"),
            work_ref=_optional_reference(value["work_ref"], "work_ref"),
            visible_thread_id=_identifier(value["visible_thread_id"], "visible_thread_id"),
            predecessor_invocation_id=_optional_identifier(
                value["predecessor_invocation_id"], "predecessor_invocation_id"
            ),
            provider=_optional_identifier(value["provider"], "provider"),
            provider_version=_optional_reference(value["provider_version"], "provider_version"),
            provider_session_id=_optional_identifier(
                value["provider_session_id"], "provider_session_id"
            ),
            state=state,
            revision=_nonnegative(value["revision"], "revision"),
            request_digest=_sha256(value["request_digest"], "request_digest"),
            created_at=_timestamp(value["created_at"], "created_at"),
            updated_at=_timestamp(value["updated_at"], "updated_at"),
            checkpoint_reason=_optional_reference(
                value["checkpoint_reason"], "checkpoint_reason"
            ),
            checkpointed_at=(
                None
                if value["checkpointed_at"] is None
                else _timestamp(value["checkpointed_at"], "checkpointed_at")
            ),
            completed_at=(
                None
                if value["completed_at"] is None
                else _timestamp(value["completed_at"], "completed_at")
            ),
            result_ref=_optional_reference(value["result_ref"], "result_ref"),
            terminal_handoff_id=_optional_identifier(
                value["terminal_handoff_id"], "terminal_handoff_id"
            ),
            terminal_reference=_optional_reference(
                value["terminal_reference"], "terminal_reference"
            ),
            terminal_accepted_at=(
                None
                if value["terminal_accepted_at"] is None
                else _timestamp(value["terminal_accepted_at"], "terminal_accepted_at")
            ),
            terminal_handoff_digest=(
                None
                if value["terminal_handoff_digest"] is None
                else _sha256(value["terminal_handoff_digest"], "terminal_handoff_digest")
            ),
            terminal_evidence_json=_optional_reference(
                value["terminal_evidence_json"], "terminal_evidence_json"
            ),
            terminal_acquisition_token=_optional_identifier(
                value["terminal_acquisition_token"], "terminal_acquisition_token"
            ),
            terminal_reconciliation_ref=_optional_reference(
                value["terminal_reconciliation_ref"], "terminal_reconciliation_ref"
            ),
        )


@dataclass(frozen=True)
class TerminalHandoffReservation:
    receipt: InvocationReceipt
    acquired: bool
    acquisition_token: str

    def __post_init__(self) -> None:
        if not isinstance(self.receipt, InvocationReceipt):
            raise ValueError("receipt must be an InvocationReceipt")
        if type(self.acquired) is not bool:
            raise ValueError("acquired must be a boolean")
        _identifier(self.acquisition_token, "acquisition_token")
        if self.receipt.terminal_acquisition_token != self.acquisition_token:
            raise ValueError("reservation token does not match the durable receipt")


class InvocationLedger(Protocol):
    def get(self, invocation_id: str) -> InvocationReceipt: ...

    def current_for_thread(self, visible_thread_id: str) -> InvocationReceipt: ...

    def replay(
        self, operation: str, retry_key: str, request_digest: str
    ) -> tuple[InvocationReceipt, ...] | None: ...

    def create(
        self, retry_key: str, request_digest: str, receipt: InvocationReceipt
    ) -> InvocationReceipt: ...

    def replace(
        self,
        operation: str,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        receipt: InvocationReceipt,
    ) -> InvocationReceipt: ...

    def change_focus(
        self,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        old_receipt: InvocationReceipt,
        new_receipt: InvocationReceipt,
    ) -> InvocationReceipt: ...

    def acquire_terminal(
        self,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        receipt: InvocationReceipt,
    ) -> TerminalHandoffReservation: ...

    def projection_view(self, receipt: InvocationReceipt) -> RuntimeReadView: ...


class MemoryInvocationLedger:
    """Process-local test ledger matching the required durable transactional contract."""

    def __init__(
        self,
        *,
        projection_view_resolver: Callable[[InvocationReceipt], RuntimeReadView] | None = None,
    ) -> None:
        self._lock = RLock()
        self._receipts: dict[str, InvocationReceipt] = {}
        self._retries: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {}
        self._threads: dict[str, str] = {}
        self._projection_view_resolver = projection_view_resolver

    def get(self, invocation_id: str) -> InvocationReceipt:
        invocation_id = _identifier(invocation_id, "invocation_id")
        with self._lock:
            try:
                return self._receipts[invocation_id]
            except KeyError as exc:
                raise ValueError("Unknown invocation") from exc

    def current_for_thread(self, visible_thread_id: str) -> InvocationReceipt:
        visible_thread_id = _identifier(visible_thread_id, "visible_thread_id")
        with self._lock:
            invocation_id = self._threads.get(visible_thread_id)
            if invocation_id is None:
                raise ValueError("Unknown visible thread")
            return self._receipts[invocation_id]

    def replay(
        self, operation: str, retry_key: str, request_digest: str
    ) -> tuple[InvocationReceipt, ...] | None:
        key = (_reference(operation, "operation"), _identifier(retry_key, "retry_key"))
        with self._lock:
            prior = self._retries.get(key)
            if prior is None:
                return None
            if prior[0] != request_digest:
                raise ValueError("retry key content conflict")
            return tuple(self._receipts[invocation_id] for invocation_id in prior[1])

    def create(
        self, retry_key: str, request_digest: str, receipt: InvocationReceipt
    ) -> InvocationReceipt:
        with self._lock:
            replay = self.replay("open", retry_key, request_digest)
            if replay is not None:
                return replay[0]
            if receipt.invocation_id in self._receipts:
                raise ValueError("invocation_id already exists")
            if receipt.visible_thread_id in self._threads:
                raise ValueError("visible thread already has a current invocation")
            self._receipts[receipt.invocation_id] = receipt
            self._threads[receipt.visible_thread_id] = receipt.invocation_id
            self._retries[("open", retry_key)] = (request_digest, (receipt.invocation_id,))
            return receipt

    def replace(
        self,
        operation: str,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        receipt: InvocationReceipt,
    ) -> InvocationReceipt:
        with self._lock:
            replay = self.replay(operation, retry_key, request_digest)
            if replay is not None:
                return replay[0]
            current = self.get(receipt.invocation_id)
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            if receipt.revision != expected_revision + 1:
                raise ValueError("replacement must advance exactly one revision")
            self._receipts[receipt.invocation_id] = receipt
            self._retries[(operation, retry_key)] = (
                request_digest,
                (receipt.invocation_id,),
            )
            return receipt

    def change_focus(
        self,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        old_receipt: InvocationReceipt,
        new_receipt: InvocationReceipt,
    ) -> InvocationReceipt:
        with self._lock:
            replay = self.replay("focus", retry_key, request_digest)
            if replay is not None:
                return replay[1]
            current = self.get(old_receipt.invocation_id)
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            if old_receipt.revision != expected_revision + 1:
                raise ValueError("checkpoint must advance exactly one revision")
            if new_receipt.invocation_id in self._receipts:
                raise ValueError("new focus invocation_id already exists")
            if self._threads.get(old_receipt.visible_thread_id) != old_receipt.invocation_id:
                raise ValueError("visible thread focus conflict")
            self._receipts[old_receipt.invocation_id] = old_receipt
            self._receipts[new_receipt.invocation_id] = new_receipt
            self._threads[new_receipt.visible_thread_id] = new_receipt.invocation_id
            self._retries[("focus", retry_key)] = (
                request_digest,
                (old_receipt.invocation_id, new_receipt.invocation_id),
            )
            return new_receipt

    def acquire_terminal(
        self,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        receipt: InvocationReceipt,
    ) -> TerminalHandoffReservation:
        with self._lock:
            replay = self.replay("terminal-begin", retry_key, request_digest)
            if replay is not None:
                current = replay[0]
                if current.terminal_acquisition_token is None:
                    raise ValueError("terminal reservation has no acquisition token")
                return TerminalHandoffReservation(
                    current,
                    False,
                    current.terminal_acquisition_token,
                )
            current = self.get(receipt.invocation_id)
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            if receipt.revision != expected_revision + 1:
                raise ValueError("terminal reservation must advance exactly one revision")
            self._receipts[receipt.invocation_id] = receipt
            self._retries[("terminal-begin", retry_key)] = (
                request_digest,
                (receipt.invocation_id,),
            )
            if receipt.terminal_acquisition_token is None:
                raise ValueError("terminal reservation has no acquisition token")
            return TerminalHandoffReservation(
                receipt,
                True,
                receipt.terminal_acquisition_token,
            )

    def projection_view(self, receipt: InvocationReceipt) -> RuntimeReadView:
        if self._projection_view_resolver is None:
            raise ValueError("memory ledger has no persisted projection authority")
        view = self._projection_view_resolver(receipt)
        if not isinstance(view, RuntimeReadView):
            raise ValueError("projection authority did not return a RuntimeReadView")
        return view


_LEDGER_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runtime_invocation_receipts("
    "invocation_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, replica_id TEXT NOT NULL, "
    "runtime_id TEXT NOT NULL, visible_thread_id TEXT NOT NULL, revision INTEGER NOT NULL, "
    "state TEXT NOT NULL, receipt_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runtime_invocation_operation_retries("
    "operation TEXT NOT NULL, retry_key TEXT NOT NULL, request_digest TEXT NOT NULL, "
    "result_ids_json TEXT NOT NULL, created_at TEXT NOT NULL, "
    "PRIMARY KEY(operation, retry_key))",
    "CREATE TABLE IF NOT EXISTS runtime_invocation_threads("
    "visible_thread_id TEXT PRIMARY KEY, current_invocation_id TEXT NOT NULL, "
    "revision INTEGER NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS runtime_invocation_receipts_by_runtime "
    "ON runtime_invocation_receipts(runtime_id, invocation_id)",
    "CREATE INDEX IF NOT EXISTS runtime_invocation_receipts_by_thread "
    "ON runtime_invocation_receipts(visible_thread_id, revision, invocation_id)",
)


class RuntimeStoreInvocationLedger:
    """Durable invocation ledger using the authoritative replica-bound RuntimeStore."""

    def __init__(self, store: RuntimeStore) -> None:
        if not isinstance(store, RuntimeStore):
            raise ValueError("store must be a RuntimeStore")
        self._store = store
        self._store.ensure_projection_schema()
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self._store.transaction(write=True) as database:
            for statement in _LEDGER_SCHEMA:
                database.execute(statement)
            receipt_columns = tuple(
                row["name"]
                for row in database.execute("PRAGMA table_info(runtime_invocation_receipts)")
            )
            retry_columns = tuple(
                row["name"]
                for row in database.execute(
                    "PRAGMA table_info(runtime_invocation_operation_retries)"
                )
            )
            thread_columns = tuple(
                row["name"]
                for row in database.execute("PRAGMA table_info(runtime_invocation_threads)")
            )
            indexes = {
                row["name"]
                for row in database.execute("PRAGMA index_list(runtime_invocation_receipts)")
            }
        if receipt_columns != (
            "invocation_id",
            "project_id",
            "replica_id",
            "runtime_id",
            "visible_thread_id",
            "revision",
            "state",
            "receipt_json",
            "updated_at",
        ):
            raise ValueError("Runtime invocation receipt schema is incompatible")
        if retry_columns != (
            "operation",
            "retry_key",
            "request_digest",
            "result_ids_json",
            "created_at",
        ) or thread_columns != (
            "visible_thread_id",
            "current_invocation_id",
            "revision",
            "updated_at",
        ):
            raise ValueError("Runtime invocation retry/thread schema is incompatible")
        if not {
            "runtime_invocation_receipts_by_runtime",
            "runtime_invocation_receipts_by_thread",
            "sqlite_autoindex_runtime_invocation_receipts_1",
        }.issubset(indexes):
            raise ValueError("Runtime invocation receipt indexes are incomplete")

    def _address(self, receipt: InvocationReceipt) -> None:
        if (receipt.runtime.project_id, receipt.runtime.replica_id) != (
            self._store.project_id,
            self._store.replica_id,
        ):
            raise ValueError("Invocation receipt belongs to a different project replica")

    @staticmethod
    def _decode_json(value: object, label: str) -> object:
        if not isinstance(value, str):
            raise ValueError(f"Stored {label} is not JSON text")
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Stored {label} is invalid") from exc

    def _load(self, database: object, invocation_id: str) -> InvocationReceipt:
        row = database.execute(  # type: ignore[attr-defined]
            "SELECT * FROM runtime_invocation_receipts WHERE invocation_id=?",
            (_identifier(invocation_id, "invocation_id"),),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown invocation")
        receipt = InvocationReceipt.from_dict(
            self._decode_json(row["receipt_json"], "invocation receipt")
        )
        if (
            row["project_id"],
            row["replica_id"],
            row["runtime_id"],
            row["visible_thread_id"],
            row["revision"],
            row["state"],
            row["updated_at"],
        ) != (
            receipt.runtime.project_id,
            receipt.runtime.replica_id,
            receipt.runtime.runtime_id,
            receipt.visible_thread_id,
            receipt.revision,
            receipt.state.value,
            receipt.updated_at,
        ) or receipt.invocation_id != invocation_id:
            raise ValueError("Stored invocation receipt attribution is inconsistent")
        self._address(receipt)
        return receipt

    def _replay(
        self,
        database: object,
        operation: str,
        retry_key: str,
        request_digest: str,
    ) -> tuple[InvocationReceipt, ...] | None:
        row = database.execute(  # type: ignore[attr-defined]
            "SELECT request_digest, result_ids_json "
            "FROM runtime_invocation_operation_retries "
            "WHERE operation=? AND retry_key=?",
            (operation, retry_key),
        ).fetchone()
        if row is None:
            return None
        if row["request_digest"] != request_digest:
            raise ValueError("retry key content conflict")
        ids = self._decode_json(row["result_ids_json"], "invocation retry result")
        if (
            not isinstance(ids, list)
            or not ids
            or any(not isinstance(item, str) for item in ids)
        ):
            raise ValueError("Stored invocation retry result is invalid")
        return tuple(self._load(database, item) for item in ids)

    def _save_retry(
        self,
        database: object,
        operation: str,
        retry_key: str,
        request_digest: str,
        result_ids: tuple[str, ...],
        created_at: str,
    ) -> None:
        database.execute(  # type: ignore[attr-defined]
            "INSERT INTO runtime_invocation_operation_retries VALUES (?, ?, ?, ?, ?)",
            (
                operation,
                retry_key,
                request_digest,
                _canonical(list(result_ids)),
                created_at,
            ),
        )

    def _validate_projection(self, database: object, receipt: InvocationReceipt) -> None:
        self._address(receipt)
        row = database.execute(  # type: ignore[attr-defined]
            "SELECT runtime_id, invocation_id, agent_id, work_ref, status, prompt_text, "
            "byte_count, digest FROM runtime_projections WHERE projection_id=?",
            (receipt.projection.projection_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Invocation requires a persisted projection")
        prompt_bytes = row["prompt_text"].encode("utf-8")
        if (
            row["runtime_id"],
            row["invocation_id"],
            row["agent_id"],
            row["work_ref"],
            row["status"],
            row["byte_count"],
            row["digest"],
        ) != (
            receipt.runtime.runtime_id,
            receipt.invocation_id,
            receipt.agent_id,
            receipt.work_ref,
            "ready",
            receipt.projection.byte_count,
            receipt.projection.digest,
        ) or hashlib.sha256(prompt_bytes).hexdigest() != receipt.projection.digest:
            raise ValueError(
                "Invocation projection authority does not match the persisted projection"
            )

    @staticmethod
    def _same_attribution(current: InvocationReceipt, replacement: InvocationReceipt) -> bool:
        return (
            current.invocation_id,
            current.runtime,
            current.projection,
            current.agent_id,
            current.work_ref,
            current.visible_thread_id,
            current.predecessor_invocation_id,
            current.provider,
            current.provider_version,
            current.provider_session_id,
            current.request_digest,
            current.created_at,
        ) == (
            replacement.invocation_id,
            replacement.runtime,
            replacement.projection,
            replacement.agent_id,
            replacement.work_ref,
            replacement.visible_thread_id,
            replacement.predecessor_invocation_id,
            replacement.provider,
            replacement.provider_version,
            replacement.provider_session_id,
            replacement.request_digest,
            replacement.created_at,
        )

    def _insert_receipt(self, database: object, receipt: InvocationReceipt) -> None:
        database.execute(  # type: ignore[attr-defined]
            "INSERT INTO runtime_invocation_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                receipt.invocation_id,
                receipt.runtime.project_id,
                receipt.runtime.replica_id,
                receipt.runtime.runtime_id,
                receipt.visible_thread_id,
                receipt.revision,
                receipt.state.value,
                _canonical(receipt.as_dict()),
                receipt.updated_at,
            ),
        )

    def get(self, invocation_id: str) -> InvocationReceipt:
        with self._store.transaction() as database:
            return self._load(database, invocation_id)

    def current_for_thread(self, visible_thread_id: str) -> InvocationReceipt:
        visible_thread_id = _identifier(visible_thread_id, "visible_thread_id")
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT current_invocation_id FROM runtime_invocation_threads "
                "WHERE visible_thread_id=?",
                (visible_thread_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown visible thread")
            receipt = self._load(database, row["current_invocation_id"])
            if receipt.visible_thread_id != visible_thread_id:
                raise ValueError("Visible thread pointer is inconsistent")
            return receipt

    def projection_view(self, receipt: InvocationReceipt) -> RuntimeReadView:
        self._address(receipt)
        with self._store.transaction() as database:
            row = database.execute(
                "SELECT runtime_id, principal_json FROM runtime_invocations "
                "WHERE invocation_id=?",
                (receipt.invocation_id,),
            ).fetchone()
        if row is None or row["runtime_id"] != receipt.runtime.runtime_id:
            raise ValueError("invocation has no saved scoped projection authority")
        principal = InvocationPrincipal.from_dict(
            self._decode_json(row["principal_json"], "invocation principal")
        )
        if (
            principal.invocation_id != receipt.invocation_id
            or principal.agent_id != receipt.agent_id
        ):
            raise ValueError("saved projection authority does not match invocation")
        return self._store.for_invocation(receipt.runtime, principal)

    def replay(
        self, operation: str, retry_key: str, request_digest: str
    ) -> tuple[InvocationReceipt, ...] | None:
        operation = _reference(operation, "operation")
        retry_key = _identifier(retry_key, "retry_key")
        request_digest = _sha256(request_digest, "request_digest")
        with self._store.transaction() as database:
            return self._replay(database, operation, retry_key, request_digest)

    def create(
        self, retry_key: str, request_digest: str, receipt: InvocationReceipt
    ) -> InvocationReceipt:
        with self._store.transaction(write=True) as database:
            replay = self._replay(database, "open", retry_key, request_digest)
            if replay is not None:
                return replay[0]
            self._validate_projection(database, receipt)
            if (
                database.execute(
                    "SELECT 1 FROM runtime_invocation_receipts WHERE invocation_id=?",
                    (receipt.invocation_id,),
                ).fetchone()
                is not None
            ):
                raise ValueError("invocation_id already exists")
            if (
                database.execute(
                    "SELECT 1 FROM runtime_invocation_threads WHERE visible_thread_id=?",
                    (receipt.visible_thread_id,),
                ).fetchone()
                is not None
            ):
                raise ValueError("visible thread already has a current invocation")
            self._insert_receipt(database, receipt)
            database.execute(
                "INSERT INTO runtime_invocation_threads VALUES (?, ?, 0, ?)",
                (receipt.visible_thread_id, receipt.invocation_id, receipt.updated_at),
            )
            self._save_retry(
                database,
                "open",
                retry_key,
                request_digest,
                (receipt.invocation_id,),
                receipt.updated_at,
            )
        return receipt

    def replace(
        self,
        operation: str,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        receipt: InvocationReceipt,
    ) -> InvocationReceipt:
        with self._store.transaction(write=True) as database:
            replay = self._replay(database, operation, retry_key, request_digest)
            if replay is not None:
                return replay[0]
            current = self._load(database, receipt.invocation_id)
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            if receipt.revision != expected_revision + 1 or not self._same_attribution(
                current, receipt
            ):
                raise ValueError("replacement changed immutable invocation attribution")
            changed = database.execute(
                "UPDATE runtime_invocation_receipts SET revision=?, state=?, "
                "receipt_json=?, updated_at=? WHERE invocation_id=? AND revision=?",
                (
                    receipt.revision,
                    receipt.state.value,
                    _canonical(receipt.as_dict()),
                    receipt.updated_at,
                    receipt.invocation_id,
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("invocation revision conflict")
            self._save_retry(
                database,
                operation,
                retry_key,
                request_digest,
                (receipt.invocation_id,),
                receipt.updated_at,
            )
        return receipt

    def acquire_terminal(
        self,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        receipt: InvocationReceipt,
    ) -> TerminalHandoffReservation:
        with self._store.transaction(write=True) as database:
            replay = self._replay(
                database,
                "terminal-begin",
                retry_key,
                request_digest,
            )
            if replay is not None:
                current = replay[0]
                if current.terminal_acquisition_token is None:
                    raise ValueError("terminal reservation has no acquisition token")
                return TerminalHandoffReservation(
                    current,
                    False,
                    current.terminal_acquisition_token,
                )
            current = self._load(database, receipt.invocation_id)
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            if receipt.revision != expected_revision + 1 or not self._same_attribution(
                current, receipt
            ):
                raise ValueError("terminal reservation changed immutable attribution")
            changed = database.execute(
                "UPDATE runtime_invocation_receipts SET revision=?, state=?, "
                "receipt_json=?, updated_at=? WHERE invocation_id=? AND revision=?",
                (
                    receipt.revision,
                    receipt.state.value,
                    _canonical(receipt.as_dict()),
                    receipt.updated_at,
                    receipt.invocation_id,
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("invocation revision conflict")
            self._save_retry(
                database,
                "terminal-begin",
                retry_key,
                request_digest,
                (receipt.invocation_id,),
                receipt.updated_at,
            )
        if receipt.terminal_acquisition_token is None:
            raise ValueError("terminal reservation has no acquisition token")
        return TerminalHandoffReservation(
            receipt,
            True,
            receipt.terminal_acquisition_token,
        )

    def change_focus(
        self,
        retry_key: str,
        request_digest: str,
        expected_revision: int,
        old_receipt: InvocationReceipt,
        new_receipt: InvocationReceipt,
    ) -> InvocationReceipt:
        with self._store.transaction(write=True) as database:
            replay = self._replay(database, "focus", retry_key, request_digest)
            if replay is not None:
                return replay[1]
            current = self._load(database, old_receipt.invocation_id)
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            if (
                old_receipt.revision != expected_revision + 1
                or not self._same_attribution(current, old_receipt)
                or new_receipt.predecessor_invocation_id != current.invocation_id
                or new_receipt.visible_thread_id != current.visible_thread_id
            ):
                raise ValueError("focus changed immutable invocation attribution")
            self._validate_projection(database, new_receipt)
            thread = database.execute(
                "SELECT current_invocation_id, revision FROM runtime_invocation_threads "
                "WHERE visible_thread_id=?",
                (current.visible_thread_id,),
            ).fetchone()
            if thread is None or thread["current_invocation_id"] != current.invocation_id:
                raise ValueError("visible thread focus conflict")
            changed = database.execute(
                "UPDATE runtime_invocation_receipts SET revision=?, state=?, "
                "receipt_json=?, updated_at=? WHERE invocation_id=? AND revision=?",
                (
                    old_receipt.revision,
                    old_receipt.state.value,
                    _canonical(old_receipt.as_dict()),
                    old_receipt.updated_at,
                    old_receipt.invocation_id,
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("invocation revision conflict")
            self._insert_receipt(database, new_receipt)
            pointer = database.execute(
                "UPDATE runtime_invocation_threads SET current_invocation_id=?, "
                "revision=?, updated_at=? WHERE visible_thread_id=? AND revision=?",
                (
                    new_receipt.invocation_id,
                    thread["revision"] + 1,
                    new_receipt.updated_at,
                    current.visible_thread_id,
                    thread["revision"],
                ),
            ).rowcount
            if pointer != 1:
                raise ValueError("visible thread focus conflict")
            self._save_retry(
                database,
                "focus",
                retry_key,
                request_digest,
                (old_receipt.invocation_id, new_receipt.invocation_id),
                new_receipt.updated_at,
            )
        return new_receipt


class InvocationService:
    def __init__(
        self,
        ledger: InvocationLedger,
        *,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self._ledger = ledger
        self._clock = clock or (lambda: datetime.now(UTC).isoformat())

    def _now(self) -> str:
        return _timestamp(self._clock(), "clock result")

    def get(self, invocation_id: str) -> InvocationReceipt:
        return self._ledger.get(invocation_id)

    def current_for_thread(self, visible_thread_id: str) -> InvocationReceipt:
        return self._ledger.current_for_thread(visible_thread_id)

    def projection_view(self, invocation_id: str) -> RuntimeReadView:
        receipt = self.get(invocation_id)
        view = self._ledger.projection_view(receipt)
        if (
            view.address != receipt.runtime
            or view.governing_address != receipt.runtime
            or view.principal.invocation_id != receipt.invocation_id
            or view.principal.agent_id != receipt.agent_id
        ):
            raise ValueError("resolved projection view authority does not match invocation")
        return view

    def open(self, request: OpenInvocationRequest) -> InvocationReceipt:
        if not isinstance(request, OpenInvocationRequest):
            raise ValueError("request must be an OpenInvocationRequest")
        digest = _request_digest(request.as_dict())
        replay = self._ledger.replay("open", request.retry_key, digest)
        if replay is not None:
            return replay[0]
        now = self._now()
        projection = request.projection
        receipt = InvocationReceipt(
            invocation_id=projection.invocation_id,
            runtime=projection.runtime,
            projection=projection,
            agent_id=projection.agent_id,
            work_ref=projection.work_ref,
            visible_thread_id=request.visible_thread_id,
            predecessor_invocation_id=None,
            provider=None,
            provider_version=None,
            provider_session_id=None,
            state=InvocationState.PREPARED,
            revision=0,
            request_digest=digest,
            created_at=now,
            updated_at=now,
        )
        return self._ledger.create(request.retry_key, digest, receipt)

    def change_focus(self, request: FocusChangeRequest) -> InvocationReceipt:
        if not isinstance(request, FocusChangeRequest):
            raise ValueError("request must be a FocusChangeRequest")
        digest = _request_digest(request.as_dict())
        replay = self._ledger.replay("focus", request.retry_key, digest)
        if replay is not None:
            return replay[1]
        current = self.get(request.current_invocation_id)
        if current.state not in _NORMAL_TRANSITION_STATES:
            if current.state is InvocationState.TERMINAL_UNCERTAIN:
                raise ValueError("cannot change focus while terminal handoff is uncertain")
            raise ValueError("cannot change focus from this invocation state")
        if current.revision != request.expected_revision:
            raise ValueError("invocation revision conflict")
        if (
            current.runtime.project_id,
            current.runtime.replica_id,
        ) != (
            request.projection.runtime.project_id,
            request.projection.runtime.replica_id,
        ):
            raise ValueError("focus change must remain in the same project replica")
        now = self._now()
        checkpointed = replace(
            current,
            state=InvocationState.CHECKPOINTED,
            revision=current.revision + 1,
            updated_at=now,
            checkpoint_reason=request.reason,
            checkpointed_at=now,
        )
        projection = request.projection
        new_receipt = InvocationReceipt(
            invocation_id=projection.invocation_id,
            runtime=projection.runtime,
            projection=projection,
            agent_id=projection.agent_id,
            work_ref=projection.work_ref,
            visible_thread_id=current.visible_thread_id,
            predecessor_invocation_id=current.invocation_id,
            provider=None,
            provider_version=None,
            provider_session_id=None,
            state=InvocationState.PREPARED,
            revision=0,
            request_digest=digest,
            created_at=now,
            updated_at=now,
        )
        return self._ledger.change_focus(
            request.retry_key,
            digest,
            request.expected_revision,
            checkpointed,
            new_receipt,
        )

    def begin_terminal_handoff(
        self,
        invocation_id: str,
        *,
        expected_revision: int,
        retry_key: str,
        handoff_digest: str,
        acquisition_token: str,
        evidence_json: str,
    ) -> TerminalHandoffReservation:
        request = {
            "invocation_id": _identifier(invocation_id, "invocation_id"),
            "expected_revision": _nonnegative(expected_revision, "expected_revision"),
            "retry_key": _identifier(retry_key, "retry_key"),
            "handoff_digest": _sha256(handoff_digest, "handoff_digest"),
            "evidence_json": _reference(evidence_json, "evidence_json"),
        }
        digest = _request_digest(request)
        current = self.get(invocation_id)
        if current.state is InvocationState.PREPARED:
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")
            now = self._now()
            receipt = replace(
                current,
                state=InvocationState.TERMINAL_OPENING,
                revision=current.revision + 1,
                updated_at=now,
                terminal_handoff_digest=handoff_digest,
                terminal_evidence_json=evidence_json,
                terminal_acquisition_token=_identifier(acquisition_token, "acquisition_token"),
            )
        else:
            receipt = current
        return self._ledger.acquire_terminal(
            retry_key,
            digest,
            expected_revision,
            receipt,
        )

    def confirm_terminal_handoff(
        self,
        invocation_id: str,
        *,
        expected_revision: int,
        retry_key: str,
        handoff_id: str,
        terminal_reference: str | None,
        accepted_at: str,
        acquisition_token: str,
        evidence_json: str,
        handoff_digest: str,
    ) -> InvocationReceipt:
        request = {
            "invocation_id": _identifier(invocation_id, "invocation_id"),
            "expected_revision": _nonnegative(expected_revision, "expected_revision"),
            "retry_key": _identifier(retry_key, "retry_key"),
            "handoff_id": _identifier(handoff_id, "handoff_id"),
            "terminal_reference": _optional_reference(terminal_reference, "terminal_reference"),
            "accepted_at": _timestamp(accepted_at, "accepted_at"),
            "acquisition_token": _identifier(acquisition_token, "acquisition_token"),
            "evidence_json": _reference(evidence_json, "evidence_json"),
            "handoff_digest": _sha256(handoff_digest, "handoff_digest"),
        }
        digest = _request_digest(request)
        replay = self._ledger.replay("terminal-confirm", retry_key, digest)
        if replay is not None:
            return replay[0]
        current = self.get(invocation_id)
        if current.state is not InvocationState.TERMINAL_OPENING:
            raise ValueError("terminal handoff was not reserved")
        if current.terminal_acquisition_token != acquisition_token:
            raise ValueError("terminal handoff acquisition token mismatch")
        if current.revision != expected_revision:
            raise ValueError("invocation revision conflict")
        receipt = replace(
            current,
            state=InvocationState.TERMINAL_LAUNCH_ACCEPTED,
            revision=current.revision + 1,
            updated_at=accepted_at,
            terminal_handoff_id=handoff_id,
            terminal_reference=terminal_reference,
            terminal_accepted_at=accepted_at,
            terminal_evidence_json=evidence_json,
            terminal_handoff_digest=handoff_digest,
        )
        return self._ledger.replace(
            "terminal-confirm", retry_key, digest, expected_revision, receipt
        )

    def mark_terminal_uncertain(
        self,
        invocation_id: str,
        *,
        expected_revision: int,
        retry_key: str,
        acquisition_token: str | None = None,
    ) -> InvocationReceipt:
        request = {
            "invocation_id": _identifier(invocation_id, "invocation_id"),
            "expected_revision": _nonnegative(expected_revision, "expected_revision"),
            "retry_key": _identifier(retry_key, "retry_key"),
            "acquisition_token": _optional_identifier(acquisition_token, "acquisition_token"),
        }
        digest = _request_digest(request)
        replay = self._ledger.replay("terminal-uncertain", retry_key, digest)
        if replay is not None:
            return replay[0]
        current = self.get(invocation_id)
        if current.state is not InvocationState.TERMINAL_OPENING:
            raise ValueError("terminal handoff was not reserved")
        if (
            acquisition_token is not None
            and current.terminal_acquisition_token != acquisition_token
        ):
            raise ValueError("terminal handoff acquisition token mismatch")
        if current.revision != expected_revision:
            raise ValueError("invocation revision conflict")
        now = self._now()
        receipt = replace(
            current,
            state=InvocationState.TERMINAL_UNCERTAIN,
            revision=current.revision + 1,
            updated_at=now,
        )
        return self._ledger.replace(
            "terminal-uncertain", retry_key, digest, expected_revision, receipt
        )

    def reconcile_terminal_handoff(
        self,
        invocation_id: str,
        *,
        expected_revision: int,
        retry_key: str,
        outcome: TerminalReconciliationOutcome,
        evidence_ref: str,
    ) -> InvocationReceipt:
        if not isinstance(outcome, TerminalReconciliationOutcome):
            raise ValueError("outcome must be a TerminalReconciliationOutcome")
        request = {
            "invocation_id": _identifier(invocation_id, "invocation_id"),
            "expected_revision": _nonnegative(expected_revision, "expected_revision"),
            "retry_key": _identifier(retry_key, "retry_key"),
            "outcome": outcome.value,
            "evidence_ref": _reference(evidence_ref, "evidence_ref"),
        }
        digest = _request_digest(request)
        replay = self._ledger.replay("terminal-reconcile", retry_key, digest)
        if replay is not None:
            return replay[0]
        current = self.get(invocation_id)
        if current.state is not InvocationState.TERMINAL_UNCERTAIN:
            raise ValueError("only an uncertain terminal handoff can be reconciled")
        if current.revision != expected_revision:
            raise ValueError("invocation revision conflict")
        now = self._now()
        receipt = replace(
            current,
            state=InvocationState.PREPARED,
            revision=current.revision + 1,
            updated_at=now,
            terminal_handoff_id=None,
            terminal_reference=None,
            terminal_accepted_at=None,
            terminal_handoff_digest=None,
            terminal_evidence_json=None,
            terminal_acquisition_token=None,
            terminal_reconciliation_ref=evidence_ref,
        )
        return self._ledger.replace(
            "terminal-reconcile",
            retry_key,
            digest,
            expected_revision,
            receipt,
        )

    def checkpoint(
        self,
        invocation_id: str,
        *,
        expected_revision: int,
        retry_key: str,
        reason: str = "checkpoint",
    ) -> InvocationReceipt:
        request = {
            "invocation_id": _identifier(invocation_id, "invocation_id"),
            "expected_revision": _nonnegative(expected_revision, "expected_revision"),
            "retry_key": _identifier(retry_key, "retry_key"),
            "reason": _reference(reason, "checkpoint reason"),
        }
        digest = _request_digest(request)
        replay = self._ledger.replay("checkpoint", retry_key, digest)
        if replay is not None:
            return replay[0]
        current = self.get(invocation_id)
        if current.state not in _NORMAL_TRANSITION_STATES:
            if current.state is InvocationState.TERMINAL_UNCERTAIN:
                raise ValueError("cannot checkpoint while terminal handoff is uncertain")
            raise ValueError("cannot checkpoint a terminal invocation state")
        if current.revision != expected_revision:
            raise ValueError("invocation revision conflict")
        now = self._now()
        receipt = replace(
            current,
            state=InvocationState.CHECKPOINTED,
            revision=current.revision + 1,
            updated_at=now,
            checkpoint_reason=reason,
            checkpointed_at=now,
        )
        return self._ledger.replace("checkpoint", retry_key, digest, expected_revision, receipt)

    def complete(
        self,
        invocation_id: str,
        *,
        expected_revision: int,
        retry_key: str,
        result_ref: str | None,
    ) -> InvocationReceipt:
        request = {
            "invocation_id": _identifier(invocation_id, "invocation_id"),
            "expected_revision": _nonnegative(expected_revision, "expected_revision"),
            "retry_key": _identifier(retry_key, "retry_key"),
            "result_ref": _optional_reference(result_ref, "result_ref"),
        }
        digest = _request_digest(request)
        replay = self._ledger.replay("complete", retry_key, digest)
        if replay is not None:
            return replay[0]
        current = self.get(invocation_id)
        if current.state not in _NORMAL_TRANSITION_STATES:
            if current.state is InvocationState.TERMINAL_UNCERTAIN:
                raise ValueError("cannot complete while terminal handoff is uncertain")
            raise ValueError("cannot complete a terminal invocation state")
        if current.revision != expected_revision:
            raise ValueError("invocation revision conflict")
        now = self._now()
        receipt = replace(
            current,
            state=InvocationState.COMPLETED,
            revision=current.revision + 1,
            updated_at=now,
            completed_at=now,
            result_ref=result_ref,
        )
        return self._ledger.replace("complete", retry_key, digest, expected_revision, receipt)


__all__ = [
    "FocusChangeRequest",
    "InvocationLedger",
    "InvocationReceipt",
    "InvocationService",
    "InvocationState",
    "MemoryInvocationLedger",
    "OpenInvocationRequest",
    "ProjectionReference",
    "RuntimeStoreInvocationLedger",
    "TerminalHandoffReservation",
    "TerminalReconciliationOutcome",
]
