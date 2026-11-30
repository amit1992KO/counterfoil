"""Session-addressed commands bind through the Session binding, not a local helper.

resume, attach, status, inspect, serve, stop-inspector, observe and worker name a Saved
session and no Project: an attached shell, then the explicit ID, then
COUNTERFOIL_SESSION_ID, then
the only saved session, with existence and readability as the only checks. The binding
rule itself is specified in ``test_session_binding.py``. These tests keep only what belongs
to the CLI entry seam: which session a command acts on, the refusal an operator reads (exit
code 1, ``Counterfoil: <message>``, nothing launched), and the worker command's attached shell.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import project
from counterfoil_session.cli import main, parser, worker_dispatch
from counterfoil_session.launch import register_external_worker
from counterfoil_session.store import Store

GHOST = "20260101-absent0000"


class SessionAddressedCommandCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        project.initialize(self.project)
        self.store = Store(self.root / "state")
        self.first = self.store.create(self.project, "first", project_bound=True)["id"]

    def second(self) -> str:
        return self.store.create(self.project, "second", project_bound=True)["id"]

    def run_cli(
        self, *argv: str, environment: str | None = None, store: Store | None = None
    ) -> tuple[int, str, str]:
        """Run ``counterfoil`` in-process.

        ``environment`` is the COUNTERFOIL_SESSION_ID it inherits.
        """
        chosen = store or self.store
        variables = {} if environment is None else {"COUNTERFOIL_SESSION_ID": environment}
        with (
            patch.dict(os.environ, variables),
            redirect_stdout(StringIO()) as output,
            redirect_stderr(StringIO()) as errors,
        ):
            code = main(["--state-dir", str(chosen.root), *argv])
        return code, output.getvalue(), errors.getvalue()


class WhichSessionTests(SessionAddressedCommandCase):
    def test_the_only_saved_session_is_bound_without_naming_it(self) -> None:
        code, output, errors = self.run_cli("status")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn(f"Counterfoil {self.first} ", output)

    def test_the_environment_names_the_session_when_several_are_saved(self) -> None:
        second = self.second()
        code, output, _ = self.run_cli("status", environment=second)
        self.assertEqual(code, 0)
        self.assertIn(f"Counterfoil {second} ", output)
        self.assertNotIn(self.first, output)

    def test_an_explicit_id_beats_the_environment(self) -> None:
        second = self.second()
        code, output, _ = self.run_cli("status", self.first, environment=second)
        self.assertEqual(code, 0)
        self.assertIn(f"Counterfoil {self.first} ", output)

    def test_an_empty_environment_counts_as_absent(self) -> None:
        code, output, _ = self.run_cli("status", environment="")
        self.assertEqual(code, 0)
        self.assertIn(f"Counterfoil {self.first} ", output)

    def test_several_sessions_and_no_name_are_listed_never_chosen(self) -> None:
        second = self.second()
        code, output, errors = self.run_cli("status")
        self.assertEqual((code, output), (1, ""))
        self.assertIn(
            "2 saved sessions; name one (SESSION or COUNTERFOIL_SESSION_ID). "
            "Counterfoil does not choose for you:",
            errors,
        )
        self.assertIn(f"  {self.first}  {self.project}", errors)
        self.assertIn(f"  {second}  {self.project}", errors)

    def test_an_empty_store_points_at_counterfoil_open(self) -> None:
        empty = Store(self.root / "empty-state")
        code, output, errors = self.run_cli("status", store=empty)
        self.assertEqual((code, output), (1, ""))
        self.assertEqual(
            errors, "Counterfoil: No sessions yet. Run counterfoil open /path/to/project\n"
        )

    def test_no_project_is_asked_for_so_another_projects_session_still_binds(self) -> None:
        second = self.second()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        project.initialize(elsewhere)
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(elsewhere)
        code, output, _ = self.run_cli("status", environment=second)
        self.assertEqual(code, 0)
        self.assertIn(f"Counterfoil {second} ", output)

    def test_a_legacy_session_with_no_project_binding_stays_usable(self) -> None:
        legacy = self.store.create(self.project, "legacy")["id"]
        code, output, _ = self.run_cli("status", legacy)
        self.assertEqual(code, 0)
        self.assertIn(f"Counterfoil {legacy} ", output)


class RefusalTests(SessionAddressedCommandCase):
    def test_an_unknown_explicit_session_is_named_with_the_next_action(self) -> None:
        code, output, errors = self.run_cli("status", GHOST)
        self.assertEqual((code, output), (1, ""))
        self.assertIn(f"Session {GHOST} is not saved in {self.store.root}", errors)
        self.assertIn("run counterfoil sessions", errors)

    def test_an_unknown_environment_session_says_how_to_unset_it(self) -> None:
        code, output, errors = self.run_cli("status", environment=GHOST)
        self.assertEqual((code, output), (1, ""))
        self.assertIn(
            f"COUNTERFOIL_SESSION_ID {GHOST} is not saved in {self.store.root}", errors
        )
        self.assertIn("run counterfoil sessions", errors)
        self.assertIn("env -u COUNTERFOIL_SESSION_ID", errors)

    def test_a_malformed_id_is_refused_by_name_not_as_a_raw_error(self) -> None:
        for source in ("argument", "environment"):
            with self.subTest(source=source):
                if source == "argument":
                    code, output, errors = self.run_cli("status", "../escape")
                else:
                    code, output, errors = self.run_cli("status", environment="../escape")
                self.assertEqual((code, output), (1, ""))
                self.assertIn("Invalid session ID '../escape'", errors)
                self.assertIn("run counterfoil sessions", errors)

    def test_a_session_file_that_cannot_be_parsed_is_refused_with_the_way_out(self) -> None:
        (self.store.directory(self.first) / "session.json").write_text("{not json")
        code, output, errors = self.run_cli("status", self.first)
        self.assertEqual((code, output), (1, ""))
        self.assertIn(f"Session {self.first} cannot be read", errors)
        self.assertIn("run counterfoil sessions", errors)

    def test_a_json_entry_prints_the_refusal_kind_and_keeps_the_message_on_stderr(self) -> None:
        for environment, kind in ((GHOST, "unknown-session"), (None, "ambiguous")):
            with self.subTest(kind=kind):
                if kind == "ambiguous":
                    self.second()
                code, output, errors = self.run_cli(
                    "worker", "list", "--json", environment=environment
                )
                self.assertEqual(code, 1)
                self.assertEqual(
                    json.loads(output), {"schema": "counterfoil-cli-error-v1", "error": kind}
                )
                self.assertTrue(errors.startswith("Counterfoil: "))

    def test_every_session_addressed_command_stops_before_acting(self) -> None:
        log = self.root / "worker.jsonl"
        log.write_text("")
        with (
            patch("counterfoil_session.cli.shell") as shell,
            patch("counterfoil_session.cli.launch") as launch,
            patch("counterfoil_session.cli.ensure_server") as ensure_server,
            patch("counterfoil_session.cli.inspect_session") as inspect_session,
            patch("counterfoil_session.cli.stop_inspector") as stop_inspector,
            patch("counterfoil_session.app.serve") as serve,
        ):
            for argv, named in (
                (("resume",), "environment"),
                (("inspect", "--url"), "environment"),
                (("serve",), "environment"),
                (("status",), "environment"),
                (("stop-inspector",), "environment"),
                (("worker", "list"), "environment"),
                (("attach", GHOST, "claude"), "argument"),
                (("observe", GHOST, "claude", str(log)), "argument"),
            ):
                with self.subTest(argv=argv):
                    code, output, errors = self.run_cli(
                        *argv, environment=GHOST if named == "environment" else None
                    )
                    self.assertEqual((code, output), (1, ""))
                    self.assertIn("is not saved in", errors)
        for entry in (shell, launch, ensure_server, inspect_session, stop_inspector, serve):
            entry.assert_not_called()
        self.assertEqual(self.store.read(self.first)["sources"], [])


class BoundSessionReachesTheEntryTests(SessionAddressedCommandCase):
    def test_resume_enters_the_bound_session(self) -> None:
        second = self.second()
        with patch("counterfoil_session.cli.shell", return_value=0) as shell:
            self.assertEqual(self.run_cli("resume", environment=second)[0], 0)
            self.assertEqual(self.run_cli("resume", self.first, environment=second)[0], 0)
        self.assertEqual([call.args[1] for call in shell.call_args_list], [second, self.first])

    def test_attach_launches_the_provider_into_the_named_session(self) -> None:
        with (
            patch("counterfoil_session.cli.ensure_server") as ensure_server,
            patch("counterfoil_session.cli.launch", return_value=0) as launch,
        ):
            code, _, _ = self.run_cli("attach", self.first, "claude", "--", "--print")
        self.assertEqual(code, 0)
        self.assertEqual(ensure_server.call_args.args[1], self.first)
        self.assertEqual(launch.call_args.args[1:], (self.first, "claude", ["--print"]))

    def test_observe_connects_the_log_to_the_named_session(self) -> None:
        log = self.root / "observed.jsonl"
        log.write_text("")
        code, output, _ = self.run_cli("observe", self.first, "claude", str(log))
        self.assertEqual(code, 0)
        self.assertIn("Source connected", output)
        self.assertEqual(
            [item["path"] for item in self.store.read(self.first)["sources"]], [str(log)]
        )


class WorkerSessionTests(SessionAddressedCommandCase):
    def register(self, session_id: str, worker_id: str) -> None:
        log = self.root / f"{worker_id}.jsonl"
        log.write_text("")
        register_external_worker(
            self.store, session_id, "claude", worker_id, vehicle="headless", log=str(log)
        )

    def listed(
        self, *argv: str, session_id: str | None, environment: str | None = None
    ) -> list:
        """Run ``worker list --json`` the way a resumed shell does, or at the top level."""
        variables = {} if environment is None else {"COUNTERFOIL_SESSION_ID": environment}
        with patch.dict(os.environ, variables), redirect_stdout(StringIO()) as output:
            args = parser().parse_args(["worker", "list", "--json", *argv])
            self.assertEqual(worker_dispatch(args, self.store, session_id or self.first), 0)
        return json.loads(output.getvalue())

    def test_the_top_level_command_lists_the_environment_sessions_workers(self) -> None:
        second = self.second()
        self.register(second, "0f2c9e10-aaaa-4aaa-9bbb-2c3d4e5f6a7b")
        code, output, _ = self.run_cli("worker", "list", "--json", environment=second)
        self.assertEqual(code, 0)
        self.assertEqual(
            [row["provider_session_id"] for row in json.loads(output)],
            ["0f2c9e10-aaaa-4aaa-9bbb-2c3d4e5f6a7b"],
        )

    def test_an_attached_shell_lists_its_own_session_whatever_the_environment_says(
        self,
    ) -> None:
        second = self.second()
        self.register(self.first, "0f2c9e10-bbbb-4aaa-9bbb-2c3d4e5f6a7b")
        rows = self.listed(session_id=self.first, environment=second)
        self.assertEqual(
            [row["provider_session_id"] for row in rows],
            ["0f2c9e10-bbbb-4aaa-9bbb-2c3d4e5f6a7b"],
        )

    def test_naming_the_attached_session_again_is_not_a_conflict(self) -> None:
        self.register(self.first, "0f2c9e10-cccc-4aaa-9bbb-2c3d4e5f6a7b")
        rows = self.listed("--session", self.first, session_id=self.first)
        self.assertEqual(len(rows), 1)

    def test_naming_another_session_from_an_attached_shell_is_refused(self) -> None:
        second = self.second()
        with self.assertRaises(ValueError) as refusal:
            self.listed("--session", second, session_id=self.first)
        self.assertIn(
            f"This shell is attached to session {self.first}; "
            f"--session {second} would act on a different session",
            str(refusal.exception),
        )


if __name__ == "__main__":
    unittest.main()
