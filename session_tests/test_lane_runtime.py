"""Explicit session selection, external worker binding and source-bound installs.

Three regressions this module pins, in the order a lane actually meets them:
a read that silently picked one of several project sessions; a worker started
outside Astra whose native log could only be guessed at; and an installed copy
that could not name the source revision it was built from.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from astra_session import install as install_module
from astra_session import project
from astra_session.cli import main, parser
from astra_session.launch import (
    EXTERNAL_VEHICLES,
    claude_log_path,
    observed_launch,
    register_external_worker,
    worker_rows,
)
from astra_session.review_cli import dispatch, explicit_session, project_sessions
from astra_session.store import Store

WORK = {"title": "Lane runtime fixture", "evidence": [{"path": "proof.txt"}]}


class LaneRuntimeCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        project.initialize(self.project)
        (self.project / "proof.txt").write_text("Evidence the fixture can hash.\n")
        (self.project / "work.astra.json").write_text(json.dumps(WORK))
        self.ref = "file:work.astra.json"
        self.store = Store(self.root / "state")
        self.session = self.store.project_session(self.project)

    def command(self, *argv: str, session_id: str | None = None) -> tuple[int, str]:
        with redirect_stdout(StringIO()) as output:
            code = dispatch(parser().parse_args(argv), self.store, self.project, session_id)
        return code, output.getvalue()


class ExplicitSelectionTests(LaneRuntimeCase):
    def second_session(self) -> dict:
        """A second session bound to the same project, as a second shell creates."""
        other = self.store.create(self.project, "second shell", project_bound=True)
        self.assertEqual(len(project_sessions(self.store, self.project)), 2)
        return other

    def test_unnamed_read_refuses_with_the_list_once_two_sessions_are_bound(self) -> None:
        self.assertEqual(self.command("check", "--work", self.ref, "--read-only")[0], 0)
        other = self.second_session()
        for argv in (
            ("check", "--work", self.ref, "--read-only"),
            ("review", "--work", self.ref),
            ("work", "select", self.ref),
            ("handoff", "preview", "--work", self.ref),
        ):
            with self.subTest(argv=argv), self.assertRaises(ValueError) as refusal:
                self.command(*argv)
            message = str(refusal.exception)
            self.assertIn("2 Astra sessions are bound", message)
            self.assertIn(self.session["id"], message)
            self.assertIn(other["id"], message)

    def test_named_session_and_environment_binding_both_proceed(self) -> None:
        other = self.second_session()
        code, raw = self.command("work", "select", self.ref, "--session", other["id"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(raw)["session_id"], other["id"])
        self.assertIsNone(self.store.read(self.session["id"])["work_ref"])
        with patch.dict(os.environ, {"ASTRA_SESSION_ID": self.session["id"]}):
            self.assertEqual(self.command("work", "select", self.ref)[0], 0)
        self.assertEqual(self.store.read(self.session["id"])["work_ref"], self.ref)

    def test_flag_beats_environment_and_contradicting_a_shell_refuses(self) -> None:
        other = self.second_session()
        with patch.dict(os.environ, {"ASTRA_SESSION_ID": self.session["id"]}):
            args = parser().parse_args(["check", "--session", other["id"]])
            self.assertEqual(explicit_session(args, None), other["id"])
            with self.assertRaisesRegex(ValueError, "different session"):
                explicit_session(args, self.session["id"])
            self.assertEqual(
                explicit_session(parser().parse_args(["check"]), None), self.session["id"]
            )

    def test_a_named_session_from_another_state_directory_is_a_clear_refusal(self) -> None:
        with self.assertRaisesRegex(ValueError, "not saved in"):
            self.command("check", "--work", self.ref, "--session", "20260101-absent0000")

    def test_work_list_needs_no_session_but_still_checks_a_named_one(self) -> None:
        self.second_session()
        code, raw = self.command("work", "list", "--json")
        self.assertEqual(code, 0)  # two bound sessions do not block a project listing
        self.assertIsInstance(json.loads(raw), list)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        project.initialize(elsewhere)
        with self.assertRaisesRegex(ValueError, "different project"):
            dispatch(
                parser().parse_args(["work", "list"]),
                self.store,
                elsewhere,
                self.session["id"],
            )


class ExternalWorkerTests(LaneRuntimeCase):
    def log_for(self, worker_id: str) -> Path:
        path = self.root / f"{worker_id}.jsonl"
        path.write_text("")
        return path

    def register(self, worker_id: str, **overrides: object) -> dict:
        arguments: dict = {
            "vehicle": "cmux-lane",
            "work_ref": self.ref,
            "lane": "program",
            "role": "repair-lane-runtime-engineer",
            "pane": "wB:p4",
            "log": str(self.log_for(worker_id)),
        }
        arguments.update(overrides)
        return register_external_worker(
            self.store, self.session["id"], "claude", worker_id, **arguments
        )

    def test_binding_records_identity_and_links_the_native_log_by_id(self) -> None:
        worker = "0f2c9e10-1111-4aaa-9bbb-2c3d4e5f6a7b"
        receipt = self.register(worker)
        self.assertEqual(receipt["provider_session_id"], worker)
        self.assertEqual(receipt["vehicle"], "cmux-lane")
        self.assertEqual(receipt["pane_id"], "wB:p4")
        self.assertEqual(receipt["lane_ref"], "program")
        self.assertEqual(receipt["worker_ref"], "repair-lane-runtime-engineer")
        self.assertEqual(receipt["work_ref"], self.ref)
        self.assertFalse(receipt["instructions_supplied"])
        self.assertEqual(receipt["instruction_status"], "supplied-by-external-launcher")
        saved = self.store.read(self.session["id"])
        source = next(item for item in saved["sources"] if item["path"] == receipt["log_path"])
        self.assertEqual(source["provider_session_id"], worker)
        self.assertEqual(source["launch_id"], receipt["id"])
        self.assertEqual(source["work_ref"], self.ref)

    def test_one_worker_session_is_bound_once_and_never_rebound(self) -> None:
        worker = "0f2c9e10-2222-4aaa-9bbb-2c3d4e5f6a7b"
        first = self.register(worker)
        with self.assertRaisesRegex(ValueError, "already bound"):
            self.register(worker, lane="another-lane")
        receipts = self.store.read(self.session["id"])["launches"]
        self.assertEqual([item["id"] for item in receipts], [first["id"]])
        self.assertEqual(receipts[0]["lane_ref"], "program")

    def test_a_log_that_is_not_the_workers_own_is_refused(self) -> None:
        worker = "0f2c9e10-3333-4aaa-9bbb-2c3d4e5f6a7b"
        stranger = self.log_for("0f2c9e10-4444-4aaa-9bbb-2c3d4e5f6a7b")
        with self.assertRaisesRegex(ValueError, "named by its own session ID"):
            self.register(worker, log=str(stranger))
        with self.assertRaisesRegex(ValueError, "Vehicle must be one of"):
            self.register(worker, vehicle="carrier-pigeon")
        with self.assertRaisesRegex(ValueError, "identifier characters"):
            self.register("worker id with spaces")
        self.assertEqual(self.store.read(self.session["id"])["launches"], [])

    def test_a_codex_worker_must_prove_its_id_from_the_log_header(self) -> None:
        worker = "codex-0f2c9e10-5555"
        path = self.root / "rollout.jsonl"
        path.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {"id": "someone-else", "cwd": str(self.project)},
                }
            )
            + "\n"
        )
        with self.assertRaisesRegex(ValueError, "does not carry this session ID"):
            register_external_worker(
                self.store,
                self.session["id"],
                "codex",
                worker,
                vehicle="headless",
                log=str(path),
            )
        path.write_text(
            json.dumps(
                {"type": "session_meta", "payload": {"id": worker, "cwd": str(self.project)}}
            )
            + "\n"
        )
        receipt = register_external_worker(
            self.store, self.session["id"], "codex", worker, vehicle="headless", log=str(path)
        )
        self.assertEqual(receipt["log_support"], "declared-by-log-header")
        with self.assertRaisesRegex(ValueError, "needs --log"):
            register_external_worker(
                self.store, self.session["id"], "codex", "codex-other", vehicle="headless"
            )

    def test_liveness_of_an_external_worker_is_reported_as_unobservable(self) -> None:
        worker = "0f2c9e10-6666-4aaa-9bbb-2c3d4e5f6a7b"
        receipt = self.register(worker, vehicle="headless", pane=None)
        rows = worker_rows(self.store, self.session["id"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["process_observation"]["state"], "unobservable")
        self.assertEqual(rows[0]["recorded_status"], "external")
        self.assertTrue(rows[0]["log_present"])
        self.assertEqual(rows[0]["id"], receipt["id"])
        observed = observed_launch(dict(receipt, status="external"))
        self.assertNotIn("launcher_observation", observed)

    def test_claude_log_path_is_the_project_encoded_session_file(self) -> None:
        worker = "0f2c9e10-7777-4aaa-9bbb-2c3d4e5f6a7b"
        path = claude_log_path(self.project, worker)
        self.assertEqual(path.name, f"{worker}.jsonl")
        self.assertEqual(path.parent.parent, Path.home() / ".claude" / "projects")
        self.assertNotIn("/", path.parent.name)

    def test_cli_registers_lists_and_binds_a_log_to_its_receipt(self) -> None:
        worker = "0f2c9e10-8888-4aaa-9bbb-2c3d4e5f6a7b"
        log = self.log_for(worker)
        state = ["--state-dir", str(self.store.root)]
        with redirect_stdout(StringIO()) as output:
            code = main(
                [
                    *state,
                    "worker",
                    "register",
                    "--session",
                    self.session["id"],
                    "--provider-session-id",
                    worker,
                    "--vehicle",
                    "headless",
                    "--work",
                    self.ref,
                    "--lane",
                    "program",
                    "--role",
                    "probe",
                    "--log",
                    str(log),
                ]
            )
        self.assertEqual(code, 0)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["provider_session_id"], worker)
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(
                main([*state, "worker", "list", "--session", self.session["id"], "--json"]), 0
            )
        self.assertEqual(json.loads(output.getvalue())[0]["id"], receipt["id"])
        second = self.root / "second.jsonl"
        second.write_text("")
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(
                main(
                    [
                        *state,
                        "observe",
                        self.session["id"],
                        "claude",
                        str(second),
                        "--launch",
                        receipt["id"],
                    ]
                ),
                0,
            )
        self.assertIn("bound to its launch receipt", output.getvalue())
        bound = next(
            item
            for item in self.store.read(self.session["id"])["sources"]
            if item["path"] == str(second)
        )
        self.assertEqual(bound["provider_session_id"], worker)
        self.assertEqual(bound["work_ref"], self.ref)

    def test_every_declared_vehicle_is_accepted(self) -> None:
        for index, vehicle in enumerate(EXTERNAL_VEHICLES):
            worker = f"0f2c9e10-9{index}00-4aaa-9bbb-2c3d4e5f6a7b"
            with self.subTest(vehicle=vehicle):
                self.assertEqual(self.register(worker, vehicle=vehicle)["vehicle"], vehicle)


class InstallReceiptTests(unittest.TestCase):
    def git(self, root: Path, *arguments: str) -> None:
        subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_source_revision_names_the_commit_and_sees_a_dirty_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.assertEqual(install_module.source_revision(root)["status"], "unversioned")
            self.git(root, "init", "--initial-branch", "trunk")
            self.git(root, "config", "user.email", "fixture@example.invalid")
            self.git(root, "config", "user.name", "Fixture")
            (root / "module.py").write_text("value = 1\n")
            self.git(root, "add", "module.py")
            self.git(root, "commit", "-m", "fixture")
            clean = install_module.source_revision(root)
            self.assertEqual(clean["status"], "clean")
            self.assertEqual(clean["branch"], "trunk")
            self.assertRegex(clean["revision"], r"^[0-9a-f]{40}$")
            self.assertEqual(clean["changed_paths"], [])
            (root / "module.py").write_text("value = 2\n")
            dirty = install_module.source_revision(root)
            self.assertEqual(dirty["status"], "dirty")
            self.assertEqual(dirty["changed_paths"], ["module.py"])
            self.assertEqual(dirty["revision"], clean["revision"])

    def test_install_refuses_a_dirty_source_and_records_the_clean_revision(self) -> None:
        dirty = {
            "vcs": "git",
            "revision": "f" * 40,
            "branch": "feat/lane-runtime",
            "status": "dirty",
            "changed_paths": ["astra_session/cli.py"],
            "changed_count": 1,
        }
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory) / "prefix"
            with patch.object(install_module, "source_revision", return_value=dirty):
                with self.assertRaisesRegex(ValueError, "uncommitted change"):
                    install_module.install(prefix)
                self.assertFalse((prefix / "bin/astra").exists())
                install_module.install(prefix, allow_dirty=True)
            receipt = json.loads((prefix / "share/astra/app/install-receipt.json").read_text())
            self.assertTrue(receipt["installed_from_dirty_tree"])
            self.assertEqual(receipt["source_status"], "dirty")
            clean = dict(dirty, status="clean", changed_paths=[], changed_count=0)
            with patch.object(install_module, "source_revision", return_value=clean):
                install_module.install(prefix)
            receipt = json.loads((prefix / "share/astra/app/install-receipt.json").read_text())
            self.assertEqual(receipt["format"], install_module.RECEIPT_FORMAT)
            self.assertEqual(receipt["source_revision"], "f" * 40)
            self.assertEqual(receipt["source_branch"], "feat/lane-runtime")
            self.assertEqual(receipt["source_status"], "clean")
            self.assertFalse(receipt["installed_from_dirty_tree"])
            self.assertTrue(receipt["installed_at"].endswith("+00:00"))


class DiscoverCliTests(LaneRuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        folder = self.home / ".claude/projects" / claude_log_path(self.project, "x").parent.name
        folder.mkdir(parents=True)
        (folder / "abcdef12-0000.jsonl").write_text(
            json.dumps({"cwd": str(self.project), "message": {"content": "BODY_SENTINEL"}})
            + "\n"
            + json.dumps({"type": "custom-title", "customTitle": "Discover fixture"})
            + "\n"
        )
        patcher = patch.object(Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        xdg = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "xdg")})
        xdg.start()
        self.addCleanup(xdg.stop)
        for name in ("CODEX_HOME", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(name, None)

    def run_main(self, *argv: str) -> tuple[int, str]:
        with redirect_stdout(StringIO()) as output:
            code = main(["--state-dir", str(self.root / "state"), *argv])
        return code, output.getvalue()

    def test_human_output_lists_confidence_title_and_the_identity_caveat(self) -> None:
        code, text = self.run_main("discover", str(self.project))
        self.assertEqual(code, 0)
        self.assertIn("abcdef12", text)
        self.assertIn("authoritative", text)
        self.assertIn("Discover fixture", text)
        self.assertIn("omitted:", text)
        self.assertIn("Discovery is project matching; it does not prove worker identity.", text)
        self.assertNotIn("BODY_SENTINEL", text)

    def test_json_output_keeps_provider_and_path(self) -> None:
        code, text = self.run_main("discover", str(self.project), "--json", "--since", "1d")
        self.assertEqual(code, 0)
        data = json.loads(text)
        self.assertEqual(set(data), {"sessions", "omissions", "warnings"})
        self.assertEqual(data["sessions"][0]["provider"], "claude")
        self.assertTrue(data["sessions"][0]["path"].endswith("abcdef12-0000.jsonl"))

    def folder(self) -> Path:
        return self.home / ".claude/projects" / claude_log_path(self.project, "x").parent.name

    def test_lone_surrogates_and_control_characters_do_not_break_or_hijack_output(
        self,
    ) -> None:
        folder = self.folder()
        (folder / "bad-0002.jsonl").write_bytes(b'{"cwd": "/x\\ud800y"}\n')
        (folder / "bad-0003.jsonl").write_text(
            json.dumps({"cwd": str(self.project)})
            + "\n"
            + json.dumps({"type": "custom-title", "customTitle": "t\ud800"})
            + "\n"
            + json.dumps({"type": "ai-title", "aiTitle": "x \x1b]0;OWNED\x07 y"})
            + "\n",
            encoding="utf-8",
            errors="surrogatepass",
        )
        code, text = self.run_main("discover", str(self.project))
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        code, text = self.run_main("discover", str(self.project), "--json")
        self.assertEqual(code, 0)
        json.loads(text)

    def test_provider_filter_excludes_claude(self) -> None:
        code, text = self.run_main(
            "discover", str(self.project), "--json", "--provider", "codex"
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["sessions"], [])


class SelfRegistrationTests(LaneRuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        self.folder = (
            self.home / ".claude/projects" / claude_log_path(self.project, "x").parent.name
        )
        self.folder.mkdir(parents=True)
        patcher = patch.object(Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        xdg = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "xdg")})
        xdg.start()
        self.addCleanup(xdg.stop)
        for name in ("CODEX_HOME", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(name, None)

    def log(self, session_id: str) -> Path:
        path = self.folder / f"{session_id}.jsonl"
        path.write_text(json.dumps({"cwd": str(self.project)}) + "\n")
        return path

    def register_self(self, *extra: str) -> tuple[int, str, str]:
        from contextlib import redirect_stderr

        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = main(
                [
                    "--state-dir",
                    str(self.root / "state"),
                    "worker",
                    "register",
                    "--session",
                    self.session["id"],
                    "--self",
                    "--vehicle",
                    "headless",
                    *extra,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def test_environment_identity_binds_with_its_source(self) -> None:
        worker = "11111111-2222-4333-8444-555555555555"
        self.log(worker)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": worker}):
            code, out, _ = self.register_self()
        self.assertEqual(code, 0)
        receipt = json.loads(out)
        self.assertEqual(receipt["provider_session_id"], worker)
        self.assertEqual(receipt["identity_source"], "provider-environment")
        self.assertEqual(receipt["match_confidence"], "authoritative")
        self.assertIsNone(receipt["workspace"])  # the fixture project is not a Git checkout

    def test_unique_recent_session_binds(self) -> None:
        worker = "66666666-2222-4333-8444-555555555555"
        self.log(worker)
        code, out, _ = self.register_self()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["identity_source"], "unique-recent-session")

    def test_ambiguous_identity_exits_two_with_candidates_and_the_explicit_command(
        self,
    ) -> None:
        self.log("77777777-0000-4000-8000-000000000001")
        self.log("77777777-0000-4000-8000-000000000002")
        code, out, err = self.register_self()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("77777777-0000-4000-8000-000000000001", err)
        self.assertIn("77777777-0000-4000-8000-000000000002", err)
        self.assertIn("--provider-session-id", err)
        self.assertEqual(self.store.read(self.session["id"]).get("launches", []), [])

    def test_codex_session_below_the_project_root_exits_two_not_one(self) -> None:
        sub = self.project / "sub"
        sub.mkdir()
        rollout = self.home / ".codex/sessions/2026/09/29/rollout-sub.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "cx-sub", "cwd": str(sub)}})
            + "\n"
        )
        code, out, err = self.register_self()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("cx-sub", err)

    def test_refusal_lines_strip_control_characters(self) -> None:
        self.log("99999999-0000-4000-8000-000000000001")
        (self.folder / "evil\x1b[2J.jsonl").write_text(json.dumps({"cwd": str(self.project)}))
        code, _, err = self.register_self()
        self.assertEqual(code, 2)
        self.assertNotIn("\x1b", err)

    def test_self_and_explicit_id_are_mutually_exclusive(self) -> None:
        with self.assertRaises(SystemExit):
            parser().parse_args(
                [
                    "worker",
                    "register",
                    "--self",
                    "--provider-session-id",
                    "x",
                    "--vehicle",
                    "headless",
                ]
            )

    def test_explicit_registration_records_operator_declared_identity(self) -> None:
        receipt = register_external_worker(
            self.store,
            self.session["id"],
            "claude",
            "88888888-0000-4000-8000-000000000000",
            vehicle="headless",
            log=str(self.log("88888888-0000-4000-8000-000000000000")),
        )
        self.assertEqual(receipt["identity_source"], "operator-declared")
        self.assertIsNone(receipt["match_confidence"])
        self.assertIsNone(receipt["workspace"])


if __name__ == "__main__":
    unittest.main()
