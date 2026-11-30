"""Real public entry composition with synthetic projects and native effect mocks."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from counterfoil_session.runtime_facade import (
    FacadeError,
    InvocationPrepareRequest,
    TerminalOpenRequest,
)
from counterfoil_session.runtime_terminal import ExecutableObservation, TerminalLaunchResult
from counterfoil_session.runtime_tui_adapter import FacadeRuntimeTuiPort, runtime_tui_entry
from counterfoil_session.store import Store
from counterfoil_session.tui import run_tui
from session_tests.test_runtime_audit_repairs import ProductionFixture


class RuntimeEntryTests(ProductionFixture):
    def prepare(self) -> dict[str, object]:
        built = self.build()
        return self.facade.invocation_prepare(
            InvocationPrepareRequest.from_dict(
                self.auth,
                {
                    "schema": "counterfoil-invocation-prepare-request-v1",
                    "project_id": self.auth.project_id,
                    "replica_id": self.auth.replica_id,
                    "target_runtime_id": self.runtime.runtime_id,
                    "target_entity_id": self.auth.project_id,
                    "invocation_id": "operator-1",
                    "projection_id": built["projection_id"],
                    "expected_digest": built["digest"],
                    "visible_thread_id": "thread-1",
                    "retry_key": "prepare-1",
                },
            )
        ).as_dict()

    def open_data(self, **changes: object) -> dict[str, object]:
        return {
            "schema": "counterfoil-terminal-open-request-v1",
            "project_id": self.auth.project_id,
            "replica_id": self.auth.replica_id,
            "invocation_id": "operator-1",
            "expected_revision": 0,
            "retry_key": "open-1",
            "provider": "codex",
            "provider_version": "0.155.1",
            **changes,
        }

    def open_request(self, **changes: object) -> TerminalOpenRequest:
        return TerminalOpenRequest.from_dict(self.auth, self.open_data(**changes))

    def test_actual_cli_open_accepted_exact_retry_and_no_provider_start(self) -> None:
        from counterfoil_session.cli import parser
        from counterfoil_session.project_cli import dispatch

        self.prepare()
        request_file = self.root / "open.json"
        request_file.write_text(json.dumps(self.open_data()))
        args = parser().parse_args(
            [
                "terminal",
                "open",
                "--file",
                str(request_file),
                "--project",
                str(self.root),
                "--json",
            ]
        )
        output = io.StringIO()
        with (
            patch(
                "counterfoil_session.runtime_terminal.LocalExecutableProbe.probe",
                return_value=ExecutableObservation(
                    "/fixture/codex", "0.155.1", "2026-10-07T12:00:00+00:00"
                ),
            ) as probe,
            patch(
                "counterfoil_session.runtime_terminal.MacOSTerminalLauncher.open_terminal",
                return_value=TerminalLaunchResult(True, "fixture-accepted", ("/usr/bin/open",)),
            ) as launcher,
            patch("subprocess.Popen") as provider,
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(
                dispatch(
                    args, Store(self.root / "sessions"), project=self.root, environment={}
                ),
                0,
            )
            first = json.loads(output.getvalue())
            output.seek(0)
            output.truncate()
            self.assertEqual(
                dispatch(
                    args, Store(self.root / "sessions"), project=self.root, environment={}
                ),
                0,
            )
            retry = json.loads(output.getvalue())
        self.assertEqual(first, retry)
        self.assertEqual(first["delivery"], "launcher-accepted")
        self.assertEqual(first["terminal_opened"], "unobserved")
        self.assertFalse(first["provider_started"])
        self.assertEqual(launcher.call_count, 1)
        self.assertEqual(probe.call_count, 1)
        provider.assert_not_called()
        self.assertEqual(
            launcher.call_args.kwargs["environment"]["COUNTERFOIL_INVOCATION_ID"], "operator-1"
        )

    def test_uncertain_launch_never_reopens_automatically(self) -> None:
        self.prepare()
        with (
            patch(
                "counterfoil_session.runtime_terminal.LocalExecutableProbe.probe",
                return_value=ExecutableObservation(
                    "/fixture/codex", "0.155.1", "2026-10-07T12:00:00+00:00"
                ),
            ),
            patch(
                "counterfoil_session.runtime_terminal.MacOSTerminalLauncher.open_terminal",
                side_effect=OSError("fixture uncertain response"),
            ) as launcher,
        ):
            with self.assertRaises(OSError):
                self.facade.terminal_open(self.open_request())
            with self.assertRaisesRegex(ValueError, "uncertain"):
                self.facade.terminal_open(self.open_request())
        self.assertEqual(launcher.call_count, 1)
        self.assertEqual(
            self.facade.invocation_status("operator-1").as_dict()["state"], "terminal-uncertain"
        )

    def test_unsupported_or_mismatched_version_refuses_before_terminal_reservation(
        self,
    ) -> None:
        self.prepare()
        with (
            patch(
                "counterfoil_session.runtime_terminal.MacOSTerminalLauncher.open_terminal"
            ) as launcher,
            patch(
                "counterfoil_session.runtime_terminal.LocalExecutableProbe.probe",
                return_value=ExecutableObservation(
                    "/fixture/codex", "different", "2026-10-07T12:00:00+00:00"
                ),
            ) as probe,
        ):
            with self.assertRaisesRegex(ValueError, "unsupported"):
                self.facade.terminal_open(self.open_request(provider_version="unrecognized"))
            probe.assert_not_called()
            with self.assertRaisesRegex(ValueError, "version mismatch"):
                self.facade.terminal_open(self.open_request())
            launcher.assert_not_called()
        self.assertEqual(self.facade.invocation_status("operator-1").as_dict()["revision"], 0)
        self.assertEqual(
            self.facade.invocation_status("operator-1").as_dict()["state"], "prepared"
        )

    def test_open_requires_strict_explicit_capability_and_project_replica(self) -> None:
        for changes in ({"project_id": "foreign"}, {"replica_id": "foreign"}, {"scopes": []}):
            with self.subTest(changes=changes), self.assertRaises(FacadeError):
                self.open_request(**changes)
        data = self.open_data()
        data.pop("provider_version")
        with self.assertRaises(FacadeError):
            TerminalOpenRequest.from_dict(self.auth, data)

    def test_run_tui_composes_exact_saved_non_git_runtime_without_writes(self) -> None:
        self.prepare()
        database = self.facade.reads.store.path
        before = database.read_bytes()
        captured = []
        with patch(
            "counterfoil_session.tui.CounterfoilTui.run", lambda app: captured.append(app)
        ):
            self.assertEqual(
                run_tui(Store(self.root / "sessions"), self.root, invocation_id="operator-1"), 0
            )
        app = captured[0]
        self.assertIsInstance(app.runtime_services, FacadeRuntimeTuiPort)
        self.assertEqual(app.runtime_state.active_invocation_id, "operator-1")
        self.assertEqual(app.runtime_state.visible_thread_id, "thread-1")
        self.assertEqual(app.runtime_state.active_runtime.address, self.runtime)
        self.assertEqual(
            app.runtime_services.project_ref.private_state_root,
            self.root / ".counterfoil/state",
        )
        self.assertEqual(database.read_bytes(), before)
        self.assertFalse((self.root / ".git").exists())

    def test_default_workspace_and_bad_runtime_identity_do_not_bootstrap(self) -> None:
        before = self.facade.reads.store.path.read_bytes()
        captured = []
        with patch(
            "counterfoil_session.tui.CounterfoilTui.run", lambda app: captured.append(app)
        ):
            run_tui(Store(self.root / "sessions"), self.root)
            self.assertIsNone(captured[0].runtime_services)
            self.assertIsNone(captured[0].runtime_state)
            with self.assertRaises(ValueError):
                run_tui(Store(self.root / "sessions"), self.root, invocation_id="unsaved")
        self.assertEqual(len(captured), 1)
        self.assertEqual(self.facade.reads.store.path.read_bytes(), before)

    def test_tui_parser_supplies_explicit_identity_to_actual_entry(self) -> None:
        from counterfoil_session.cli import main

        self.prepare()
        captured = []
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("sys.stdout.isatty", return_value=True),
            patch(
                "counterfoil_session.tui.CounterfoilTui.run", lambda app: captured.append(app)
            ),
        ):
            self.assertEqual(
                main(
                    [
                        "--state-dir",
                        str(self.root / "sessions"),
                        "tui",
                        "--project",
                        str(self.root),
                        "--invocation",
                        "operator-1",
                    ]
                ),
                0,
            )
        self.assertEqual(captured[0].runtime_state.active_invocation_id, "operator-1")

    def test_runtime_reference_conflict_and_changed_replica_refuse(self) -> None:
        self.prepare()
        _, port = runtime_tui_entry(self.root, "operator-1")
        with self.assertRaises(ValueError):
            FacadeRuntimeTuiPort(replace(port.project_ref, replica_id="foreign"), "operator-1")
        with self.assertRaises(ValueError):
            FacadeRuntimeTuiPort(
                replace(port.project_ref, private_state_root=self.root / "foreign"),
                "operator-1",
            )
        with patch(
            "counterfoil_session.runtime_tui_adapter.load_replica",
            return_value=Mock(replica_id="foreign"),
        ):
            with self.assertRaises(ValueError):
                port.runtime_status(self.runtime)

    def test_saved_receipt_does_not_override_principal_attribution(self) -> None:
        self.prepare()
        store = self.facade.reads.store
        with store.transaction(write=True) as database:
            row = database.execute(
                "SELECT receipt_json FROM runtime_invocation_receipts WHERE invocation_id=?",
                ("operator-1",),
            ).fetchone()
            receipt = json.loads(row["receipt_json"])
            receipt["agent_id"] = "different-agent"
            database.execute(
                "UPDATE runtime_invocation_receipts SET receipt_json=? WHERE invocation_id=?",
                (json.dumps(receipt), "operator-1"),
            )
        before = store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "identity differs"):
            runtime_tui_entry(self.root, "operator-1")
        self.assertEqual(store.path.read_bytes(), before)


class RuntimeRenderedEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_focus_after_accepted_terminal_uses_new_revision_and_preserves_thread(
        self,
    ) -> None:
        from counterfoil_session.tui_runtime import DisplayRow

        fixture = RuntimeEntryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.prepare()
        with (
            patch(
                "counterfoil_session.runtime_terminal.LocalExecutableProbe.probe",
                return_value=ExecutableObservation(
                    "/fixture/codex", "0.155.1", "2026-10-07T12:00:00+00:00"
                ),
            ),
            patch(
                "counterfoil_session.runtime_terminal.MacOSTerminalLauncher.open_terminal",
                return_value=TerminalLaunchResult(True, "fixture-accepted", ("/usr/bin/open",)),
            ),
        ):
            fixture.facade.terminal_open(fixture.open_request())
        captured = []
        with patch(
            "counterfoil_session.tui.CounterfoilTui.run", lambda app: captured.append(app)
        ):
            run_tui(Store(fixture.root / "sessions"), fixture.root, invocation_id="operator-1")
        app = captured[0]
        self.assertGreater(app.runtime_state.active_invocation_revision, 0)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            for _ in range(2):
                app.runtime_rows = (
                    DisplayRow(
                        "root",
                        "root",
                        target_runtime=fixture.runtime,
                        target_entity_id=fixture.auth.project_id,
                    ),
                )
                prior = app.runtime_state.active_invocation_id
                app._focus_runtime_entity("root")
                self.assertNotEqual(app.runtime_state.active_invocation_id, prior)
                self.assertEqual(app.runtime_state.active_invocation_revision, 0)
                self.assertEqual(app.runtime_state.visible_thread_id, "thread-1")
            self.assertEqual([item.sequence for item in app.runtime_state.conversation], [1, 2])
            self.assertEqual(
                app.runtime_services.invocation_id, app.runtime_state.active_invocation_id
            )

    async def test_actual_composed_entry_renders_runtime_and_bounded_panels(self) -> None:
        fixture = RuntimeEntryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.prepare()
        captured = []
        with patch(
            "counterfoil_session.tui.CounterfoilTui.run", lambda app: captured.append(app)
        ):
            run_tui(Store(fixture.root / "sessions"), fixture.root, invocation_id="operator-1")
        app = captured[0]
        with (
            patch.dict("os.environ", {"COUNTERFOIL_TUI_GUIDE": "off"}),
            patch("counterfoil_session.tui.workspace_status") as workspace_read,
        ):
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                self.assertEqual(app.view, "runtime")
                app._open_runtime_panel("runtime")
                self.assertEqual(app.runtime_state.active_runtime.address, fixture.runtime)
                app._open_runtime_panel("entity")
                self.assertTrue(app.runtime_state.page.complete)
                app._open_runtime_panel("messages")
                self.assertTrue(app.runtime_state.page.complete)
                app._open_runtime_panel("why")
                self.assertEqual(app.runtime_state.projection.invocation_id, "operator-1")
            workspace_read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
