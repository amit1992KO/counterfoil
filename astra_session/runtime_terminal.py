"""Terminal-first runtime handoff for manual, provider-owned CLI invocation.

This module opens a project terminal only.  It never starts Codex, Claude, Gemini, a shell
command, or any provider transport, and it makes no provider session/event/context claims.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import uuid
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Protocol

from .invocations import (
    FocusChangeRequest,
    InvocationReceipt,
    InvocationService,
    InvocationState,
)
from .provider_capabilities import ProviderCapabilities
from .runtime_store import RuntimeReadView

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ENVIRONMENT_NAMES = (
    "ASTRA_PROJECT_ID",
    "ASTRA_REPLICA_ID",
    "ASTRA_RUNTIME_ID",
    "ASTRA_INVOCATION_ID",
    "ASTRA_PROJECTION_PATH",
    "ASTRA_PROJECTION_DIGEST",
)
_MANUAL_COMMANDS = {
    ("codex", "0.155.1"): (
        "codex",
        "session_tests/fixtures/providers/codex-0.155.1.json",
    ),
    ("claude", "2.1.257"): (
        "claude",
        "session_tests/fixtures/providers/claude-2.1.257.json",
    ),
}


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{label} must be a valid identifier")
    return value


def _reference(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2_000
        or any(character in value for character in ("\x00", "\r", "\n"))
    ):
        raise ValueError(f"{label} must be bounded single-line text")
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


@dataclass(frozen=True)
class ProviderCommandChoice:
    """One verified local subscription CLI the operator may invoke manually."""

    provider: str
    version: str
    argv: tuple[str, ...]
    local_probe: str
    observed_at: str

    def __post_init__(self) -> None:
        _identifier(self.provider, "provider")
        _reference(self.version, "provider version")
        if self.argv not in {("codex",), ("claude",)}:
            raise ValueError("manual provider argv must be an approved single executable")
        _reference(self.local_probe, "local probe")
        _reference(self.observed_at, "observed_at")

    def as_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "version": self.version,
            "argv": list(self.argv),
            "local_probe": self.local_probe,
            "observed_at": self.observed_at,
        }


@dataclass(frozen=True)
class TerminalLaunchResult:
    opened: bool
    terminal_reference: str | None

    def __post_init__(self) -> None:
        if type(self.opened) is not bool:
            raise ValueError("opened must be a boolean")
        if self.terminal_reference is not None:
            _reference(self.terminal_reference, "terminal_reference")
        if self.opened and self.terminal_reference is None:
            raise ValueError("an opened terminal requires a reference")


class TerminalLauncher(Protocol):
    def open_terminal(
        self, *, cwd: Path, environment: Mapping[str, str]
    ) -> TerminalLaunchResult: ...


class MacOSTerminalLauncher:
    """Open a fresh Terminal.app instance using literal argv and environment additions."""

    def __init__(
        self,
        *,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> None:
        self._runner = runner

    def open_terminal(
        self, *, cwd: Path, environment: Mapping[str, str]
    ) -> TerminalLaunchResult:
        project = _project_cwd(cwd)
        if tuple(environment) != _ENVIRONMENT_NAMES or any(
            not isinstance(value, str) or "\x00" in value or "\r" in value or "\n" in value
            for value in environment.values()
        ):
            raise ValueError("terminal launcher requires the exact safe ASTRA environment")
        argv = ["/usr/bin/open", "-n", "-a", "Terminal"]
        for name in _ENVIRONMENT_NAMES:
            argv.extend(("--env", f"{name}={environment[name]}"))
        argv.append(str(project))
        completed = self._runner(
            argv,
            cwd=project,
            env=None,
            shell=False,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if not isinstance(completed, subprocess.CompletedProcess):
            raise ValueError("terminal launcher returned an invalid process result")
        if completed.returncode != 0:
            return TerminalLaunchResult(False, None)
        return TerminalLaunchResult(True, "macos-launch-services:accepted")


@dataclass(frozen=True)
class TerminalHandoffReceipt:
    handoff_id: str
    invocation_id: str
    predecessor_invocation_id: str | None
    project_cwd: str
    environment: tuple[tuple[str, str], ...]
    command_choices: tuple[ProviderCommandChoice, ...]
    terminal_opened: bool
    terminal_reference: str | None
    opened_at: str
    provider: str | None = None
    provider_version: str | None = None
    provider_session_id: str | None = None
    provider_events_observed: bool = False
    projection_read_observed: bool = False
    model_compliance_observed: bool = False

    def __post_init__(self) -> None:
        _identifier(self.handoff_id, "handoff_id")
        _identifier(self.invocation_id, "invocation_id")
        if self.predecessor_invocation_id is not None:
            _identifier(self.predecessor_invocation_id, "predecessor_invocation_id")
        project = Path(_reference(self.project_cwd, "project_cwd"))
        if not project.is_absolute() or ".." in project.parts:
            raise ValueError("project_cwd must be an absolute normalized path")
        if (
            not isinstance(self.environment, tuple)
            or tuple(name for name, _value in self.environment) != _ENVIRONMENT_NAMES
            or any(
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[1], str)
                or "\x00" in item[1]
                for item in self.environment
            )
        ):
            raise ValueError("environment must contain exactly the six ASTRA handoff values")
        if not self.command_choices or any(
            not isinstance(choice, ProviderCommandChoice) for choice in self.command_choices
        ):
            raise ValueError("command_choices must contain verified provider choices")
        if type(self.terminal_opened) is not bool or not self.terminal_opened:
            raise ValueError("a handoff receipt proves only a successful terminal open")
        if self.terminal_reference is not None:
            _reference(self.terminal_reference, "terminal_reference")
        _timestamp(self.opened_at, "opened_at")
        if any(
            value is not None
            for value in (self.provider, self.provider_version, self.provider_session_id)
        ):
            raise ValueError("manual terminal handoff cannot claim provider identity")
        if any(
            type(value) is not bool or value
            for value in (
                self.provider_events_observed,
                self.projection_read_observed,
                self.model_compliance_observed,
            )
        ):
            raise ValueError("manual terminal handoff cannot claim provider observations")

    def as_dict(self) -> dict[str, object]:
        return {
            "handoff_id": self.handoff_id,
            "invocation_id": self.invocation_id,
            "predecessor_invocation_id": self.predecessor_invocation_id,
            "project_cwd": self.project_cwd,
            "environment": dict(self.environment),
            "command_choices": [choice.as_dict() for choice in self.command_choices],
            "terminal_opened": self.terminal_opened,
            "terminal_reference": self.terminal_reference,
            "opened_at": self.opened_at,
            "provider": self.provider,
            "provider_version": self.provider_version,
            "provider_session_id": self.provider_session_id,
            "provider_events_observed": self.provider_events_observed,
            "projection_read_observed": self.projection_read_observed,
            "model_compliance_observed": self.model_compliance_observed,
        }


def manual_command_choices(
    capabilities: tuple[ProviderCapabilities, ...],
) -> tuple[ProviderCommandChoice, ...]:
    if not isinstance(capabilities, tuple) or not capabilities:
        raise ValueError("at least one provider capability manifest is required")
    choices: list[ProviderCommandChoice] = []
    seen: set[str] = set()
    for manifest in capabilities:
        if not isinstance(manifest, ProviderCapabilities):
            raise ValueError("capabilities must contain ProviderCapabilities values")
        key = (manifest.provider, manifest.version)
        supported = _MANUAL_COMMANDS.get(key)
        authentication = manifest.authentication
        if (
            supported is None
            or authentication.status != "native"
            or authentication.owner != "provider"
            or authentication.decision != "delegate"
            or not authentication.verified
            or authentication.proof.local_probe != supported[1]
        ):
            raise ValueError(
                f"unsupported manual provider surface: {manifest.provider}/{manifest.version}"
            )
        if manifest.provider in seen:
            raise ValueError("duplicate provider command choice")
        seen.add(manifest.provider)
        choices.append(
            ProviderCommandChoice(
                provider=manifest.provider,
                version=manifest.version,
                argv=(supported[0],),
                local_probe=supported[1],
                observed_at=authentication.proof.observed_at,
            )
        )
    return tuple(choices)


def _project_cwd(path: Path) -> Path:
    if not isinstance(path, Path) or not path.is_absolute():
        raise ValueError("project_cwd must be an absolute Path")
    if path.is_symlink() or not path.is_dir():
        raise ValueError("project_cwd must be an existing non-symlink directory")
    resolved = path.resolve(strict=True)
    if resolved != path:
        raise ValueError("project_cwd must be normalized")
    return path


def _verify_projection(receipt: InvocationReceipt, project: Path) -> None:
    path = Path(receipt.projection.path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("projection path must be an existing non-symlink file")
    resolved = path.resolve(strict=True)
    if resolved != path:
        raise ValueError("projection path must be normalized")
    try:
        path.relative_to(project)
    except ValueError as exc:
        raise ValueError("projection path must remain inside the project cwd") from exc
    stat = path.stat()
    if stat.st_size != receipt.projection.byte_count:
        raise ValueError("projection byte count does not match the immutable receipt")
    digest = hashlib.sha256()
    with path.open("rb") as projection_file:
        for chunk in iter(lambda: projection_file.read(64 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != receipt.projection.digest:
        raise ValueError("projection digest does not match the immutable receipt")


def _projection_launch_guard(
    receipt: InvocationReceipt,
    view: RuntimeReadView | None,
) -> object:
    if view is None:
        return nullcontext()
    if not isinstance(view, RuntimeReadView):
        raise ValueError("projection_view must be a RuntimeReadView")
    if (
        view.address != receipt.runtime
        or view.governing_address != receipt.runtime
        or view.principal.invocation_id != receipt.invocation_id
        or view.principal.agent_id != receipt.agent_id
    ):
        raise ValueError("projection view authority does not match the invocation")
    built = view.get_projection(
        receipt.projection.projection_id,
        receipt.projection.digest,
    )
    projection = built.receipt
    if (
        projection.status != "ready"
        or projection.runtime != receipt.runtime
        or projection.invocation_id != receipt.invocation_id
        or projection.agent_id != receipt.agent_id
        or projection.work_ref != receipt.work_ref
        or projection.byte_count != receipt.projection.byte_count
        or projection.digest != receipt.projection.digest
    ):
        raise ValueError("Task 7 projection authority does not match the invocation")
    return view.guard_projection_launch(built)


def _environment(receipt: InvocationReceipt) -> tuple[tuple[str, str], ...]:
    values = (
        ("ASTRA_PROJECT_ID", receipt.runtime.project_id),
        ("ASTRA_REPLICA_ID", receipt.runtime.replica_id),
        ("ASTRA_RUNTIME_ID", receipt.runtime.runtime_id),
        ("ASTRA_INVOCATION_ID", receipt.invocation_id),
        ("ASTRA_PROJECTION_PATH", receipt.projection.path),
        ("ASTRA_PROJECTION_DIGEST", receipt.projection.digest),
    )
    if any("\x00" in value for _name, value in values):
        raise ValueError("terminal environment values cannot contain NUL bytes")
    return values


def _handoff_digest(
    receipt: InvocationReceipt,
    project: Path,
    environment: tuple[tuple[str, str], ...],
    choices: tuple[ProviderCommandChoice, ...],
) -> str:
    value = {
        "invocation_id": receipt.invocation_id,
        "runtime": receipt.runtime.as_dict(),
        "projection_id": receipt.projection.projection_id,
        "projection_digest": receipt.projection.digest,
        "project_cwd": str(project),
        "environment": dict(environment),
        "command_choices": [choice.as_dict() for choice in choices],
    }
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class RuntimeTerminalService:
    def __init__(
        self,
        invocations: InvocationService,
        launcher: TerminalLauncher,
        *,
        clock: Callable[[], str] | None = None,
        handoff_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if not isinstance(invocations, InvocationService):
            raise ValueError("invocations must be an InvocationService")
        self._invocations = invocations
        self._launcher = launcher
        self._clock = clock or (lambda: datetime.now(UTC).isoformat())
        self._handoff_id_factory = handoff_id_factory or (lambda: f"handoff-{uuid.uuid4()}")
        self._lock = RLock()

    def _receipt(
        self,
        invocation: InvocationReceipt,
        project: Path,
        environment: tuple[tuple[str, str], ...],
        choices: tuple[ProviderCommandChoice, ...],
    ) -> TerminalHandoffReceipt:
        if (
            invocation.state is not InvocationState.TERMINAL_OPENED
            or invocation.terminal_handoff_id is None
            or invocation.terminal_opened_at is None
        ):
            raise ValueError("invocation has no successful terminal handoff")
        return TerminalHandoffReceipt(
            handoff_id=invocation.terminal_handoff_id,
            invocation_id=invocation.invocation_id,
            predecessor_invocation_id=invocation.predecessor_invocation_id,
            project_cwd=str(project),
            environment=environment,
            command_choices=choices,
            terminal_opened=True,
            terminal_reference=invocation.terminal_reference,
            opened_at=invocation.terminal_opened_at,
        )

    def open(
        self,
        *,
        invocation_id: str,
        expected_revision: int,
        retry_key: str,
        project_cwd: Path,
        capabilities: tuple[ProviderCapabilities, ...],
        projection_view: RuntimeReadView | None = None,
    ) -> TerminalHandoffReceipt:
        project = _project_cwd(project_cwd)
        choices = manual_command_choices(capabilities)
        with self._lock:
            current = self._invocations.get(invocation_id)
            _verify_projection(current, project)
            environment = _environment(current)
            digest = _handoff_digest(current, project, environment, choices)
            guard = _projection_launch_guard(current, projection_view)
            with guard:
                reserved = self._invocations.begin_terminal_handoff(
                    invocation_id,
                    expected_revision=expected_revision,
                    retry_key=retry_key,
                    handoff_digest=digest,
                )
                if reserved.state is InvocationState.TERMINAL_OPENED:
                    return self._receipt(reserved, project, environment, choices)
                if reserved.state is InvocationState.TERMINAL_UNCERTAIN:
                    raise ValueError(
                        "terminal handoff is uncertain and cannot be retried automatically"
                    )
                if current.state is not InvocationState.PREPARED:
                    if reserved.state is InvocationState.TERMINAL_OPENING:
                        self._invocations.mark_terminal_uncertain(
                            invocation_id,
                            expected_revision=reserved.revision,
                            retry_key=retry_key,
                        )
                    raise ValueError(
                        "terminal handoff is uncertain and cannot be retried automatically"
                    )
                try:
                    result = self._launcher.open_terminal(
                        cwd=project,
                        environment=dict(environment),
                    )
                except BaseException:
                    self._invocations.mark_terminal_uncertain(
                        invocation_id,
                        expected_revision=reserved.revision,
                        retry_key=retry_key,
                    )
                    raise
                if not isinstance(result, TerminalLaunchResult) or not result.opened:
                    self._invocations.mark_terminal_uncertain(
                        invocation_id,
                        expected_revision=reserved.revision,
                        retry_key=retry_key,
                    )
                    raise ValueError("terminal launcher did not prove a successful open")
                opened_at = _timestamp(self._clock(), "clock result")
                handoff_id = _identifier(self._handoff_id_factory(), "handoff_id")
                confirmed = self._invocations.confirm_terminal_handoff(
                    invocation_id,
                    expected_revision=reserved.revision,
                    retry_key=retry_key,
                    handoff_id=handoff_id,
                    terminal_reference=result.terminal_reference,
                    opened_at=opened_at,
                )
                return self._receipt(confirmed, project, environment, choices)

    def change_focus(
        self,
        request: FocusChangeRequest,
        *,
        terminal_retry_key: str,
        project_cwd: Path,
        capabilities: tuple[ProviderCapabilities, ...],
    ) -> TerminalHandoffReceipt:
        focused = self._invocations.change_focus(request)
        return self.open(
            invocation_id=focused.invocation_id,
            expected_revision=focused.revision,
            retry_key=terminal_retry_key,
            project_cwd=project_cwd,
            capabilities=capabilities,
        )


__all__ = [
    "ProviderCommandChoice",
    "MacOSTerminalLauncher",
    "RuntimeTerminalService",
    "TerminalHandoffReceipt",
    "TerminalLaunchResult",
    "TerminalLauncher",
    "manual_command_choices",
]
