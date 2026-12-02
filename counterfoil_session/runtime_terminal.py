"""Prepare a fresh terminal for an operator-run subscription CLI.

No provider command, model, network transport, API key, or provider session is started here.
The only external effects are bounded ``--version`` probes and the injected terminal launcher.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Protocol, Self

from .invocations import (
    FocusChangeRequest,
    InvocationReceipt,
    InvocationService,
    InvocationState,
)
from .provider_capabilities import ProviderCapabilities
from .runtime_store import RuntimeReadView
from .store import COUNTERFOIL_CORRELATION_ENVIRONMENT_NAMES

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ENVIRONMENT_NAMES = (
    "COUNTERFOIL_PROJECT_ID",
    "COUNTERFOIL_REPLICA_ID",
    "COUNTERFOIL_RUNTIME_ID",
    "COUNTERFOIL_INVOCATION_ID",
    "COUNTERFOIL_PROJECTION_PATH",
    "COUNTERFOIL_PROJECTION_DIGEST",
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


def _text(value: object, label: str, maximum: int = 8_000) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(character in value for character in ("\x00", "\r", "\n"))
    ):
        raise ValueError(f"{label} must be bounded single-line text")
    return value


def _timestamp(value: object, label: str) -> str:
    text = _text(value, label)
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


def _safe_argv(value: object, label: str) -> tuple[str, ...]:
    if (
        not isinstance(value, (list, tuple))
        or not value
        or len(value) > 64
        or any(
            not isinstance(item, str)
            or not item
            or len(item) > 8_000
            or any(character in item for character in ("\x00", "\r", "\n"))
            for item in value
        )
    ):
        raise ValueError(f"{label} must be nonempty literal argv")
    return tuple(value)


@dataclass(frozen=True)
class ExecutableObservation:
    executable_path: str
    version: str
    observed_at: str

    def __post_init__(self) -> None:
        path = Path(_text(self.executable_path, "executable_path"))
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("executable_path must be absolute and normalized")
        _text(self.version, "version")
        _timestamp(self.observed_at, "observed_at")

    def as_dict(self) -> dict[str, str]:
        return {
            "executable_path": self.executable_path,
            "version": self.version,
            "observed_at": self.observed_at,
        }


class ExecutableProbe(Protocol):
    def probe(self, executable: str, expected_version: str) -> ExecutableObservation: ...


class LocalExecutableProbe:
    """Resolve a local executable and run only a bounded ``--version`` observation."""

    def __init__(
        self,
        *,
        resolver: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self._resolver = resolver
        self._runner = runner
        self._clock = clock or (lambda: datetime.now(UTC).isoformat())

    def probe(self, executable: str, expected_version: str) -> ExecutableObservation:
        executable = _identifier(executable, "executable")
        expected_version = _text(expected_version, "expected_version")
        resolved = self._resolver(executable)
        if resolved is None:
            raise ValueError(f"manual provider executable is not installed: {executable}")
        path = Path(resolved)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("resolved provider executable path is unsafe")
        try:
            path = path.resolve(strict=True)
        except OSError as exc:
            raise ValueError("resolved provider executable is unavailable") from exc
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError("resolved provider executable is not an executable file")
        completed = self._runner(
            [str(path), "--version"],
            shell=False,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
        )
        if not isinstance(completed, subprocess.CompletedProcess) or completed.returncode != 0:
            raise ValueError(f"manual provider version probe failed: {executable}")
        output = (completed.stdout + b"\n" + completed.stderr)[:4097]
        if len(output) > 4096:
            raise ValueError("manual provider version output exceeded its bound")
        try:
            version_output = output.decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise ValueError("manual provider version output is not UTF-8") from exc
        pattern = rf"(?<![0-9A-Za-z.]){re.escape(expected_version)}(?![0-9A-Za-z.])"
        if re.search(pattern, version_output) is None:
            raise ValueError(f"manual provider version mismatch: expected {expected_version}")
        return ExecutableObservation(
            str(path),
            expected_version,
            _timestamp(self._clock(), "probe clock result"),
        )


@dataclass(frozen=True)
class ProviderCommandChoice:
    provider: str
    version: str
    argv: tuple[str, ...]
    local_probe: str
    observed_at: str

    def __post_init__(self) -> None:
        _identifier(self.provider, "provider")
        _text(self.version, "provider version")
        argv = _safe_argv(self.argv, "manual provider argv")
        if len(argv) != 1 or not Path(argv[0]).is_absolute():
            raise ValueError("manual provider argv must contain one absolute executable")
        _text(self.local_probe, "local_probe")
        _timestamp(self.observed_at, "observed_at")

    def as_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "version": self.version,
            "argv": list(self.argv),
            "local_probe": self.local_probe,
            "observed_at": self.observed_at,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        if not isinstance(value, dict) or set(value) != {
            "provider",
            "version",
            "argv",
            "local_probe",
            "observed_at",
        }:
            raise ValueError("stored provider command choice is invalid")
        return cls(
            _identifier(value["provider"], "provider"),
            _text(value["version"], "version"),
            _safe_argv(value["argv"], "argv"),
            _text(value["local_probe"], "local_probe"),
            _timestamp(value["observed_at"], "observed_at"),
        )


@dataclass(frozen=True)
class ProjectionFileIdentity:
    device: int
    inode: int
    byte_count: int
    mode: int
    owner_uid: int
    digest: str

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value < 0
            for value in (self.device, self.inode, self.byte_count, self.mode, self.owner_uid)
        ):
            raise ValueError("projection file identity integers must be nonnegative")
        if self.mode != 0o600:
            raise ValueError("projection file identity must record mode 0600")
        if not isinstance(self.digest, str) or _DIGEST.fullmatch(self.digest) is None:
            raise ValueError("projection file identity requires a SHA-256 digest")

    def as_dict(self) -> dict[str, object]:
        return {
            "device": self.device,
            "inode": self.inode,
            "byte_count": self.byte_count,
            "mode": self.mode,
            "owner_uid": self.owner_uid,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        if not isinstance(value, dict) or set(value) != {
            "device",
            "inode",
            "byte_count",
            "mode",
            "owner_uid",
            "digest",
        }:
            raise ValueError("stored projection identity is invalid")
        return cls(**value)  # type: ignore[arg-type]


@dataclass(frozen=True)
class TerminalLaunchResult:
    accepted: bool
    launcher_reference: str | None
    argv: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.accepted) is not bool:
            raise ValueError("accepted must be a boolean")
        if self.launcher_reference is not None:
            _text(self.launcher_reference, "launcher_reference")
        _safe_argv(self.argv, "launcher argv")
        if self.accepted and self.launcher_reference is None:
            raise ValueError("launcher acceptance requires a reference")


class TerminalLauncher(Protocol):
    def open_terminal(
        self, *, cwd: Path, environment: Mapping[str, str]
    ) -> TerminalLaunchResult: ...


class MacOSTerminalLauncher:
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
            not isinstance(value, str) or any(c in value for c in ("\x00", "\r", "\n"))
            for value in environment.values()
        ):
            raise ValueError(
                "terminal launcher requires the exact safe COUNTERFOIL environment"
            )
        argv = ["/usr/bin/open", "-n", "-a", "Terminal"]
        for name in _ENVIRONMENT_NAMES:
            argv.extend(("--env", f"{name}={environment[name]}"))
        argv.append(str(project))
        completed = self._runner(
            argv,
            cwd=project,
            env={
                key: value
                for key, value in os.environ.items()
                if key not in COUNTERFOIL_CORRELATION_ENVIRONMENT_NAMES
            },
            shell=False,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        if not isinstance(completed, subprocess.CompletedProcess):
            raise ValueError("terminal launcher returned an invalid process result")
        if completed.returncode != 0:
            return TerminalLaunchResult(False, None, tuple(argv))
        return TerminalLaunchResult(
            True,
            "macos-launch-services:accepted",
            tuple(argv),
        )


@dataclass(frozen=True)
class TerminalHandoffReceipt:
    handoff_id: str
    invocation_id: str
    retry_key: str
    expected_revision: int
    predecessor_invocation_id: str | None
    project_cwd: str
    environment: tuple[tuple[str, str], ...]
    command_choices: tuple[ProviderCommandChoice, ...]
    projection_identity: ProjectionFileIdentity
    launcher_accepted: bool
    launcher_reference: str
    launcher_argv: tuple[str, ...]
    accepted_at: str
    terminal_visible_observed: bool = False
    provider: str | None = None
    provider_version: str | None = None
    provider_session_id: str | None = None
    provider_events_observed: bool = False
    projection_read_observed: bool = False
    model_compliance_observed: bool = False

    def __post_init__(self) -> None:
        _identifier(self.handoff_id, "handoff_id")
        _identifier(self.invocation_id, "invocation_id")
        _identifier(self.retry_key, "retry_key")
        if type(self.expected_revision) is not int or self.expected_revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        project = Path(_text(self.project_cwd, "project_cwd"))
        if not project.is_absolute() or ".." in project.parts:
            raise ValueError("project_cwd must be absolute and normalized")
        if tuple(name for name, _ in self.environment) != _ENVIRONMENT_NAMES or any(
            not isinstance(value, str)
            or any(character in value for character in ("\x00", "\r", "\n"))
            for _, value in self.environment
        ):
            raise ValueError("environment must contain exactly six COUNTERFOIL values")
        if not self.command_choices:
            raise ValueError("command_choices cannot be empty")
        if not isinstance(self.projection_identity, ProjectionFileIdentity):
            raise ValueError("projection_identity is required")
        if type(self.launcher_accepted) is not bool or not self.launcher_accepted:
            raise ValueError("receipt requires launcher acceptance")
        _text(self.launcher_reference, "launcher_reference")
        _safe_argv(self.launcher_argv, "launcher_argv")
        _timestamp(self.accepted_at, "accepted_at")
        if any(
            value is not None
            for value in (self.provider, self.provider_version, self.provider_session_id)
        ) or any(
            (
                self.terminal_visible_observed,
                self.provider_events_observed,
                self.projection_read_observed,
                self.model_compliance_observed,
            )
        ):
            raise ValueError("manual handoff cannot claim terminal/provider observations")

    def as_dict(self) -> dict[str, object]:
        return {
            "schema": "terminal-handoff-evidence-v1",
            "handoff_id": self.handoff_id,
            "invocation_id": self.invocation_id,
            "retry_key": self.retry_key,
            "expected_revision": self.expected_revision,
            "predecessor_invocation_id": self.predecessor_invocation_id,
            "project_cwd": self.project_cwd,
            "environment": dict(self.environment),
            "command_choices": [choice.as_dict() for choice in self.command_choices],
            "projection_identity": self.projection_identity.as_dict(),
            "launcher_accepted": self.launcher_accepted,
            "launcher_reference": self.launcher_reference,
            "launcher_argv": list(self.launcher_argv),
            "accepted_at": self.accepted_at,
            "terminal_visible_observed": self.terminal_visible_observed,
            "provider": self.provider,
            "provider_version": self.provider_version,
            "provider_session_id": self.provider_session_id,
            "provider_events_observed": self.provider_events_observed,
            "projection_read_observed": self.projection_read_observed,
            "model_compliance_observed": self.model_compliance_observed,
        }

    @classmethod
    def from_dict(cls, value: object) -> Self:
        if not isinstance(value, dict) or value.get("schema") != "terminal-handoff-evidence-v1":
            raise ValueError("stored terminal handoff evidence is invalid")
        fields = dict(value)
        fields.pop("schema")
        environment = fields.pop("environment")
        choices = fields.pop("command_choices")
        identity = fields.pop("projection_identity")
        argv = fields.pop("launcher_argv")
        if not isinstance(environment, dict) or not isinstance(choices, list):
            raise ValueError("stored terminal handoff evidence is invalid")
        return cls(
            environment=tuple((name, environment[name]) for name in _ENVIRONMENT_NAMES),
            command_choices=tuple(ProviderCommandChoice.from_dict(item) for item in choices),
            projection_identity=ProjectionFileIdentity.from_dict(identity),
            launcher_argv=_safe_argv(argv, "launcher_argv"),
            **fields,  # type: ignore[arg-type]
        )


def manual_command_choices(
    capabilities: tuple[ProviderCapabilities, ...],
    probe: ExecutableProbe,
) -> tuple[ProviderCommandChoice, ...]:
    if not isinstance(capabilities, tuple) or not capabilities:
        raise ValueError("at least one provider capability manifest is required")
    choices: list[ProviderCommandChoice] = []
    seen: set[str] = set()
    for manifest in capabilities:
        if not isinstance(manifest, ProviderCapabilities):
            raise ValueError("capabilities must contain ProviderCapabilities values")
        supported = _MANUAL_COMMANDS.get((manifest.provider, manifest.version))
        auth = manifest.authentication
        if (
            supported is None
            or auth.status != "native"
            or auth.owner != "provider"
            or auth.decision != "delegate"
            or not auth.verified
            or auth.proof.local_probe != supported[1]
        ):
            raise ValueError(
                f"unsupported manual provider surface: {manifest.provider}/{manifest.version}"
            )
        if manifest.provider in seen:
            raise ValueError("duplicate provider command choice")
        seen.add(manifest.provider)
        observed = probe.probe(supported[0], manifest.version)
        if observed.version != manifest.version:
            raise ValueError("manual provider version mismatch")
        choices.append(
            ProviderCommandChoice(
                manifest.provider,
                manifest.version,
                (observed.executable_path,),
                supported[1],
                observed.observed_at,
            )
        )
    return tuple(choices)


def _project_cwd(path: Path) -> Path:
    if not isinstance(path, Path) or not path.is_absolute():
        raise ValueError("project_cwd must be an absolute Path")
    if path.is_symlink() or not path.is_dir() or path.resolve(strict=True) != path:
        raise ValueError("project_cwd must be an exact non-symlink directory")
    return path


@contextmanager
def _open_projection(
    receipt: InvocationReceipt,
    project: Path,
) -> Iterator[tuple[ProjectionFileIdentity, int]]:
    path = Path(receipt.projection.path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("projection path must be absolute and normalized")
    if path.is_symlink():
        raise ValueError("projection path must not be a symlink")
    try:
        if path.resolve(strict=True) != path:
            raise ValueError("projection path cannot traverse symlink directories")
    except OSError as exc:
        raise ValueError("projection path must be an existing regular file") from exc
    try:
        path.relative_to(project)
    except ValueError as exc:
        raise ValueError("projection path must remain inside project cwd") from exc
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        if path.is_symlink():
            raise ValueError("projection path must not be a symlink") from exc
        raise ValueError("projection path must be an existing regular file") from exc
    try:
        observed = os.fstat(descriptor)
        if not stat.S_ISREG(observed.st_mode):
            raise ValueError("projection path must be a regular file")
        if stat.S_IMODE(observed.st_mode) != 0o600:
            raise ValueError("projection file must have exact private mode 0600")
        if observed.st_uid != os.getuid():
            raise ValueError("projection file must be owned by the current user")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 64 * 1024):
            digest.update(chunk)
        identity = ProjectionFileIdentity(
            observed.st_dev,
            observed.st_ino,
            observed.st_size,
            stat.S_IMODE(observed.st_mode),
            observed.st_uid,
            digest.hexdigest(),
        )
        if (
            identity.byte_count != receipt.projection.byte_count
            or identity.digest != receipt.projection.digest
        ):
            raise ValueError("projection digest or byte count does not match invocation")
        _assert_projection_path_identity(path, identity)
        yield identity, descriptor
    finally:
        os.close(descriptor)


def _assert_projection_path_identity(path: Path, identity: ProjectionFileIdentity) -> None:
    try:
        observed = path.lstat()
    except OSError as exc:
        raise ValueError("projection path identity changed during terminal launch") from exc
    if stat.S_ISLNK(observed.st_mode):
        raise ValueError("projection path identity changed to a symlink")
    if (observed.st_dev, observed.st_ino, observed.st_size) != (
        identity.device,
        identity.inode,
        identity.byte_count,
    ):
        raise ValueError("projection path identity changed during terminal launch")


def _assert_projection_descriptor_identity(
    descriptor: int,
    identity: ProjectionFileIdentity,
) -> None:
    observed = os.fstat(descriptor)
    if (
        not stat.S_ISREG(observed.st_mode)
        or stat.S_IMODE(observed.st_mode) != 0o600
        or observed.st_uid != identity.owner_uid
        or (observed.st_dev, observed.st_ino, observed.st_size)
        != (identity.device, identity.inode, identity.byte_count)
    ):
        raise ValueError("projection descriptor identity changed during terminal launch")
    os.lseek(descriptor, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while chunk := os.read(descriptor, 64 * 1024):
        digest.update(chunk)
    if digest.hexdigest() != identity.digest:
        raise ValueError("projection descriptor digest changed during terminal launch")


def _projection_launch_guard(receipt: InvocationReceipt, view: RuntimeReadView) -> object:
    if not isinstance(view, RuntimeReadView):
        raise ValueError("internally resolved projection authority is invalid")
    if (
        view.address != receipt.runtime
        or view.governing_address != receipt.runtime
        or view.principal.invocation_id != receipt.invocation_id
        or view.principal.agent_id != receipt.agent_id
    ):
        raise ValueError("projection view authority does not match invocation")
    built = view.get_projection(receipt.projection.projection_id, receipt.projection.digest)
    projection = built.receipt
    if (
        projection.status != "ready"
        or projection.runtime != receipt.runtime
        or projection.invocation_id != receipt.invocation_id
        or projection.agent_id != receipt.agent_id
        or projection.work_ref != receipt.work_ref
        or projection.byte_count != receipt.projection.byte_count
    ):
        raise ValueError("Persisted projection authority does not match invocation")
    return view.guard_projection_launch(built)


def _environment(receipt: InvocationReceipt) -> tuple[tuple[str, str], ...]:
    values = (
        ("COUNTERFOIL_PROJECT_ID", receipt.runtime.project_id),
        ("COUNTERFOIL_REPLICA_ID", receipt.runtime.replica_id),
        ("COUNTERFOIL_RUNTIME_ID", receipt.runtime.runtime_id),
        ("COUNTERFOIL_INVOCATION_ID", receipt.invocation_id),
        ("COUNTERFOIL_PROJECTION_PATH", receipt.projection.path),
        ("COUNTERFOIL_PROJECTION_DIGEST", receipt.projection.digest),
    )
    if any(any(c in value for c in ("\x00", "\r", "\n")) for _, value in values):
        raise ValueError("terminal environment values must be safe single-line text")
    return values


class RuntimeTerminalService:
    def __init__(
        self,
        invocations: InvocationService,
        launcher: TerminalLauncher,
        *,
        executable_probe: ExecutableProbe | None = None,
        clock: Callable[[], str] | None = None,
        handoff_id_factory: Callable[[], str] | None = None,
        acquisition_token_factory: Callable[[], str] | None = None,
    ) -> None:
        if not isinstance(invocations, InvocationService):
            raise ValueError("invocations must be an InvocationService")
        self._invocations = invocations
        self._launcher = launcher
        self._probe = executable_probe or LocalExecutableProbe()
        self._clock = clock or (lambda: datetime.now(UTC).isoformat())
        self._handoff_id_factory = handoff_id_factory or (lambda: f"handoff-{uuid.uuid4()}")
        self._token_factory = acquisition_token_factory or (lambda: f"owner-{uuid.uuid4()}")
        self._lock = RLock()

    @staticmethod
    def _stored_receipt(
        invocation: InvocationReceipt,
        *,
        retry_key: str | None = None,
        expected_revision: int | None = None,
        project_cwd: Path | None = None,
        capabilities: tuple[ProviderCapabilities, ...] | None = None,
    ) -> TerminalHandoffReceipt:
        if (
            invocation.state is not InvocationState.TERMINAL_LAUNCH_ACCEPTED
            or invocation.terminal_evidence_json is None
        ):
            raise ValueError("invocation has no accepted terminal launch")
        receipt = TerminalHandoffReceipt.from_dict(
            json.loads(invocation.terminal_evidence_json)
        )
        if retry_key is not None and (
            receipt.retry_key != retry_key
            or receipt.expected_revision != expected_revision
            or receipt.project_cwd != str(project_cwd)
            or tuple((choice.provider, choice.version) for choice in receipt.command_choices)
            != tuple((item.provider, item.version) for item in capabilities or ())
        ):
            raise ValueError("terminal retry key content conflict")
        return receipt

    def _mark_uncertain_if_opening(
        self,
        invocation_id: str,
        retry_key: str,
        acquisition_token: str | None,
    ) -> None:
        current = self._invocations.get(invocation_id)
        if current.state is not InvocationState.TERMINAL_OPENING:
            return
        key = (
            retry_key
            if acquisition_token is not None
            else (
                "recover-"
                + hashlib.sha256(f"{invocation_id}:{current.revision}".encode()).hexdigest()[
                    :24
                ]
            )
        )
        self._invocations.mark_terminal_uncertain(
            invocation_id,
            expected_revision=current.revision,
            retry_key=key,
            acquisition_token=acquisition_token,
        )

    def open(
        self,
        *,
        invocation_id: str,
        expected_revision: int,
        retry_key: str,
        project_cwd: Path,
        capabilities: tuple[ProviderCapabilities, ...],
    ) -> TerminalHandoffReceipt:
        with self._lock:
            current = self._invocations.get(invocation_id)
            if current.state is InvocationState.TERMINAL_LAUNCH_ACCEPTED:
                return self._stored_receipt(
                    current,
                    retry_key=retry_key,
                    expected_revision=expected_revision,
                    project_cwd=project_cwd,
                    capabilities=capabilities,
                )
            if current.state is InvocationState.TERMINAL_OPENING:
                self._mark_uncertain_if_opening(invocation_id, retry_key, None)
                raise ValueError(
                    "prior terminal launch is uncertain; explicit reconciliation required"
                )
            if current.state is InvocationState.TERMINAL_UNCERTAIN:
                raise ValueError(
                    "terminal launch is uncertain; explicit reconciliation required"
                )
            if current.state is not InvocationState.PREPARED:
                raise ValueError("invocation is not prepared for terminal launch")
            if current.revision != expected_revision:
                raise ValueError("invocation revision conflict")

            project = _project_cwd(project_cwd)
            choices = manual_command_choices(capabilities, self._probe)
            environment = _environment(current)
            view = self._invocations.projection_view(invocation_id)
            with _open_projection(current, project) as opened_projection:
                identity, descriptor = opened_projection
                planned = {
                    "schema": "terminal-handoff-plan-v1",
                    "invocation_id": invocation_id,
                    "project_cwd": str(project),
                    "environment": dict(environment),
                    "command_choices": [choice.as_dict() for choice in choices],
                    "projection_identity": identity.as_dict(),
                }
                planned_json = _canonical(planned)
                planned_digest = hashlib.sha256(planned_json.encode()).hexdigest()
                guard = _projection_launch_guard(current, view)
                with guard:
                    reservation = self._invocations.begin_terminal_handoff(
                        invocation_id,
                        expected_revision=expected_revision,
                        retry_key=retry_key,
                        handoff_digest=planned_digest,
                        acquisition_token=_identifier(
                            self._token_factory(), "acquisition_token"
                        ),
                        evidence_json=planned_json,
                    )
                    if not reservation.acquired:
                        if (
                            reservation.receipt.state
                            is InvocationState.TERMINAL_LAUNCH_ACCEPTED
                        ):
                            return self._stored_receipt(reservation.receipt)
                        self._mark_uncertain_if_opening(invocation_id, retry_key, None)
                        raise ValueError(
                            "terminal launch is uncertain; explicit reconciliation required"
                        )
                    token = reservation.acquisition_token
                    try:
                        result = self._launcher.open_terminal(
                            cwd=project,
                            environment=dict(environment),
                        )
                        _assert_projection_path_identity(
                            Path(current.projection.path), identity
                        )
                        _assert_projection_descriptor_identity(descriptor, identity)
                        if not isinstance(result, TerminalLaunchResult) or not result.accepted:
                            raise ValueError(
                                "terminal launcher did not accept the launch request"
                            )
                        provider_executables = {choice.argv[0] for choice in choices} | {
                            Path(choice.argv[0]).name for choice in choices
                        }
                        if any(item in provider_executables for item in result.argv):
                            raise ValueError("terminal launcher argv cannot invoke a provider")
                        accepted_at = _timestamp(self._clock(), "clock result")
                        handoff = TerminalHandoffReceipt(
                            _identifier(self._handoff_id_factory(), "handoff_id"),
                            current.invocation_id,
                            retry_key,
                            expected_revision,
                            current.predecessor_invocation_id,
                            str(project),
                            environment,
                            choices,
                            identity,
                            True,
                            _text(result.launcher_reference, "launcher_reference"),
                            result.argv,
                            accepted_at,
                        )
                        evidence_json = _canonical(handoff.as_dict())
                        confirmed = self._invocations.confirm_terminal_handoff(
                            invocation_id,
                            expected_revision=reservation.receipt.revision,
                            retry_key=retry_key,
                            handoff_id=handoff.handoff_id,
                            terminal_reference=handoff.launcher_reference,
                            accepted_at=accepted_at,
                            acquisition_token=token,
                            evidence_json=evidence_json,
                            handoff_digest=hashlib.sha256(evidence_json.encode()).hexdigest(),
                        )
                    except BaseException:
                        self._mark_uncertain_if_opening(invocation_id, retry_key, token)
                        raise
                return self._stored_receipt(confirmed)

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
    "ExecutableObservation",
    "ExecutableProbe",
    "LocalExecutableProbe",
    "MacOSTerminalLauncher",
    "ProjectionFileIdentity",
    "ProviderCommandChoice",
    "RuntimeTerminalService",
    "TerminalHandoffReceipt",
    "TerminalLaunchResult",
    "TerminalLauncher",
    "manual_command_choices",
]
