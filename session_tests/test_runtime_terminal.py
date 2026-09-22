"""Terminal-first runtime handoff without automatic provider execution."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import FrozenInstanceError
from pathlib import Path

from astra_session.invocations import (
    FocusChangeRequest,
    InvocationService,
    InvocationState,
    MemoryInvocationLedger,
    OpenInvocationRequest,
    ProjectionReference,
    RuntimeStoreInvocationLedger,
)
from astra_session.projection import ProjectionBuilder
from astra_session.provider_capabilities import capabilities_for
from astra_session.runtime_contracts import (
    InvocationPrincipal,
    ProjectionRequest,
    RecordScope,
    RuntimeAddress,
)
from astra_session.runtime_registry import RuntimeRegistry
from astra_session.runtime_store import RuntimeStore
from astra_session.runtime_terminal import (
    MacOSTerminalLauncher,
    RuntimeTerminalService,
    TerminalLaunchResult,
)


class FakeTerminalLauncher:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, dict[str, str]]] = []

    def open_terminal(
        self, *, cwd: Path, environment: Mapping[str, str]
    ) -> TerminalLaunchResult:
        self.calls.append((cwd, dict(environment)))
        return TerminalLaunchResult(opened=True, terminal_reference="terminal-window-1")


class FailingTerminalLauncher:
    def __init__(self) -> None:
        self.calls = 0

    def open_terminal(
        self, *, cwd: Path, environment: Mapping[str, str]
    ) -> TerminalLaunchResult:
        self.calls += 1
        raise RuntimeError("terminal unavailable")


class RuntimeTerminalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name).resolve()
        self.address_a = RuntimeAddress("project", "replica", "runtime-a")
        self.address_b = RuntimeAddress("project", "replica", "runtime-b")
        self.ledger = MemoryInvocationLedger()
        self.invocations = InvocationService(
            self.ledger,
            clock=lambda: "2026-09-22T08:00:00+00:00",
        )
        self.launcher = FakeTerminalLauncher()
        self.terminals = RuntimeTerminalService(
            self.invocations,
            self.launcher,
            clock=lambda: "2026-09-22T08:01:00+00:00",
            handoff_id_factory=lambda: "handoff-1",
        )

    def projection(
        self,
        invocation_id: str,
        address: RuntimeAddress,
        content: bytes,
        *,
        filename: str,
        agent_id: str,
    ) -> ProjectionReference:
        path = self.project / filename
        path.write_bytes(content)
        return ProjectionReference(
            invocation_id=invocation_id,
            runtime=address,
            projection_id=f"projection-{invocation_id}",
            path=str(path),
            digest=hashlib.sha256(content).hexdigest(),
            byte_count=len(content),
            agent_id=agent_id,
            work_ref=f"work-{agent_id}",
        )

    def open_invocation(self, projection: ProjectionReference, retry_key: str) -> object:
        return self.invocations.open(
            OpenInvocationRequest(
                retry_key=retry_key,
                visible_thread_id="thread-1",
                projection=projection,
            )
        )

    def capabilities(self) -> tuple[object, ...]:
        return (
            capabilities_for("codex", "0.155.1"),
            capabilities_for("claude", "2.1.257"),
        )

    def test_opens_fresh_terminal_with_exact_astra_environment_only(self) -> None:
        projection = self.projection(
            "invocation-a1",
            self.address_a,
            b"A context\n",
            filename="projection-a1.txt",
            agent_id="agent-a",
        )
        invocation = self.open_invocation(projection, "open-a1")

        handoff = self.terminals.open(
            invocation_id="invocation-a1",
            expected_revision=invocation.revision,
            retry_key="terminal-a1",
            project_cwd=self.project,
            capabilities=self.capabilities(),
        )

        self.assertEqual(len(self.launcher.calls), 1)
        cwd, environment = self.launcher.calls[0]
        self.assertEqual(cwd, self.project)
        self.assertEqual(
            environment,
            {
                "ASTRA_PROJECT_ID": "project",
                "ASTRA_REPLICA_ID": "replica",
                "ASTRA_RUNTIME_ID": "runtime-a",
                "ASTRA_INVOCATION_ID": "invocation-a1",
                "ASTRA_PROJECTION_PATH": str(self.project / "projection-a1.txt"),
                "ASTRA_PROJECTION_DIGEST": hashlib.sha256(b"A context\n").hexdigest(),
            },
        )
        self.assertEqual(
            [choice.argv for choice in handoff.command_choices],
            [("codex",), ("claude",)],
        )
        self.assertEqual(handoff.environment, tuple(environment.items()))
        self.assertTrue(handoff.terminal_opened)
        self.assertIsNone(handoff.provider)
        self.assertIsNone(handoff.provider_version)
        self.assertIsNone(handoff.provider_session_id)
        self.assertFalse(handoff.provider_events_observed)
        self.assertFalse(handoff.projection_read_observed)
        self.assertFalse(handoff.model_compliance_observed)
        self.assertEqual(
            self.invocations.get("invocation-a1").state,
            InvocationState.TERMINAL_OPENED,
        )
        with self.assertRaises(FrozenInstanceError):
            handoff.terminal_opened = False  # type: ignore[misc]

    def test_replay_does_not_open_a_second_terminal(self) -> None:
        projection = self.projection(
            "invocation-a1",
            self.address_a,
            b"A context\n",
            filename="projection-a1.txt",
            agent_id="agent-a",
        )
        invocation = self.open_invocation(projection, "open-a1")
        arguments = {
            "invocation_id": "invocation-a1",
            "expected_revision": invocation.revision,
            "retry_key": "terminal-a1",
            "project_cwd": self.project,
            "capabilities": self.capabilities(),
        }

        first = self.terminals.open(**arguments)
        replay = self.terminals.open(**arguments)

        self.assertEqual(first, replay)
        self.assertEqual(len(self.launcher.calls), 1)

    def test_failed_terminal_effect_becomes_uncertain_and_is_not_retried(self) -> None:
        projection = self.projection(
            "invocation-a1",
            self.address_a,
            b"A context\n",
            filename="projection-a1.txt",
            agent_id="agent-a",
        )
        invocation = self.open_invocation(projection, "open-a1")
        launcher = FailingTerminalLauncher()
        terminals = RuntimeTerminalService(
            self.invocations,
            launcher,
            clock=lambda: "2026-09-22T08:01:00+00:00",
            handoff_id_factory=lambda: "handoff-failed",
        )

        with self.assertRaisesRegex(RuntimeError, "terminal unavailable"):
            terminals.open(
                invocation_id="invocation-a1",
                expected_revision=invocation.revision,
                retry_key="terminal-a1",
                project_cwd=self.project,
                capabilities=self.capabilities(),
            )
        self.assertEqual(
            self.invocations.get("invocation-a1").state,
            InvocationState.TERMINAL_UNCERTAIN,
        )
        with self.assertRaisesRegex(ValueError, "uncertain"):
            terminals.open(
                invocation_id="invocation-a1",
                expected_revision=invocation.revision,
                retry_key="terminal-a1",
                project_cwd=self.project,
                capabilities=self.capabilities(),
            )
        self.assertEqual(launcher.calls, 1)

    def test_refuses_digest_mismatch_and_unsupported_provider_before_launch(self) -> None:
        projection = self.projection(
            "invocation-a1",
            self.address_a,
            b"A context\n",
            filename="projection-a1.txt",
            agent_id="agent-a",
        )
        invocation = self.open_invocation(projection, "open-a1")
        Path(projection.path).write_bytes(b"B context\n")

        with self.assertRaisesRegex(ValueError, "digest"):
            self.terminals.open(
                invocation_id="invocation-a1",
                expected_revision=invocation.revision,
                retry_key="terminal-a1",
                project_cwd=self.project,
                capabilities=self.capabilities(),
            )
        self.assertEqual(self.launcher.calls, [])

        Path(projection.path).write_bytes(b"A context\n")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            self.terminals.open(
                invocation_id="invocation-a1",
                expected_revision=invocation.revision,
                retry_key="terminal-gemini",
                project_cwd=self.project,
                capabilities=(capabilities_for("gemini", "uninstalled"),),
            )
        self.assertEqual(self.launcher.calls, [])

    def test_focus_change_opens_fresh_terminal_without_private_projection_content(self) -> None:
        sentinel = b"A_PRIVATE_SENTINEL_deadbeef"
        projection_a = self.projection(
            "invocation-a1",
            self.address_a,
            sentinel,
            filename="private-a.txt",
            agent_id="agent-a",
        )
        first = self.open_invocation(projection_a, "open-a1")
        self.terminals.open(
            invocation_id=first.invocation_id,
            expected_revision=first.revision,
            retry_key="terminal-a1",
            project_cwd=self.project,
            capabilities=self.capabilities(),
        )
        active_a = self.invocations.get(first.invocation_id)
        projection_b = self.projection(
            "invocation-b1",
            self.address_b,
            b"B context only\n",
            filename="projection-b1.txt",
            agent_id="agent-b",
        )

        handoff_b = self.terminals.change_focus(
            FocusChangeRequest(
                retry_key="focus-b1",
                current_invocation_id=active_a.invocation_id,
                expected_revision=active_a.revision,
                reason="operator-focus-change",
                projection=projection_b,
            ),
            terminal_retry_key="terminal-b1",
            project_cwd=self.project,
            capabilities=self.capabilities(),
        )

        self.assertEqual(len(self.launcher.calls), 2)
        _cwd_b, environment_b = self.launcher.calls[1]
        self.assertEqual(environment_b["ASTRA_RUNTIME_ID"], "runtime-b")
        self.assertEqual(
            environment_b["ASTRA_PROJECTION_PATH"], str(self.project / "projection-b1.txt")
        )
        controlled_b = repr((environment_b, handoff_b.as_dict()))
        self.assertNotIn(sentinel.decode(), controlled_b)
        self.assertNotIn("private-a.txt", controlled_b)
        self.assertEqual(
            self.invocations.get("invocation-a1").state,
            InvocationState.CHECKPOINTED,
        )
        self.assertEqual(handoff_b.predecessor_invocation_id, "invocation-a1")


class MacOSTerminalLauncherTests(unittest.TestCase):
    def test_open_uses_literal_argv_and_never_runs_a_provider_command(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary, "project with spaces;$()")
            project.mkdir()
            project = project.resolve()
            calls: list[tuple[list[str], dict[str, object]]] = []

            def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
                calls.append((argv, kwargs))
                return subprocess.CompletedProcess(argv, 0, b"", b"")

            launcher = MacOSTerminalLauncher(runner=runner)
            environment = {
                "ASTRA_PROJECT_ID": "project",
                "ASTRA_REPLICA_ID": "replica",
                "ASTRA_RUNTIME_ID": "runtime-a",
                "ASTRA_INVOCATION_ID": "invocation-a1",
                "ASTRA_PROJECTION_PATH": str(project / "projection with spaces;$().txt"),
                "ASTRA_PROJECTION_DIGEST": "a" * 64,
            }

            result = launcher.open_terminal(cwd=project, environment=environment)

        self.assertTrue(result.opened)
        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]
        self.assertEqual(argv[:5], ["/usr/bin/open", "-n", "-a", "Terminal", "--env"])
        self.assertIn(f"ASTRA_PROJECTION_PATH={environment['ASTRA_PROJECTION_PATH']}", argv)
        self.assertEqual(argv[-1], str(project))
        self.assertFalse(kwargs["shell"])
        self.assertIsNone(kwargs["env"])
        self.assertNotIn("codex", argv)
        self.assertNotIn("claude", argv)


class RuntimeProjectionAuthorityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = RuntimeStore(self.root / "runtime-v2.db", "project", "replica")
        self.store.initialize_empty_for_migration()
        self.project = RuntimeAddress("project", "replica", "runtime:replica")
        self.address = RuntimeAddress("project", "replica", "runtime-a")
        with self.store.transaction(write=True) as database:
            database.executemany(
                "INSERT INTO runtime_entities VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        self.project.runtime_id,
                        "project",
                        "project",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-22T00:00:00+00:00",
                    ),
                    (
                        self.address.runtime_id,
                        "entity-a",
                        "entity",
                        json.dumps({"owner_ref": "owner:one"}),
                        "active",
                        "2026-09-22T00:00:00+00:00",
                    ),
                ),
            )
            database.execute(
                "INSERT INTO runtime_structure VALUES (?, ?, ?, 0)",
                (self.address.runtime_id, self.project.runtime_id, 1),
            )
        RuntimeRegistry(self.store)
        principal = InvocationPrincipal(
            agent_id="agent-a",
            invocation_id="invocation-a1",
            permitted_scopes=frozenset(RecordScope),
            owner_refs=("owner:one",),
        )
        with self.store.transaction(write=True) as database:
            self.store.save_invocation_in_transaction(database, self.address, principal)
        self.view = self.store.for_invocation(self.address, principal)
        built = ProjectionBuilder().build(
            self.view,
            ProjectionRequest(
                runtime=self.address,
                agent_id="agent-a",
                work_ref="work-a",
                purpose="continue work",
                input_byte_budget=10_000,
            ),
        )
        projection = ProjectionReference.materialize(
            built, self.root / ".astra" / "projections" / "invocation-a1.txt"
        )
        self.invocations = InvocationService(
            RuntimeStoreInvocationLedger(self.store),
            clock=lambda: "2026-09-22T08:00:00+00:00",
        )
        self.invocation = self.invocations.open(
            OpenInvocationRequest("open-a1", "thread-1", projection)
        )
        self.launcher = FakeTerminalLauncher()
        self.terminals = RuntimeTerminalService(
            self.invocations,
            self.launcher,
            clock=lambda: "2026-09-22T08:01:00+00:00",
            handoff_id_factory=lambda: "handoff-1",
        )

    def test_stale_task7_projection_refuses_before_terminal_open(self) -> None:
        with self.store.transaction(write=True) as database:
            database.execute(
                "UPDATE runtime_structure SET revision=revision+1 WHERE child_runtime_id=?",
                (self.address.runtime_id,),
            )

        with self.assertRaisesRegex(ValueError, "stale"):
            self.terminals.open(
                invocation_id=self.invocation.invocation_id,
                expected_revision=self.invocation.revision,
                retry_key="terminal-a1",
                project_cwd=self.root,
                capabilities=(capabilities_for("codex", "0.155.1"),),
                projection_view=self.view,
            )

        self.assertEqual(self.launcher.calls, [])
        self.assertEqual(
            self.invocations.get(self.invocation.invocation_id).state,
            InvocationState.PREPARED,
        )


if __name__ == "__main__":
    unittest.main()
