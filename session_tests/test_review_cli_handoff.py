"""Local fixtures for CLI association, exact envelopes and recoverable upgrades."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from counterfoil_session import handoff, method_upgrade, project
from counterfoil_session.assessment import (
    assess,
    assessment_history,
    inspect_work,
    read_assessment,
    review_assessment,
)
from counterfoil_session.cli import main, parser, shell
from counterfoil_session.launch import ProcessProbe, launch, prompt_for
from counterfoil_session.review_cli import dispatch, selected_sources
from counterfoil_session.store import BASE_METHOD_2_0, Store

FIXTURE = Path(__file__).parent / "fixtures/assessment/structural.json"


class ReviewLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        project.initialize(self.project)
        self.owner = self.project / "work.counterfoil.json"
        self.body = json.loads(FIXTURE.read_text())
        self.owner.write_text(json.dumps(self.body))
        self.ref = "file:work.counterfoil.json"
        self.store = Store(self.root / "state")
        self.session = self.store.project_session(self.project)

    def save(self) -> None:
        self.owner.write_text(json.dumps(self.body))

    def reviewed(self) -> dict:
        receipt = assess(self.project, self.ref, sources=[])
        review_assessment(
            self.project,
            receipt["id"],
            "accepted-with-gaps",
            "Fixture reviewer",
            "Only continue within these unresolved fixture coverage and comparison limits",
            expected_digest=receipt["digest"],
        )
        return receipt

    def command(self, *argv: str, session_id: str | None = None) -> tuple[int, str]:
        with redirect_stdout(StringIO()) as output:
            code = dispatch(
                parser().parse_args(argv), self.store, self.project, session_id, environment={}
            )
        return code, output.getvalue()

    def test_selection_is_project_bound_and_unassigned_logs_remain_unassigned(self) -> None:
        old = self.root / "old.jsonl"
        old.write_text("")
        self.store.add_source(self.session["id"], "claude", old)
        self.command("work", "select", self.ref, "--lane", "lane-a", "--worker", "worker-a")
        selected = self.store.for_launch(self.session["id"])
        self.assertEqual(selected["work_ref"], self.ref)
        self.assertEqual(selected["lane_ref"], "lane-a")
        self.assertEqual(selected_sources(selected, self.ref), [])
        self.store.add_source(self.session["id"], "claude", old)
        self.assertIsNone(self.store.read(self.session["id"])["sources"][0]["work_ref"])
        self.command("work", "clear")
        self.assertIsNone(self.store.for_launch(self.session["id"])["work_ref"])
        with self.assertRaises(ValueError):
            self.command("work", "select", "file:missing.counterfoil.json")
        unbound = self.store.create(self.project)
        with self.assertRaisesRegex(ValueError, "project-bound"):
            self.store.select_work(unbound["id"], self.ref)

    def test_launch_snapshot_receipt_prompt_and_log_association_are_immutable(self) -> None:
        self.store.select_work(self.session["id"], self.ref, lane="a", worker="b")
        child = Mock(pid=12345)
        child.wait.return_value = 0
        with (
            patch("counterfoil_session.launch.provider_command", return_value=["fixture"]),
            patch("counterfoil_session.launch.subprocess.Popen", return_value=child),
            patch(
                "counterfoil_session.launch.process_probe",
                return_value=ProcessProbe("present", "fixture"),
            ),
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(launch(self.store, self.session["id"], "claude"), 0)
        saved = self.store.read(self.session["id"])
        receipt = saved["launches"][0]
        path = Path(receipt["instruction_snapshot"])
        raw = path.read_bytes()
        snapshot = json.loads(raw)
        for obj in (receipt, snapshot):
            self.assertEqual(
                (obj["work_ref"], obj["lane_ref"], obj["worker_ref"]), (self.ref, "a", "b")
            )
        self.assertIn(self.ref, snapshot["prompt"])
        self.assertEqual(saved["sources"][0]["work_ref"], self.ref)
        self.assertEqual(saved["sources"][0]["run_id"], receipt["id"])
        self.store.select_work(self.session["id"], None)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.store.read(self.session["id"])["launches"][0], receipt)
        self.assertIn('"work_ref": null', prompt_for(self.store.for_launch(self.session["id"])))

    def test_shell_routes_resumed_session_not_cwd_or_other_session(self) -> None:
        other = self.root / "other"
        other.mkdir()
        project.initialize(other)
        other_session = self.store.project_session(other)
        commands = [
            f"work select {self.ref} --lane shell --worker native",
            "check --read-only --json",
            "method show",
            "work --help",
            "exit",
        ]
        before = other_session.copy()
        with (
            patch("counterfoil_session.cli.ensure_server", return_value={"port": 1234}),
            patch("builtins.input", side_effect=commands),
            patch("pathlib.Path.cwd", return_value=other),
            redirect_stdout(StringIO()) as output,
        ):
            self.assertEqual(shell(self.store, self.session["id"]), 0)
        self.assertIn(self.ref, output.getvalue())
        self.assertEqual(self.store.read(self.session["id"])["lane_ref"], "shell")
        self.assertEqual(self.store.read(other_session["id"]), before)

    def test_implicit_work_skips_a_session_saved_before_the_project_was_readopted(self) -> None:
        old = self.store.read(self.session["id"])
        shutil.rmtree(self.project)
        self.project.mkdir()
        project.initialize(self.project)
        self.save()
        code, raw = self.command("work", "list", "--json")
        self.assertEqual(code, 0)
        self.assertIsInstance(json.loads(raw), list)
        self.command("check", "--work", self.ref, "--read-only", "--json")
        self.assertEqual(self.store.read(self.session["id"]), old)
        current = self.store.project_session(self.project)
        self.command("work", "select", self.ref)
        self.assertEqual(self.store.read(current["id"])["work_ref"], self.ref)

    def test_the_cli_edge_hands_the_process_environment_to_the_command(self) -> None:
        other = self.store.create(self.project, "second shell", project_bound=True)
        with (
            patch("counterfoil_session.project_cli.current_project", return_value=self.project),
            patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": other["id"]}),
            redirect_stdout(StringIO()),
        ):
            code = main(["--state-dir", str(self.store.root), "work", "select", self.ref])
        self.assertEqual(code, 0)
        self.assertEqual(self.store.read(other["id"])["work_ref"], self.ref)
        self.assertIsNone(self.store.read(self.session["id"])["work_ref"])

    def test_a_binding_refusal_is_an_counterfoil_error_with_exit_code_one(self) -> None:
        foreign_project = self.root / "foreign"
        foreign_project.mkdir()
        project.initialize(foreign_project)
        foreign = self.store.project_session(foreign_project)
        before = self.store.read(self.session["id"])
        for label, argv, environment in (
            ("--session", ["--session", foreign["id"]], {}),
            ("COUNTERFOIL_SESSION_ID", [], {"COUNTERFOIL_SESSION_ID": foreign["id"]}),
        ):
            with (
                self.subTest(source=label),
                patch(
                    "counterfoil_session.project_cli.current_project", return_value=self.project
                ),
                patch.dict(os.environ, environment),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()) as error,
            ):
                code = main(
                    ["--state-dir", str(self.store.root), "check", "--work", self.ref, *argv]
                )
            self.assertEqual(code, 1)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("Counterfoil: ", error.getvalue())
            self.assertIn("Session belongs to a different project", error.getvalue())
            self.assertIn(label, error.getvalue())
        self.assertEqual(self.store.read(self.session["id"]), before)

    def test_json_entries_print_the_refusal_kind_and_keep_the_message_on_stderr(self) -> None:
        foreign_project = self.root / "foreign"
        foreign_project.mkdir()
        project.initialize(foreign_project)
        foreign = self.store.project_session(foreign_project)
        before = self.store.read(self.session["id"])
        for argv in (
            ["check", "--work", self.ref, "--read-only", "--json"],
            ["review", "--work", self.ref, "--json"],
            ["handoff", "preview", "--work", self.ref, "--json"],
            ["work", "list", "--json"],
        ):
            with (
                self.subTest(argv=argv),
                patch(
                    "counterfoil_session.project_cli.current_project", return_value=self.project
                ),
                patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": foreign["id"]}),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()) as error,
            ):
                code = main(["--state-dir", str(self.store.root), *argv])
            self.assertEqual(code, 1)
            self.assertEqual(
                json.loads(output.getvalue()),
                {"schema": "counterfoil-cli-error-v1", "error": "foreign-project"},
            )
            self.assertTrue(error.getvalue().startswith("Counterfoil: "))
            self.assertIn("Session belongs to a different project", error.getvalue())
        self.assertEqual(self.store.read(self.session["id"]), before)

    def test_work_select_and_clear_with_no_bound_session_use_the_standing_session(self) -> None:
        store = Store(self.root / "fresh-state")

        def run(*argv: str) -> None:
            with redirect_stdout(StringIO()):
                dispatch(parser().parse_args(argv), store, self.project, None, environment={})

        run("work", "select", self.ref)
        (entry,) = store.sessions()
        self.assertEqual(store.read(entry["id"])["work_ref"], self.ref)
        self.assertEqual(store.read(entry["id"])["method_source"], "project")
        run("work", "clear")
        self.assertEqual(store.sessions(), [entry])
        self.assertIsNone(store.read(entry["id"])["work_ref"])

    def test_reads_in_an_unadopted_project_act_on_no_session(self) -> None:
        bare = self.root / "bare"
        (bare / "work").mkdir(parents=True)
        (bare / "work/case.counterfoil.json").write_text(json.dumps({"title": "Owned work"}))
        before = self.store.sessions()
        with redirect_stdout(StringIO()):
            code = dispatch(
                parser().parse_args(
                    ["check", "--work", "file:work/case.counterfoil.json", "--input-template"]
                ),
                self.store,
                bare,
                environment={},
            )
        self.assertEqual(code, 0)
        self.assertFalse((bare / ".counterfoil").exists())
        self.assertEqual(self.store.sessions(), before)
        with self.assertRaisesRegex(ValueError, "not adopted"):
            dispatch(
                parser().parse_args(["work", "list"]),
                self.store,
                bare,
                self.session["id"],
                environment={},
            )

    def test_native_launch_sources_reconcile_exact_reads_and_preserve_identity(self) -> None:
        definition = self.project / "definition.md"
        definition.write_text("A sanitized capability definition.\n")
        self.body["checks"]["capabilities"] = {
            "required": ["local-definition"],
            "declared": ["local-definition"],
            "observed": [],
            "capture": "complete",
            "definitions": [{"capability": "local-definition", "path": "definition.md"}],
        }
        self.save()

        def rows(provider: str, native_id: str) -> list[dict]:
            if provider == "codex":
                return [
                    {
                        "type": "session_meta",
                        "payload": {"id": native_id, "cwd": str(self.project)},
                    },
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "call_id": "same-call",
                            "name": "read_file",
                            "arguments": json.dumps({"path": "definition.md"}),
                        },
                    },
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "same-call",
                            "output": definition.read_text(),
                        },
                    },
                ]
            return [
                {
                    "sessionId": native_id,
                    "cwd": str(self.project),
                    "message": {"content": [block]},
                }
                for block in (
                    {
                        "type": "tool_use",
                        "id": "same-call",
                        "name": "Read",
                        "input": {"file_path": str(definition)},
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "same-call",
                        "content": definition.read_text(),
                    },
                )
            ]

        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                session = self.store.create(self.project, project_bound=True)
                sid = session["id"]
                old_path = self.root / f"old-{provider}.jsonl"
                old_path.write_text(
                    "\n".join(json.dumps(row) for row in rows(provider, "old-native"))
                )
                self.store.add_source(sid, provider, old_path)
                self.store.select_work(sid, self.ref)

                def start_process(
                    *args: object,
                    sid: str = sid,
                    provider: str = provider,
                    **kwargs: object,
                ) -> Mock:
                    receipt = self.store.read(sid)["launches"][0]
                    native_id = receipt["provider_session_id"] or "codex-native-session"
                    content = rows(provider, native_id)
                    if provider == "claude":
                        encoded = re.sub(r"[^a-zA-Z0-9]", "-", str(self.project))
                        path = self.root / ".claude/projects" / encoded / f"{native_id}.jsonl"
                    else:
                        path = (
                            self.root
                            / "codex-home/sessions"
                            / datetime.now(UTC).strftime("%Y/%m/%d")
                            / "rollout.jsonl"
                        )
                        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text())
                        content.insert(
                            1,
                            {
                                "type": "response_item",
                                "payload": {
                                    "role": "user",
                                    "content": [{"text": snapshot["prompt"]}],
                                },
                            },
                        )
                    path.parent.mkdir(parents=True, exist_ok=True)
                    # A second native run reuses the call ID but must not inherit work.
                    content.extend(rows(provider, "unrelated-native"))
                    path.write_text("\n".join(json.dumps(row) for row in content))

                    def wait_for_link() -> int:
                        deadline = time.monotonic() + 4
                        while time.monotonic() < deadline:
                            if len(self.store.read(sid)["sources"]) == 2:
                                return 0
                            time.sleep(0.01)
                        self.fail("Native log was not linked before the fixture process exited")

                    return Mock(pid=12345, wait=Mock(side_effect=wait_for_link))

                with (
                    patch(
                        "counterfoil_session.launch.provider_command", return_value=["fixture"]
                    ),
                    patch(
                        "counterfoil_session.launch.subprocess.Popen", side_effect=start_process
                    ),
                    patch(
                        "counterfoil_session.launch.process_probe",
                        return_value=ProcessProbe("present", "fixture"),
                    ),
                    patch("pathlib.Path.home", return_value=self.root),
                    patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex-home")}),
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(launch(self.store, sid, provider), 0)
                saved = self.store.read(sid)
                launch_receipt = saved["launches"][0]
                linked = selected_sources(saved, self.ref)
                self.assertEqual(len(linked), 1)
                self.assertEqual(linked[0]["launch_id"], launch_receipt["id"])
                self.assertEqual(
                    linked[0]["provider_session_id"], launch_receipt["provider_session_id"]
                )
                result = assess(self.project, self.ref, sources=linked, persist=False)
                self.assertEqual(
                    result["distinctions"]["observed"]["capabilities"]["loaded"],
                    ["local-definition"],
                )
                self.assertNotIn(
                    "capabilities.missing-load", [f["rule"] for f in result["findings"]]
                )
                events = result["snapshot"]["events"]
                assigned = [e for e in events if e["source"]["work_ref"] == self.ref]
                unrelated = [e for e in events if e["source"]["run_id"] == "unrelated-native"]
                self.assertEqual(len(assigned), 2)
                self.assertEqual(len(unrelated), 2)
                self.assertTrue(
                    all(e["source"]["launch_id"] == launch_receipt["id"] for e in assigned)
                )
                self.assertTrue(
                    all(
                        e["source"]["provider_session_id"]
                        == launch_receipt["provider_session_id"]
                        for e in assigned
                    )
                )
                self.assertTrue(all(e["source"]["work_ref"] is None for e in unrelated))
                self.assertNotEqual(
                    assigned[1]["correlated_call"], unrelated[1]["correlated_call"]
                )
                coverage = result["snapshot"]["coverage"]["native_sources"][0]
                self.assertEqual(
                    coverage["associated_native_runs"], [launch_receipt["provider_session_id"]]
                )
                self.assertIsNone(saved["sources"][0]["work_ref"])
                all_sources = assess(
                    self.project, self.ref, sources=saved["sources"], persist=False
                )
                self.assertTrue(
                    all(
                        event["source"]["work_ref"] is None
                        for event in all_sources["snapshot"]["events"]
                        if event["source"]["path"] == str(old_path)
                    )
                )
                self.store.select_work(sid, None)
                self.assertEqual(selected_sources(self.store.read(sid), self.ref), linked)

                # Old saved-source shape is recovered read-only from its own receipt.
                def legacy_shape(value: dict, provider: str = provider) -> None:
                    value["sources"][1].pop("launch_id")
                    value["sources"][1].pop("provider_session_id")
                    if provider == "codex":
                        value["launches"][0]["provider_session_id"] = None

                self.store.update(sid, legacy_shape)
                historical = self.store.read(sid)
                recovered = selected_sources(historical, self.ref)
                self.assertEqual(recovered, linked)
                self.assertEqual(self.store.read(sid), historical)
                self.assertEqual(
                    assess(self.project, self.ref, sources=recovered, persist=False)[
                        "distinctions"
                    ]["observed"]["capabilities"]["loaded"],
                    ["local-definition"],
                )
                unmapped = selected_sources({**historical, "launches": []}, self.ref)
                self.assertEqual(
                    assess(self.project, self.ref, sources=unmapped, persist=False)[
                        "distinctions"
                    ]["observed"]["capabilities"]["loaded"],
                    [],
                )

                # A known launch cannot assign a different native run even with exact bytes.
                wrong = [{**linked[0], "provider_session_id": "another-native"}]
                result = assess(self.project, self.ref, sources=wrong, persist=False)
                self.assertEqual(
                    result["distinctions"]["observed"]["capabilities"]["loaded"], []
                )
                self.assertIsNone(
                    result["snapshot"]["coverage"]["native_sources"][0]["work_ref"]
                )

    def test_shell_keeps_a_prompt_after_policy_refresh_failure(self) -> None:
        with (
            patch("counterfoil_session.cli.ensure_server", return_value={"port": 1234}),
            patch("builtins.input", return_value="exit") as user_input,
            patch.object(
                self.store,
                "for_launch",
                side_effect=[self.session, ValueError("Interrupted upgrade")],
            ),
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(shell(self.store, self.session["id"]), 0)
        user_input.assert_called_once()

    def nested_record_work(self, required: str = "file:required.md") -> str:
        (self.project / "child.counterfoil.json").write_text(
            json.dumps({"dependencies": [required]})
        )
        (self.project / "required.md").write_text("Deciding evidence from the nested child.\n")
        fallback = project.primitive_store(self.project)
        for identifier, body, links in (
            ("child", {"dependencies": ["file:child.counterfoil.json"]}, []),
            ("parent", {}, [{"relation": "depends_on", "target": "child"}]),
        ):
            fallback.put(
                {
                    "id": identifier,
                    "kind": "work",
                    "expected_revision": 0,
                    "write_key": identifier,
                    "body": {
                        "outcome": "Retain nested deciding evidence",
                        "acceptance": ["reviewed"],
                        **body,
                    },
                    "links": links,
                }
            )
        return "record:parent"

    def test_related_record_file_closure_is_mandatory_and_review_freshness_bound(self) -> None:
        ref = self.nested_record_work()
        receipt = assess(self.project, ref, sources=[])
        snapshot = receipt["snapshot"]
        node_ids = {node["id"] for node in snapshot["graph"]["nodes"]}
        self.assertTrue(all(edge["source"] in node_ids for edge in snapshot["graph"]["edges"]))
        self.assertEqual(
            {e["ref"] for e in snapshot["evidence"]},
            {"record:parent", "record:child", "child.counterfoil.json", "required.md"},
        )
        self.assertTrue(all(e["mandatory"] for e in snapshot["evidence"]))
        self.assertIn(
            {
                "source": "record:child",
                "target": "child.counterfoil.json",
                "relation": "depends_on",
            },
            snapshot["graph"]["edges"],
        )
        self.assertIn(
            {
                "source": "child.counterfoil.json",
                "target": "required.md",
                "relation": "depends_on",
            },
            snapshot["graph"]["edges"],
        )
        review_assessment(
            self.project,
            receipt["id"],
            "accepted-with-gaps",
            "Reviewer",
            "Preserve missing structured check coverage",
            expected_digest=receipt["digest"],
        )
        preview = handoff.preview_handoff(self.project, ref)
        self.assertTrue(preview["ready"], preview)
        self.assertEqual(preview["packet"]["omissions"], [])
        tight = handoff.preview_handoff(self.project, ref, budget=100)
        self.assertFalse(tight["ready"])
        self.assertIn("mandatory", tight["reason"].lower())
        destination = self.project / "packet.json"
        with self.assertRaises(ValueError):
            handoff.pack_handoff(self.project, ref, destination, budget=100)
        self.assertFalse(destination.exists())
        (self.project / "required.md").write_text("Changed deciding evidence.\n")
        self.assertTrue(read_assessment(self.project, receipt["id"])["stale"])
        self.assertFalse(handoff.preview_handoff(self.project, ref)["ready"])

    def test_related_record_nested_missing_unsafe_and_redacted_files_fail_closed(self) -> None:
        ref = self.nested_record_work()
        child = self.project / "child.counterfoil.json"
        outside = self.root / "outside.md"
        outside.write_text("Outside the project")
        (self.project / "linked.md").symlink_to(outside)
        for target in ("file:missing.md", "file:../outside.md", "file:.env", "file:linked.md"):
            with self.subTest(target=target):
                child.write_text(json.dumps({"dependencies": [target]}))
                with self.assertRaises((OSError, ValueError)):
                    inspect_work(self.project, ref, sources=[])
                with self.assertRaises((OSError, ValueError)):
                    assess(self.project, ref, sources=[])
        child.write_text(json.dumps({"dependencies": ["file:required.md"]}))
        (self.project / "required.md").write_text("api_key=private-fixture-value\n")
        receipt = assess(self.project, ref, sources=[])
        self.assertNotIn("private-fixture-value", json.dumps(receipt))
        review_assessment(
            self.project,
            receipt["id"],
            "accepted-with-gaps",
            "Reviewer",
            "Retain incomplete evidence as an explicit limit",
            expected_digest=receipt["digest"],
        )
        preview = handoff.preview_handoff(self.project, ref)
        self.assertFalse(preview["ready"])
        self.assertIn("redacted", preview["reason"])

    def test_related_record_unresolved_dependency_reaches_handoff_gate(self) -> None:
        ref = self.nested_record_work()
        fallback = project.primitive_store(self.project)
        child = next(row for row in fallback.list_records() if row["id"] == "child")
        fallback.put(
            {
                "id": "child",
                "kind": "work",
                "expected_revision": 1,
                "write_key": "child-unresolved",
                "body": {**child["body"], "dependencies": ["record:absent"]},
                "links": [],
            }
        )
        receipt = assess(self.project, ref, sources=[])
        review_assessment(
            self.project,
            receipt["id"],
            "accepted-with-gaps",
            "Reviewer",
            "Retain unresolved owner dependency",
            expected_digest=receipt["digest"],
        )
        preview = handoff.preview_handoff(self.project, ref)
        self.assertFalse(preview["ready"])
        self.assertIn("record:absent", preview["reason"])

    def test_cli_main_readonly_input_template_no_project_or_state_writes(self) -> None:
        def tree() -> dict:
            return {
                str(path): path.read_bytes() for path in self.root.rglob("*") if path.is_file()
            }

        before = tree()
        with (
            patch("counterfoil_session.project_cli.current_project", return_value=self.project),
            redirect_stdout(StringIO()) as output,
        ):
            code = main(
                [
                    "--state-dir",
                    str(self.store.root),
                    "check",
                    "--work",
                    self.ref,
                    "--input-template",
                ]
            )
        template = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(template["work_ref"], self.ref)
        self.assertTrue(template["base_source_versions"])
        self.assertEqual(tree(), before)
        code, output = self.command("check", "--work", self.ref, "--read-only")
        self.assertEqual(code, 1)
        self.assertIn("Owner:", output)
        self.assertIn("Next:", output)
        self.assertEqual(tree(), before)
        directory = self.project / ".counterfoil/review-inputs"
        directory.mkdir()
        (directory / "case.json").write_text(json.dumps(template))
        self.command(
            "check",
            "--work",
            self.ref,
            "--input",
            ".counterfoil/review-inputs/case.json",
            "--json",
        )
        self.assertEqual(len(assessment_history(self.project, self.ref)), 1)
        self.assertEqual(self.owner.read_bytes(), before[str(self.owner)])

    def test_review_needs_explicit_fields_digest_and_matching_work(self) -> None:
        _, raw = self.command("check", "--work", self.ref, "--json")
        receipt = json.loads(raw)
        self.assertIsNone(
            json.loads(self.command("review", "--work", self.ref, "--json")[1])["review"]
        )
        with self.assertRaisesRegex(ValueError, "requires"):
            self.command("review", "--work", self.ref, "--verdict", "accepted")
        with self.assertRaises(ValueError):
            self.command(
                "review",
                "--work",
                self.ref,
                "--verdict",
                "accepted",
                "--reviewer",
                "R",
                "--rationale",
                "Explicit",
                "--expected-digest",
                receipt["digest"],
            )
        code, raw = self.command(
            "review",
            "--work",
            self.ref,
            "--assessment",
            receipt["id"],
            "--verdict",
            "accepted-with-gaps",
            "--reviewer",
            "R",
            "--rationale",
            "Retain all recorded gaps",
            "--expected-digest",
            receipt["digest"],
            "--json",
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(raw)["verdict"], "accepted-with-gaps")

    def test_exact_utf8_envelope_qualified_review_and_roundtrip(self) -> None:
        (self.project / "evidence.txt").write_text("ראיות\n" * 100)
        self.body["evidence"] = [{"path": "evidence.txt"}]
        self.save()
        self.reviewed()
        preview = handoff.preview_handoff(self.project, self.ref)
        self.assertTrue(preview["ready"], preview)
        output = self.project / "packet.json"
        packed = handoff.pack_handoff(self.project, self.ref, output)
        raw = output.read_bytes()
        packet = json.loads(raw)
        self.assertEqual(len(raw), packet["declared_bytes"])
        self.assertEqual(len(raw), packed["bytes"])
        self.assertGreater(len(raw), len(raw.decode()))
        self.assertEqual(packet["review"]["verdict"], "accepted-with-gaps")
        self.assertTrue(packet["review"]["limits"])
        self.assertTrue(packet["review"]["unresolved_findings"])
        self.assertTrue(handoff.verify_handoff(self.project, output, self.ref)["valid"])
        self.assertEqual(preview["packet"], packet)

    def test_optional_omission_is_deterministic_and_exact_budget_counts_envelope(self) -> None:
        (self.project / "optional.txt").write_text("ת\n" * 15_000)
        self.body["evidence"] = [{"path": "optional.txt", "mandatory": False}]
        self.save()
        self.reviewed()
        all_items = handoff.preview_handoff(self.project, self.ref)
        budget = all_items["required_bytes"] + 10
        small = handoff.preview_handoff(self.project, self.ref, budget)
        self.assertTrue(small["ready"], small)
        self.assertEqual(small, handoff.preview_handoff(self.project, self.ref, budget))
        self.assertEqual(small["packet"]["omissions"][0]["path"], "optional.txt")
        self.assertLessEqual(small["bytes"], budget)
        self.assertGreater(all_items["bytes"], budget)
        packed = self.project / "small.json"
        handoff.pack_handoff(self.project, self.ref, packed, budget)
        self.assertTrue(handoff.verify_handoff(self.project, packed)["valid"])

    def test_missing_review_overflow_invalid_budget_preserve_all_destinations(self) -> None:
        self.assertFalse(handoff.preview_handoff(self.project, self.ref)["ready"])
        self.reviewed()
        output = self.project / "existing.json"
        output.write_text("keep exact existing bytes")
        for budget in (0, True, -1, 32_000_001, "100"):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                handoff.pack_handoff(self.project, self.ref, output, budget)
        overflow = handoff.preview_handoff(self.project, self.ref, 1)
        self.assertFalse(overflow["ready"])
        self.assertGreater(overflow["required_bytes"], 1)
        for path in (output, self.project / "new.json"):
            with self.assertRaises(ValueError):
                handoff.pack_handoff(self.project, self.ref, path, 1)
        self.assertEqual(output.read_text(), "keep exact existing bytes")
        self.assertFalse((self.project / "new.json").exists())
        with self.assertRaisesRegex(ValueError, "Existing"):
            handoff.pack_handoff(self.project, self.ref, output)

    def test_output_paths_refuse_symlinks_state_instructions_secrets_and_evidence(self) -> None:
        self.reviewed()
        link = self.project / "link"
        link.symlink_to(self.root, target_is_directory=True)
        for name in (
            "link/out.json",
            ".env.json",
            ".counterfoil/state/x.json",
            "AGENTS.md",
            "work.counterfoil.json",
            "../out.json",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                handoff.pack_handoff(self.project, self.ref, name)
        self.assertFalse((self.root / "out.json").exists())

    def test_tampered_envelope_even_resealed_or_reordered_is_rejected(self) -> None:
        (self.project / "evidence.txt").write_text("Required exact content")
        self.body["evidence"] = [{"path": "evidence.txt"}]
        self.save()
        self.reviewed()
        output = self.project / "packet.json"
        handoff.pack_handoff(self.project, self.ref, output)
        original = json.loads(output.read_bytes())
        mutations = [
            lambda p: p.update(project_id="another"),
            lambda p: p.update(work_ref="file:other.counterfoil.json"),
            lambda p: p.update(method_digest="a" * 64),
            lambda p: p["source_versions"][0].update(sha256="b" * 64),
            lambda p: p["review"].update(verdict="accepted"),
            lambda p: p["evidence"].reverse(),
            lambda p: p["evidence"].pop(),
            lambda p: p["omissions"].append({"path": "evidence.txt", "mandatory": False}),
        ]
        for mutate in mutations:
            packet = copy.deepcopy(original)
            mutate(packet)
            output.write_bytes(handoff._seal(packet))
            with self.assertRaises(ValueError):
                handoff.verify_handoff(self.project, output, self.ref)
        output.write_text(json.dumps(original, indent=2))
        with self.assertRaises(ValueError):
            handoff.verify_handoff(self.project, output)

    def test_stale_sources_method_new_unreviewed_assessment_and_other_project_refuse(
        self,
    ) -> None:
        self.reviewed()
        output = self.project / "packet.json"
        handoff.pack_handoff(self.project, self.ref, output)
        other = self.root / "other"
        other.mkdir()
        project.initialize(other)
        (other / "work.counterfoil.json").write_bytes(self.owner.read_bytes())
        with self.assertRaises(ValueError):
            handoff.verify_handoff(other, output)
        assess(self.project, self.ref, sources=[])
        with self.assertRaisesRegex(ValueError, "review"):
            handoff.verify_handoff(self.project, output)
        self.reviewed()
        self.owner.write_text(self.owner.read_text() + "\n")
        self.assertFalse(handoff.preview_handoff(self.project, self.ref)["ready"])
        self.reviewed()
        guide = self.project / ".counterfoil/METHOD.md"
        guide.write_text(guide.read_text() + "\nChanged policy\n")
        self.assertFalse(handoff.preview_handoff(self.project, self.ref)["ready"])

    def test_required_redacted_bytes_never_become_exact_even_with_qualified_review(
        self,
    ) -> None:
        (self.project / "evidence.json").write_text('{"api_key":"private-fixture"}')
        self.body["evidence"] = [{"path": "evidence.json"}]
        self.save()
        self.reviewed()
        result = handoff.preview_handoff(self.project, self.ref)
        self.assertFalse(result["ready"])
        self.assertIn("redacted", result["reason"])
        with self.assertRaises(ValueError):
            handoff.pack_handoff(self.project, self.ref, "no.json")
        self.assertFalse((self.project / "no.json").exists())

    def test_method_projection_and_mandatory_dependency_cannot_be_omitted(self) -> None:
        dependent = self.project / "dependencies/child.counterfoil.json"
        dependent.parent.mkdir()
        dependent.write_text(json.dumps({"id": "child", "evidence": [{"path": "proof.txt"}]}))
        (self.project / "proof.txt").write_text("Deciding dependency evidence\n" * 200)
        self.body["dependencies"] = ["file:dependencies/child.counterfoil.json"]
        self.save()
        self.reviewed()
        preview = handoff.preview_handoff(self.project, self.ref)
        self.assertTrue(preview["ready"], preview)
        retained = {item["ref"] for item in preview["packet"]["evidence"]}
        self.assertIn("dependencies/child.counterfoil.json", retained)
        self.assertIn("proof.txt", retained)
        self.assertFalse(handoff.preview_handoff(self.project, self.ref, 100)["ready"])
        schema = json.loads((FIXTURE.parent / "handoff.schema.json").read_text())
        self.assertEqual(set(preview["packet"]), set(schema["required"]))
        guide = self.project / ".counterfoil/METHOD.md"
        guide.write_text(guide.read_text() + '\n{"api_key":"fixture-only-secret"}\n')
        self.reviewed()
        blocked = handoff.preview_handoff(self.project, self.ref)
        self.assertFalse(blocked["ready"])
        self.assertIn("projection", blocked["reason"])

    def test_unresolved_required_dependency_blocks_qualified_handoff(self) -> None:
        self.body["dependencies"] = ["record:missing-owner"]
        self.save()
        self.reviewed()
        result = handoff.preview_handoff(self.project, self.ref)
        self.assertFalse(result["ready"])
        self.assertIn("Unresolved required dependency", result["reason"])
        with self.assertRaises(ValueError):
            handoff.pack_handoff(self.project, self.ref, "unresolved.json")
        self.assertFalse((self.project / "unresolved.json").exists())

    def registry_step(self, dependencies: list[str]) -> None:
        registry = self.project / "registry"
        registry.mkdir()
        self.owner = registry / "program.json"
        self.body = {
            "steps": [
                {
                    "sid": "STP-1",
                    "title": "Registry work",
                    "owner": "Registry operator",
                    "dependencies": dependencies,
                }
            ]
        }
        self.ref = "file:registry/program.json#STP-1"
        self.save()

    def test_registry_step_missing_dependency_blocks_preview_and_pack(self) -> None:
        self.registry_step(["record:missing-owner"])
        receipt = self.reviewed()
        self.assertEqual(receipt["snapshot"]["work"]["owner"], "Registry operator")
        self.assertTrue(
            any(
                edge["source"] == self.ref and edge["target"] == "record:missing-owner"
                for edge in receipt["snapshot"]["graph"]["edges"]
            )
        )
        preview = handoff.preview_handoff(self.project, self.ref)
        self.assertFalse(preview["ready"], preview)
        self.assertIn("Unresolved required dependency record:missing-owner", preview["reason"])
        output = self.project / "registry-missing.json"
        with self.assertRaisesRegex(ValueError, "Unresolved required dependency"):
            handoff.pack_handoff(self.project, self.ref, output)
        self.assertFalse(output.exists())

    def test_registry_step_resolved_dependency_closure_remains_mandatory(self) -> None:
        self.registry_step(["file:child.counterfoil.json"])
        (self.project / "child.counterfoil.json").write_text(
            json.dumps({"id": "child", "dependencies": ["file:grandchild.counterfoil.json"]})
        )
        (self.project / "grandchild.counterfoil.json").write_text(
            json.dumps(
                {"id": "grandchild", "evidence": [{"path": "proof.txt", "mandatory": False}]}
            )
        )
        proof = "Exact deciding dependency evidence\n" * 200
        (self.project / "proof.txt").write_text(proof)
        self.reviewed()
        preview = handoff.preview_handoff(self.project, self.ref)
        self.assertTrue(preview["ready"], preview)
        required = {
            "registry/program.json",
            "child.counterfoil.json",
            "grandchild.counterfoil.json",
            "proof.txt",
        }
        budget = preview["required_bytes"] + 10
        packet = handoff.preview_handoff(self.project, self.ref, budget)["packet"]
        retained = {item["ref"]: item for item in packet["evidence"]}
        self.assertEqual(set(retained), required)
        self.assertTrue(all(item["mandatory"] for item in retained.values()))
        self.assertEqual(retained["proof.txt"]["content"], proof)
        self.assertFalse(packet["omissions"])
        overflow = handoff.preview_handoff(self.project, self.ref, budget // 2)
        self.assertFalse(overflow["ready"])
        output = self.project / "registry-resolved.json"
        handoff.pack_handoff(self.project, self.ref, output, budget)
        self.assertTrue(handoff.verify_handoff(self.project, output, self.ref)["valid"])

    def test_concurrent_output_creation_never_overwrites_existing_bytes(self) -> None:
        self.reviewed()
        path = self.project / "packet.json"
        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [
                executor.submit(handoff.pack_handoff, self.project, self.ref, path)
                for _ in range(2)
            ]
        successes = sum(job.exception() is None for job in jobs)
        self.assertEqual(successes, 1)
        self.assertTrue(handoff.verify_handoff(self.project, path)["valid"])


class UpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "old"
        self.project.mkdir()
        with (
            patch.object(project, "METHOD_VERSION", "2.0.0"),
            patch.object(project, "GUIDE", project.BASE_GUIDE_2_0),
            patch.object(project, "DEFAULT_METHOD", BASE_METHOD_2_0),
        ):
            project.initialize(self.project)

    def apply(self, preview: dict) -> dict:
        return method_upgrade.apply_upgrade(
            self.project, preview["expected_revision"], preview["expected_digest"]
        )

    def test_old_base_custom_clauses_and_guide_preserved_repeat_is_explicit(self) -> None:
        context = project.project_context(self.project)
        custom = dict(context["method"])
        custom["WS00"] += " Custom domain clause."
        project.revise_method(self.project, 1, custom, "Custom policy")
        guide = self.project / ".counterfoil/METHOD.md"
        guide.write_text("Custom preface\n" + guide.read_text() + "\nCustom ending\n")
        before = guide.read_text()
        preview = method_upgrade.preview_upgrade(self.project)
        self.assertTrue(preview["ready"], preview)
        self.assertEqual(guide.read_text(), before)
        result = self.apply(preview)
        self.assertTrue(result["applied"])
        self.assertEqual(result["method_revision"], 3)
        self.assertIn("Custom domain clause.", result["method"]["WS00"])
        self.assertTrue(guide.read_text().startswith("Custom preface\n"))
        self.assertTrue(guide.read_text().endswith("\nCustom ending\n"))
        self.assertIn("Citing or discussing", guide.read_text())
        with self.assertRaises(ValueError):
            self.apply(preview)
        current = method_upgrade.preview_upgrade(self.project)
        self.assertTrue(current["already_current"])
        self.assertFalse(self.apply(current)["applied"])

    def test_unknown_old_base_and_modified_guide_are_conflicts(self) -> None:
        context = project.project_context(self.project)
        project.revise_method(
            self.project, 1, dict(context["method"], WS02="Unknown replacement"), "Custom"
        )
        preview = method_upgrade.preview_upgrade(self.project)
        self.assertFalse(preview["ready"])
        self.assertIn("WS02", preview["conflicts"][0])
        with self.assertRaises(ValueError):
            self.apply(preview)
        guide = self.project / ".counterfoil/METHOD.md"
        guide.write_text("Unknown guide")
        self.assertEqual(len(method_upgrade.preview_upgrade(self.project)["conflicts"]), 2)

    def test_multi_file_failure_rolls_back_original_exact_bytes(self) -> None:
        preview = method_upgrade.preview_upgrade(self.project)
        before = {name: (self.project / name).read_bytes() for name in preview["changes"]}
        original = method_upgrade._write_text
        calls = 0

        def fail_second(path: Path, text: str) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("Injected disk failure")
            original(path, text)

        with (
            patch.object(method_upgrade, "_write_text", side_effect=fail_second),
            self.assertRaises(OSError),
        ):
            self.apply(preview)
        self.assertEqual({name: (self.project / name).read_bytes() for name in before}, before)
        self.assertEqual(project.project_context(self.project)["method_revision"], 1)
        self.assertFalse((self.project / project.UPGRADE_PENDING).exists())

    def test_interrupted_rollback_blocks_readers_and_explicit_retry_recovers(self) -> None:
        preview = method_upgrade.preview_upgrade(self.project)
        original = method_upgrade._write_text
        calls = 0

        def fail_persistently(path: Path, text: str) -> None:
            nonlocal calls
            calls += 1
            if calls >= 2:
                raise OSError("Disk unavailable")
            original(path, text)

        with (
            patch.object(method_upgrade, "_write_text", side_effect=fail_persistently),
            self.assertRaises(OSError),
        ):
            self.apply(preview)
        self.assertTrue((self.project / project.UPGRADE_PENDING).exists())
        with self.assertRaisesRegex(ValueError, "Interrupted"):
            project.project_context(self.project)
        with self.assertRaises(ValueError):
            method_upgrade.apply_upgrade(self.project, 1, "a" * 64)
        self.assertTrue(self.apply(preview)["applied"])
        self.assertEqual(project.load_project(self.project)["method_version"], "2.1.0")

    def test_concurrent_reader_observes_only_coherent_upgrade(self) -> None:
        preview = method_upgrade.preview_upgrade(self.project)
        written, release, reading = threading.Event(), threading.Event(), threading.Event()
        original = method_upgrade._write_text

        def pause(path: Path, text: str) -> None:
            original(path, text)
            if path.name == "method.json":
                written.set()
                self.assertTrue(release.wait(5))

        def read() -> dict:
            reading.set()
            return project.project_context(self.project)

        with (
            patch.object(method_upgrade, "_write_text", side_effect=pause),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            upgrade = executor.submit(self.apply, preview)
            self.assertTrue(written.wait(5))
            reader = executor.submit(read)
            self.assertTrue(reading.wait(5))
            self.assertFalse(reader.done())
            release.set()
            upgraded, observed = upgrade.result(), reader.result()
        self.assertEqual(observed["method_digest"], upgraded["method_digest"])
        self.assertEqual(observed["method_revision"], 2)

    def test_readonly_clone_without_ignored_lock_file_and_new_adoption(self) -> None:
        (self.project / ".counterfoil/.project.lock").unlink()
        self.assertEqual(project.project_context(self.project)["method_revision"], 1)
        self.assertFalse((self.project / ".counterfoil/.project.lock").exists())
        new = self.root / "new"
        new.mkdir()
        self.assertEqual(project.initialize(new)["method_version"], "2.1.0")
        old = (self.project / ".counterfoil/METHOD.md").read_bytes()
        project.initialize(self.project)
        self.assertEqual((self.project / ".counterfoil/METHOD.md").read_bytes(), old)
        self.assertEqual(project.load_project(self.project)["method_version"], "2.0.0")


if __name__ == "__main__":
    unittest.main()
