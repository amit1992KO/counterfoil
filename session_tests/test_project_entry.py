from __future__ import annotations

import concurrent.futures
import io
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from astra_session.cli import main
from astra_session.observer import snapshot
from astra_session.project import initialize, primitive_store, project_context, revise_method
from astra_session.project_cli import enter
from astra_session.project_creation import (
    InternalProjectRequest,
    apply_internal_project,
    preview_internal_project,
)
from astra_session.project_scope import ProjectRef, resolve_project
from astra_session.replica import initialize_project_replica
from astra_session.store import RevisionConflict, Store


@contextmanager
def working(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class EntryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.state = self.root / "private-state"
        self.store = Store(self.state)

    def cli(self, *args: str) -> tuple[int, str]:
        stream = io.StringIO()
        with working(self.project), redirect_stdout(stream):
            code = main(["--state-dir", str(self.state), *args])
        return code, stream.getvalue()

    def test_bare_entry_adopts_cwd_and_reuses_only_its_bound_session(self) -> None:
        with patch("astra_session.cli.shell", return_value=0) as shell:
            self.assertEqual(self.cli()[0], 0)
            first = shell.call_args.args[1]
            self.assertEqual(self.cli()[0], 0)
            self.assertEqual(shell.call_args.args[1], first)
        self.assertEqual(len(self.store.sessions()), 1)
        self.assertEqual(self.store.read(first)["method_source"], "project")

    def test_provider_shortcut_activates_before_launch(self) -> None:
        with patch("astra_session.launch.launch", return_value=0) as launch:
            self.assertEqual(self.cli("gemini")[0], 0)
            sid = launch.call_args.args[1]
            self.assertEqual(launch.call_args.args[2], "gemini")
            self.assertEqual(self.store.for_launch(sid)["project"], str(self.project))
        self.assertTrue((self.project / "GEMINI.md").exists())

    def test_provider_shortcut_launches_into_the_bound_session(self) -> None:
        initialize(self.project)
        code, output = self.cli("new", "--purpose", "Court seat")
        self.assertEqual(code, 0)
        bound = json.loads(output)["id"]
        standing = self.store.project_session(self.project)["id"]
        self.assertNotEqual(bound, standing)
        with (
            patch.dict(os.environ, {"ASTRA_SESSION_ID": bound}),
            patch("astra_session.launch.launch", return_value=0) as launch,
        ):
            self.assertEqual(self.cli("claude")[0], 0)
        self.assertEqual(launch.call_args.args[1], bound)

    def test_a_binding_refusal_prints_its_message_and_launches_nothing(self) -> None:
        for label, argv, target in (
            ("provider shortcut", ("claude",), "astra_session.launch.launch"),
            ("bare entry", (), "astra_session.cli.shell"),
        ):
            with self.subTest(entry=label):
                stderr = io.StringIO()
                with (
                    patch.dict(os.environ, {"ASTRA_SESSION_ID": "20990101-0000000000"}),
                    patch(target, return_value=0) as launched,
                    redirect_stderr(stderr),
                ):
                    code, _ = self.cli(*argv)
                self.assertEqual(code, 1)
                launched.assert_not_called()
                message = stderr.getvalue()
                self.assertIn("ASTRA_SESSION_ID 20990101-0000000000 is not saved in", message)
                self.assertIn("env -u ASTRA_SESSION_ID", message)
        self.assertEqual(self.store.sessions(), [])

    def test_provider_shortcut_at_the_repository_root_refuses_an_internal_projects_session(
        self,
    ) -> None:
        internal = self.store.create(self.adopt_internal_alpha(), "Alpha", project_bound=True)
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {"ASTRA_SESSION_ID": internal["id"]}),
            patch("astra_session.launch.launch", return_value=0) as launch,
            redirect_stderr(stderr),
        ):
            code, _ = self.cli("claude")
        self.assertEqual(code, 1)
        launch.assert_not_called()
        self.assertIn("Session belongs to a different project", stderr.getvalue())
        self.assertEqual([entry["id"] for entry in self.store.sessions()], [internal["id"]])

    def test_entry_binds_by_the_environment_it_is_given_not_the_process_environment(
        self,
    ) -> None:
        initialize(self.project)
        bound = self.store.create(self.project, "Court seat", project_bound=True)["id"]
        with (
            patch.dict(os.environ, {"ASTRA_SESSION_ID": "20990101-0000000000"}),
            patch("astra_session.launch.launch", return_value=0) as launch,
            redirect_stderr(io.StringIO()),
        ):
            code = enter(
                self.store, self.project, "claude", environment={"ASTRA_SESSION_ID": bound}
            )
        self.assertEqual(code, 0)
        self.assertEqual(launch.call_args.args[1], bound)

    def test_provider_entry_preserves_json_and_streaming_stdout(self) -> None:
        for native_output in ('{"result":"ok"}\n', "data: first\n\ndata: second\n\n"):
            with self.subTest(output=native_output):
                stderr = io.StringIO()

                def provider(*args: object, output: str = native_output) -> int:
                    print(output, end="")
                    return 0

                with (
                    redirect_stderr(stderr),
                    patch("astra_session.launch.launch", side_effect=provider),
                ):
                    code, output = self.cli("codex", "--", "--json")
                self.assertEqual(code, 0)
                self.assertEqual(output, native_output)
                self.assertIn("Astra project:", stderr.getvalue())

    def adopt_internal_alpha(self) -> ProjectRef:
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        initialize(self.project)
        (self.project / "content/alpha").mkdir(parents=True)
        request = InternalProjectRequest(
            "project-alpha", "alpha", "Alpha", ("content/alpha",), "entry-alpha"
        )
        plan = preview_internal_project(self.project, request)
        apply_internal_project(self.project, request, plan.digest, request.retry_key)
        (self.project / ".astra/projects/alpha/METHOD.md").write_text("ALPHA_ENTRY_SENTINEL\n")
        return initialize_project_replica(
            resolve_project(self.project, "project-alpha"),
            "00000000-0000-4000-8000-000000000001",
        )

    def test_internal_project_entry_uses_selected_method_and_declaration(self) -> None:
        selected = self.adopt_internal_alpha()
        session = self.store.create(selected, "Alpha", project_bound=True)
        launch = self.store.for_launch(session["id"], project_ref=selected)
        self.assertEqual(launch["project_manifest"], ".astra/projects/alpha/project.json")
        self.assertIn("ALPHA_ENTRY_SENTINEL", launch["context"])
        self.assertNotIn(".astra/METHOD.md\n", launch["context"])

    def test_observation_open_does_not_adopt_project(self) -> None:
        self.assertEqual(
            self.cli(
                "open",
                ".",
                "--source",
                str(self.root / "visible.jsonl"),
                "--provider",
                "claude",
                "--no-shell",
            )[0],
            0,
        )
        self.assertFalse((self.project / ".astra").exists())

    def test_launch_refreshes_project_revision_but_draft_does_not_apply_it(self) -> None:
        initialize(self.project)
        session = self.store.project_session(self.project)
        sid = session["id"]
        before = project_context(self.project)
        changed = dict(before["method"], WS02="A project-local control check")
        result = self.store.revise(sid, 1, changed, "Control quality")
        self.assertTrue(result["draft"])
        self.assertEqual(self.store.for_launch(sid)["method"], before["method"])
        with self.assertRaises(RevisionConflict):
            self.store.revise(sid, 1, changed, "Concurrent draft")
        self.assertEqual(
            self.cli("method", "apply", "--session", sid, "--expected-revision", "1")[0], 0
        )
        self.assertEqual(self.store.for_launch(sid)["method"], changed)
        self.assertNotEqual(
            self.store.for_launch(sid)["method_digest"], before["method_digest"]
        )

    def test_owner_routing_refuses_duplicate_work_registry(self) -> None:
        (self.project / "registry").mkdir()
        owners = self.project / "owners.json"
        owners.write_text(
            json.dumps(
                {
                    "schema": "astra-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "registry"}},
                }
            )
        )
        initialize(self.project, owners=owners)
        initialize(self.project)
        record = {
            "id": "task",
            "kind": "work",
            "expected_revision": 0,
            "write_key": "write-one",
            "body": {"outcome": "One outcome", "acceptance": ["A check"]},
            "links": [],
        }
        file = self.root / "record.json"
        file.write_text(json.dumps(record))
        self.assertEqual(self.cli("records", "put", "--file", str(file))[0], 1)
        self.assertEqual(primitive_store(self.project).list_records(), [])

    def test_generic_observer_projects_primitive_rows_without_external_schema(self) -> None:
        initialize(self.project)
        primitive_store(self.project).put(
            {
                "id": "question",
                "kind": "inquiry",
                "expected_revision": 0,
                "write_key": "first",
                "body": {
                    "question": "What changed?",
                    "alternatives": ["Reality", "Visibility"],
                    "discriminator": "Matched-window source read",
                    "stop_condition": "Resolve one alternative",
                },
                "links": [],
            }
        )
        data = snapshot(self.project, [])
        self.assertEqual(len(data["workstreams"]), 6)
        inquiry = next(w for w in data["workstreams"] if w["id"] == "WS02")
        self.assertTrue(any("question" in item["label"] for item in inquiry["items"]))
        self.assertEqual(data["errors"], [])

    def test_stale_project_draft_cannot_overwrite_a_newer_revision(self) -> None:
        initialize(self.project)
        session = self.store.project_session(self.project)
        method = project_context(self.project)["method"]
        self.store.revise(session["id"], 1, method, "Draft")
        revise_method(self.project, 1, dict(method, WS00="New project rule"), "Other editor")
        self.assertEqual(
            self.cli("method", "apply", "--session", session["id"], "--expected-revision", "1")[
                0
            ],
            1,
        )
        self.assertEqual(project_context(self.project)["method_revision"], 2)

    def test_explicit_init_path_does_not_adopt_its_outer_root(self) -> None:
        initialize(self.project)
        child = self.project / "child"
        child.mkdir()
        self.assertEqual(self.cli("init", str(child))[0], 0)
        self.assertTrue((child / ".astra/project.json").is_file())
        self.assertNotEqual(
            project_context(child)["project_id"], project_context(self.project)["project_id"]
        )

    def test_concurrent_project_entries_reuse_one_session(self) -> None:
        initialize(self.project)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            sessions = list(
                pool.map(lambda _: self.store.project_session(self.project), range(8))
            )
        self.assertEqual(len({entry["id"] for entry in sessions}), 1)
        self.assertEqual(len(self.store.sessions()), 1)

    def test_project_entry_does_not_reuse_an_unrelated_purpose(self) -> None:
        initialize(self.project)
        audit = self.store.project_session(self.project, "Review another project's audit")
        default = self.store.project_session(self.project)
        self.assertNotEqual(default["id"], audit["id"])
        self.assertEqual(default["purpose"], "")
        self.assertEqual(self.store.project_session(self.project)["id"], default["id"])
        self.assertEqual(
            self.store.project_session(self.project, "Review another project's audit")["id"],
            audit["id"],
        )

    def test_draft_apply_command_preserves_custom_private_state_directory(self) -> None:
        initialize(self.project)
        store = Store(self.root / "private state with spaces")
        session = store.project_session(self.project)
        draft = store.revise(
            session["id"], 1, dict(session["method"], WS00="Changed local method"), "Draft"
        )
        command = shlex.split(draft["apply_command"])
        with working(self.project), redirect_stdout(io.StringIO()):
            self.assertEqual(main(command[1:]), 0)
        self.assertEqual(project_context(self.project)["method_revision"], 2)

    def test_generic_record_timeline_and_stats_include_all_selected_rows(self) -> None:
        initialize(self.project)
        store = primitive_store(self.project)
        for index in range(3):
            store.put(
                {
                    "id": f"work-{index}",
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": f"write-{index}",
                    "body": {"outcome": "Review", "acceptance": ["Checked"]},
                    "links": [],
                }
            )
        before = snapshot(self.project, [])
        self.assertEqual(len(before["events"]), 3)
        self.assertEqual(before["stats"]["records"], 3)
        old_event = next(
            event["id"] for event in before["events"] if "work-0" in event["label"]
        )
        store.put(
            {
                "id": "work-0",
                "kind": "work",
                "expected_revision": 1,
                "write_key": "second-version",
                "body": {"outcome": "Revised", "acceptance": ["Checked"]},
                "links": [],
            }
        )
        after = snapshot(self.project, [])
        new_event = next(event["id"] for event in after["events"] if "work-0" in event["label"])
        self.assertNotEqual(old_event, new_event)
        self.assertEqual(after["stats"]["records"], 3)


if __name__ == "__main__":
    unittest.main()
