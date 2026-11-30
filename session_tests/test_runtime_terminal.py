"""Security and truthfulness checks for terminal-first runtime handoff."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import unittest
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.invocations import (
    FocusChangeRequest,
    InvocationService,
    InvocationState,
    OpenInvocationRequest,
    ProjectionReference,
    RuntimeStoreInvocationLedger,
)
from counterfoil_session.projection import ProjectionBuilder
from counterfoil_session.provider_capabilities import ProviderCapabilities, capabilities_for
from counterfoil_session.runtime_contracts import (
    InvocationPrincipal,
    ProjectionRequest,
    RecordScope,
    RuntimeAddress,
)
from counterfoil_session.runtime_registry import RuntimeRegistry
from counterfoil_session.runtime_store import RuntimeStore
from counterfoil_session.runtime_terminal import (
    ExecutableObservation,
    LocalExecutableProbe,
    MacOSTerminalLauncher,
    RuntimeTerminalService,
    TerminalLaunchResult,
)


class FakeExecutableProbe:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def probe(self, executable: str, expected_version: str) -> ExecutableObservation:
        self.calls.append((executable, expected_version))
        return ExecutableObservation(
            f"/opt/counterfoil-test/bin/{executable}",
            expected_version,
            "2026-09-22T08:00:30+00:00",
        )


class FakeTerminalLauncher:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, dict[str, str]]] = []

    def open_terminal(
        self, *, cwd: Path, environment: Mapping[str, str]
    ) -> TerminalLaunchResult:
        self.calls.append((cwd, dict(environment)))
        return TerminalLaunchResult(
            True,
            "test-launcher:accepted",
            ("/test/open-terminal", "--cwd", str(cwd)),
        )


class RuntimeTerminalTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = RuntimeStore(self.root / "runtime-v2.db", "project", "replica")
        self.store.initialize_empty_for_migration()
        self.project_runtime = RuntimeAddress("project", "replica", "runtime:replica")
        self.address_a = RuntimeAddress("project", "replica", "runtime-a")
        self.address_b = RuntimeAddress("project", "replica", "runtime-b")
        with self.store.transaction(write=True) as database:
            database.executemany(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                tuple(
                    (
                        address.runtime_id,
                        entity_id,
                        kind,
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-22T00:00:00+00:00",
                    )
                    for address, entity_id, kind in (
                        (self.project_runtime, "project", "project"),
                        (self.address_a, "entity-a", "entity"),
                        (self.address_b, "entity-b", "entity"),
                    )
                ),
            )
            database.executemany(
                "INSERT INTO runtime_structure VALUES (?, ?, ?, 0)",
                (
                    (self.address_a.runtime_id, self.project_runtime.runtime_id, 1),
                    (self.address_b.runtime_id, self.project_runtime.runtime_id, 2),
                ),
            )
        RuntimeRegistry(self.store)
        self.invocations = self.service()
        self.launcher = FakeTerminalLauncher()
        self.probe = FakeExecutableProbe()
        self.terminals = self.terminal_service(self.invocations, self.launcher, self.probe)

    def service(self) -> InvocationService:
        return InvocationService(
            RuntimeStoreInvocationLedger(self.store),
            clock=lambda: "2026-09-22T08:00:00+00:00",
        )

    def terminal_service(
        self, invocations: InvocationService, launcher: object, probe: object
    ) -> RuntimeTerminalService:
        return RuntimeTerminalService(
            invocations,
            launcher,  # type: ignore[arg-type]
            executable_probe=probe,  # type: ignore[arg-type]
            clock=lambda: "2026-09-22T08:01:00+00:00",
            handoff_id_factory=lambda: "handoff-1",
            acquisition_token_factory=lambda: f"owner-{id(launcher)}",
        )

    @staticmethod
    def capabilities() -> tuple[ProviderCapabilities, ...]:
        return (
            capabilities_for("codex", "0.155.1"),
            capabilities_for("claude", "2.1.257"),
        )

    def projection(
        self, invocation_id: str, address: RuntimeAddress, agent_id: str
    ) -> ProjectionReference:
        principal = InvocationPrincipal(
            agent_id,
            invocation_id,
            frozenset(RecordScope),
            ("owner:one",),
        )
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(database, address, principal)
        view = self.store.for_invocation(address, principal)
        built = ProjectionBuilder().build(
            view,
            ProjectionRequest(
                address,
                agent_id,
                f"work-{agent_id}",
                "continue work",
                10_000,
            ),
        )
        return ProjectionReference.materialize(
            built,
            self.root / ".counterfoil" / "projections" / f"{invocation_id}.txt",
        )

    def opened_invocation(self) -> object:
        projection = self.projection("invocation-a1", self.address_a, "agent-a")
        return self.invocations.open(OpenInvocationRequest("open-a1", "thread-1", projection))

    def open_arguments(self, revision: int) -> dict[str, object]:
        return {
            "invocation_id": "invocation-a1",
            "expected_revision": revision,
            "retry_key": "terminal-a1",
            "project_cwd": self.root,
            "capabilities": self.capabilities(),
        }

    def test_acceptance_receipt_contains_exact_safe_durable_evidence(self) -> None:
        invocation = self.opened_invocation()
        handoff = self.terminals.open(**self.open_arguments(invocation.revision))

        self.assertTrue(handoff.launcher_accepted)
        self.assertFalse(handoff.terminal_visible_observed)
        self.assertEqual(handoff.launcher_argv[0], "/test/open-terminal")
        self.assertEqual(handoff.projection_identity.mode, 0o600)
        self.assertEqual(
            [choice.argv for choice in handoff.command_choices],
            [("/opt/counterfoil-test/bin/codex",), ("/opt/counterfoil-test/bin/claude",)],
        )
        persisted = self.invocations.get("invocation-a1")
        self.assertEqual(persisted.state, InvocationState.TERMINAL_LAUNCH_ACCEPTED)
        self.assertIn('"launcher_argv"', persisted.terminal_evidence_json or "")
        replay = self.terminals.open(**self.open_arguments(invocation.revision))
        self.assertEqual(replay, handoff)
        self.assertEqual(len(self.launcher.calls), 1)
        self.assertEqual(len(self.probe.calls), 2)

    def test_stale_projection_is_always_refused_without_caller_supplied_view(self) -> None:
        invocation = self.opened_invocation()
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_structure SET revision=revision+1 WHERE child_runtime_id=?",
                (self.address_a.runtime_id,),
            )
        with self.assertRaisesRegex(ValueError, "stale"):
            self.terminals.open(**self.open_arguments(invocation.revision))
        self.assertEqual(self.launcher.calls, [])

    def test_recover_opening_before_file_or_executable_preflight(self) -> None:
        invocation = self.opened_invocation()
        self.invocations.begin_terminal_handoff(
            invocation.invocation_id,
            expected_revision=invocation.revision,
            retry_key="terminal-a1",
            handoff_digest="a" * 64,
            acquisition_token="crashed-owner",
            evidence_json='{"schema":"terminal-handoff-evidence-v1"}',
        )
        Path(invocation.projection.path).chmod(0o644)
        with self.assertRaisesRegex(ValueError, "uncertain"):
            self.terminals.open(**self.open_arguments(invocation.revision))
        self.assertEqual(self.probe.calls, [])
        self.assertEqual(
            self.invocations.get(invocation.invocation_id).state,
            InvocationState.TERMINAL_UNCERTAIN,
        )

    def test_projection_requires_0600_regular_non_symlink_file(self) -> None:
        invocation = self.opened_invocation()
        path = Path(invocation.projection.path)
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "0600"):
            self.terminals.open(**self.open_arguments(invocation.revision))
        path.chmod(0o600)
        real = path.with_suffix(".real")
        path.rename(real)
        path.symlink_to(real)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.terminals.open(**self.open_arguments(invocation.revision))
        self.assertEqual(self.launcher.calls, [])

    def test_path_swap_during_launch_becomes_uncertain(self) -> None:
        invocation = self.opened_invocation()
        path = Path(invocation.projection.path)

        class SwappingLauncher(FakeTerminalLauncher):
            def open_terminal(
                inner, *, cwd: Path, environment: Mapping[str, str]
            ) -> TerminalLaunchResult:
                result = super().open_terminal(cwd=cwd, environment=environment)
                replacement = path.with_suffix(".replacement")
                replacement.write_bytes(path.read_bytes())
                replacement.chmod(0o600)
                os.replace(replacement, path)
                return result

        terminals = self.terminal_service(self.invocations, SwappingLauncher(), self.probe)
        with self.assertRaisesRegex(ValueError, "identity changed"):
            terminals.open(**self.open_arguments(invocation.revision))
        self.assertEqual(
            self.invocations.get(invocation.invocation_id).state,
            InvocationState.TERMINAL_UNCERTAIN,
        )

    def test_two_services_share_one_atomic_launch_owner(self) -> None:
        invocation = self.opened_invocation()
        entered = threading.Event()
        release = threading.Event()

        class BlockingLauncher(FakeTerminalLauncher):
            def open_terminal(
                inner, *, cwd: Path, environment: Mapping[str, str]
            ) -> TerminalLaunchResult:
                inner.calls.append((cwd, dict(environment)))
                entered.set()
                release.wait(timeout=5)
                return TerminalLaunchResult(True, "test:accepted", ("/test/open",))

        launcher = BlockingLauncher()
        first = self.terminal_service(self.service(), launcher, FakeExecutableProbe())
        second = self.terminal_service(self.service(), launcher, FakeExecutableProbe())
        arguments = self.open_arguments(invocation.revision)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(first.open, **arguments)
            self.assertTrue(entered.wait(timeout=5))
            second_future = executor.submit(second.open, **arguments)
            release.set()
            first_receipt = first_future.result(timeout=5)
            second_receipt = second_future.result(timeout=5)
        self.assertEqual(len(launcher.calls), 1)
        self.assertEqual(first_receipt, second_receipt)

    def test_focus_handoff_contains_only_new_runtime_attribution(self) -> None:
        first = self.opened_invocation()
        self.terminals.open(**self.open_arguments(first.revision))
        active = self.invocations.get(first.invocation_id)
        projection_b = self.projection("invocation-b1", self.address_b, "agent-b")
        handoff = self.terminals.change_focus(
            FocusChangeRequest(
                "focus-b1",
                first.invocation_id,
                active.revision,
                "operator-focus-change",
                projection_b,
            ),
            terminal_retry_key="terminal-b1",
            project_cwd=self.root,
            capabilities=self.capabilities(),
        )
        self.assertEqual(dict(handoff.environment)["COUNTERFOIL_RUNTIME_ID"], "runtime-b")
        self.assertNotIn("invocation-a1.txt", repr(handoff.as_dict()))

    def test_focus_handoff_always_uses_new_invocations_scoped_freshness_guard(self) -> None:
        first = self.opened_invocation()
        active = self.invocations.get(first.invocation_id)
        projection_b = self.projection("invocation-b1", self.address_b, "agent-b")
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_structure SET revision=revision+1 WHERE child_runtime_id=?",
                (self.address_b.runtime_id,),
            )

        with self.assertRaisesRegex(ValueError, "stale"):
            self.terminals.change_focus(
                FocusChangeRequest(
                    "focus-b1",
                    first.invocation_id,
                    active.revision,
                    "operator-focus-change",
                    projection_b,
                ),
                terminal_retry_key="terminal-b1",
                project_cwd=self.root,
                capabilities=self.capabilities(),
            )

        self.assertEqual(self.launcher.calls, [])


class LocalExecutableProbeTests(unittest.TestCase):
    def test_probe_only_runs_bounded_version_command(self) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []

        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b"codex-cli 0.155.1\n", b"")

        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary, "codex")
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)
            resolved_executable = executable.resolve()
            probe = LocalExecutableProbe(
                resolver=lambda name: str(executable) if name == "codex" else None,
                runner=runner,
                clock=lambda: "2026-09-22T08:00:30+00:00",
            )
            observed = probe.probe("codex", "0.155.1")
        self.assertEqual(observed.executable_path, str(resolved_executable))
        self.assertEqual(calls[0][0], [str(resolved_executable), "--version"])
        self.assertEqual(calls[0][1]["timeout"], 5)
        self.assertFalse(calls[0][1]["shell"])

    def test_probe_refuses_missing_or_mismatched_version(self) -> None:
        with self.assertRaisesRegex(ValueError, "not installed"):
            LocalExecutableProbe(resolver=lambda _name: None).probe("codex", "0.155.1")
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary, "codex")
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)
            mismatch = LocalExecutableProbe(
                resolver=lambda _name: str(executable),
                runner=lambda argv, **kwargs: subprocess.CompletedProcess(
                    argv, 0, b"codex-cli 9.9.9\n", b""
                ),
            )
            with self.assertRaisesRegex(ValueError, "version mismatch"):
                mismatch.probe("codex", "0.155.1")


class MacOSTerminalLauncherTests(unittest.TestCase):
    def test_acceptance_uses_literal_argv_and_no_provider_command(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary, "project with spaces;$()")
            project.mkdir()
            project = project.resolve()
            calls: list[tuple[list[str], dict[str, object]]] = []

            def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
                calls.append((argv, kwargs))
                return subprocess.CompletedProcess(argv, 0, b"", b"")

            environment = {
                "COUNTERFOIL_PROJECT_ID": "project",
                "COUNTERFOIL_REPLICA_ID": "replica",
                "COUNTERFOIL_RUNTIME_ID": "runtime-a",
                "COUNTERFOIL_INVOCATION_ID": "invocation-a1",
                "COUNTERFOIL_PROJECTION_PATH": str(project / "projection with spaces;$().txt"),
                "COUNTERFOIL_PROJECTION_DIGEST": hashlib.sha256(b"context").hexdigest(),
            }
            inherited = {
                "COUNTERFOIL_SESSION_ID": "parent-session",
                "COUNTERFOIL_LAUNCH_ID": "parent-launch",
                "COUNTERFOIL_PROJECT_ID": "parent-project",
                "COUNTERFOIL_WORK_REF": "file:parent-work",
                "COUNTERFOIL_METHOD_REVISION": "9",
                "COUNTERFOIL_INVOCATION_ID": "parent-invocation",
                "CLAUDE_CODE_SESSION_ID": "provider-owned",
            }
            with patch.dict(os.environ, inherited):
                result = MacOSTerminalLauncher(runner=runner).open_terminal(
                    cwd=project, environment=environment
                )
        self.assertTrue(result.accepted)
        self.assertEqual(result.launcher_reference, "macos-launch-services:accepted")
        self.assertEqual(tuple(calls[0][0]), result.argv)
        self.assertNotIn("codex", result.argv)
        self.assertNotIn("claude", result.argv)
        self.assertFalse(
            any(
                key.startswith("COUNTERFOIL_") and key in inherited
                for key in calls[0][1]["env"]
            )
        )
        self.assertEqual(calls[0][1]["env"]["CLAUDE_CODE_SESSION_ID"], "provider-owned")
        for key, value in environment.items():
            self.assertIn(f"{key}={value}", result.argv)


if __name__ == "__main__":
    unittest.main()
