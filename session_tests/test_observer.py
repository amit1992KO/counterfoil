"""Boundary and real-schema tests for the local evidence observer."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import observer


class ObserverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.write("documents/nested/records/placeholder.txt", "")
        self.write("team.json", '{"roles": []}')
        self.write("audit/events.jsonl", "")
        owners = self.write(
            "owners.json",
            json.dumps(
                {
                    "schema": "counterfoil-owners-v1",
                    "bindings": {"work": {"kind": "files", "path": "documents/nested/records"}},
                    "observation": {"roster": "team.json", "ledgers": ["audit/events.jsonl"]},
                }
            ),
        )
        from counterfoil_session.project import initialize

        initialize(self.project, owners=owners)

    def write(self, relative: str, body: str) -> Path:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        return path

    def log(self, rows: list[dict], provider: str = "claude") -> dict:
        path = self.root / (provider + ".jsonl")
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return {"provider": provider, "path": str(path)}

    def assistant(self, content: list[dict], uid: str = "message") -> dict:
        return {
            "type": "assistant",
            "uuid": uid,
            "timestamp": "2026-09-06T14:00:00Z",
            "sessionId": "session-a",
            "message": {"role": "assistant", "content": content},
        }

    def setup_record(self, extra: dict | None = None) -> Path:
        evidence = self.write(
            "documents/nested/records/baseline.md", "# Baseline\nObserved 5 objects.\n"
        )
        record = {
            "schema": "example-work-v1",
            "work_id": "case-meta",
            "revision": 2,
            "lane": "meta",
            "outcome": "Assess the changed account",
            "interpretation": "Read-only investigation",
            "registry_ref": "registry/CURRENT.md",
            "evidence": [
                {
                    "path": "documents/nested/records/baseline.md",
                    "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                }
            ],
            "claims": [
                {
                    "text": "The object count is now six.",
                    "kind": "observed",
                    "evidence_paths": ["documents/nested/records/baseline.md"],
                    "limits": "The baseline records five, not the current count.",
                }
            ],
            "open_questions": ["Did visibility or the world change?"],
            "next_action": "Read the object audit history",
        }
        record.update(extra or {})
        self.write(
            "documents/nested/records/progress.md",
            "# Progress\n## What changed\nCount rose from five to six in today's read.\n"
            "## Recall\nUsed wiki/patterns/counts.md.\n"
            "## Failed reads\nAudit endpoint unavailable.\n"
            "## Learnings\nCandidate: compare visibility before explaining changes.\n",
        )
        self.write("wiki/patterns/counts.md", "# Counts\nScope: paginated census.\n")
        return self.write(
            "documents/nested/records/progress.counterfoil.json", json.dumps(record, indent=2)
        )

    def test_empty_snapshot_has_six_honest_workstreams(self) -> None:
        result = observer.snapshot(self.project, [])
        self.assertEqual(result["scope"], "project")
        self.assertEqual(result["coverage"]["status"], "partial")
        self.assertEqual(result["coverage"]["label"], "legacy-capped")
        self.assertFalse(result["coverage"]["total_known"])
        self.assertEqual([w["id"] for w in result["workstreams"]], [w[0] for w in observer.WS])
        self.assertTrue(all(not w["items"] and w["gaps"] for w in result["workstreams"]))
        self.assertEqual(result["stats"]["events"], 0)

    def test_record_projections_preserve_attribution_and_source_lines(self) -> None:
        path = self.setup_record()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        result = observer.snapshot(self.project, [])
        streams = {w["id"]: w for w in result["workstreams"]}
        self.assertTrue(all(streams[k]["items"] for k in ("WS00", "WS01", "WS02", "WS04")))
        claim = next(i for i in streams["WS00"]["items"] if i["label"].startswith("Claim"))
        self.assertEqual(claim["evidence_basis"], "reported")
        self.assertEqual(claim["status"], "reported")
        source_line = path.read_text().splitlines()[claim["source"]["line"] - 1]
        self.assertIn("The object count", source_line)
        self.assertTrue(any(i["status"] == "hash matches" for i in streams["WS00"]["items"]))
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_stale_evidence_is_not_accepted(self) -> None:
        self.setup_record()
        self.write("documents/nested/records/baseline.md", "A later revision\n")
        result = observer.snapshot(self.project, [])
        self.assertTrue(
            any(i["status"] == "hash differs" for i in result["workstreams"][0]["items"])
        )

    def test_hidden_claude_and_nested_reasoning_never_exported(self) -> None:
        source = self.log(
            [
                self.assistant(
                    [
                        {"type": "thinking", "thinking": "PRIVATE_THOUGHT_1"},
                        {"type": "text", "text": "A visible explanation."},
                        {
                            "type": "tool_use",
                            "id": "call",
                            "name": "Read",
                            "input": {
                                "reasoning": "PRIVATE_THOUGHT_2",
                                "file_path": "documents/nested/records/baseline.md",
                            },
                        },
                    ]
                ),
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "call",
                                "content": json.dumps(
                                    {
                                        "reasoning": "PRIVATE_THOUGHT_3",
                                        "answer": "Visible result",
                                    }
                                ),
                            },
                        ],
                    },
                },
            ]
        )
        result = observer.snapshot(self.project, [source])
        serialized = json.dumps(result)
        for secret in ("PRIVATE_THOUGHT_1", "PRIVATE_THOUGHT_2", "PRIVATE_THOUGHT_3"):
            self.assertNotIn(secret, serialized)
        self.assertIn("Visible result", serialized)
        self.assertGreater(result["stats"]["hidden_blocks_omitted"], 0)

    def test_codex_session_and_exec_schemas_exclude_analysis(self) -> None:
        source = self.log(
            [
                {
                    "type": "response_item",
                    "payload": {"type": "reasoning", "summary": "HIDDEN_A"},
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "channel": "analysis",
                        "content": [{"type": "output_text", "text": "HIDDEN_B"}],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "name": "exec_command",
                        "call_id": "c1",
                        "arguments": '{"cmd":"cat documents/nested/records/baseline.md"}',
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "c1",
                        "output": "5 objects",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "name": "apply_patch",
                        "call_id": "c2",
                        "input": "public patch description",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {"id": "c3", "type": "reasoning", "text": "HIDDEN_C"},
                },
                {
                    "type": "item.started",
                    "item": {"id": "c4", "type": "command_execution", "command": "false"},
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "c4",
                        "type": "command_execution",
                        "command": "false",
                        "aggregated_output": "command failed",
                        "exit_code": 1,
                    },
                },
                {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}},
            ],
            "codex",
        )
        result = observer.snapshot(self.project, [source])
        serialized = json.dumps(result)
        for hidden in ("HIDDEN_A", "HIDDEN_B", "HIDDEN_C"):
            self.assertNotIn(hidden, serialized)
        self.assertTrue(any(e["status"] == "error" for e in result["events"]))
        self.assertEqual(sum(e["kind"] == "tool_call" for e in result["events"]), 3)
        self.assertIn("turn.completed", serialized)

    def test_malformed_partial_and_oversize_lines_are_bounded(self) -> None:
        source = self.log([self.assistant([{"type": "text", "text": "valid"}])])
        with Path(source["path"]).open("a") as stream:
            stream.write("not JSON\n" + "x" * 600 + "\n" + '{"partial":')
        with patch.object(observer, "MAX_LINE_BYTES", 500):
            result = observer.snapshot(self.project, [source])
        self.assertEqual(result["stats"]["malformed_lines"], 1)
        self.assertEqual(result["stats"]["partial_lines"], 1)
        self.assertEqual(result["stats"]["oversize_lines"], 1)
        self.assertEqual(len(result["events"]), 1)

    def test_secrets_are_redacted_before_excerpt_truncation(self) -> None:
        source = self.log(
            [
                self.assistant(
                    [
                        {
                            "type": "tool_use",
                            "id": "call",
                            "name": "Bash",
                            "input": {
                                "api_key": "structured-secret",
                                "command": (
                                    "API_KEY='command-secret' curl -H "
                                    "'Authorization: Bearer bearer-secret' "
                                    "https://user:password@example.invalid/"
                                    "?access_token=url-secret "
                                    "sk-proj-abcdefghijklmnopqrstuvwxyz "
                                    "<thinking>HIDDEN_TAG</thinking>"
                                ),
                            },
                        }
                    ]
                )
            ]
        )
        serialized = json.dumps(observer.snapshot(self.project, [source]))
        for secret in (
            "structured-secret",
            "command-secret",
            "bearer-secret",
            "url-secret",
            "abcdefghijklmnopqrstuvwxyz",
            "HIDDEN_TAG",
            "user:password",
        ):
            self.assertNotIn(secret, serialized)
        self.assertIn("REDACTED", serialized)

    def test_untrusted_evidence_paths_and_symlinks_are_not_read(self) -> None:
        outside = self.root / "private.md"
        outside.write_text("DO_NOT_EXPORT_THIS")
        linked = self.project / "documents/nested/records/link.md"
        linked.parent.mkdir(parents=True, exist_ok=True)
        linked.symlink_to(outside)
        self.setup_record(
            {
                "evidence": [
                    {"path": "../private.md", "sha256": "abc"},
                    {"path": str(outside), "sha256": "abc"},
                    {"path": "documents/nested/records/link.md", "sha256": "abc"},
                    {"path": ".env", "sha256": "abc"},
                ]
            }
        )
        result = observer.snapshot(self.project, [])
        self.assertNotIn("DO_NOT_EXPORT_THIS", json.dumps(result))
        self.assertTrue(any("Unsafe record evidence" in error for error in result["errors"]))
        self.assertNotIn(str(outside), [s["path"] for s in result["sources"]])

    def test_worker_link_requires_actual_agent_result_and_matching_native_path(self) -> None:
        self.write(
            "team.json",
            json.dumps(
                {
                    "roles": [
                        {
                            "name": "worker-a",
                            "lane": "meta",
                            "onboarded_skills": [],
                        }
                    ]
                }
            ),
        )
        native_home = self.root / "home"
        worker = "agent123"
        native = native_home / ".claude/projects" / observer._encoded(self.project)
        worker_path = native / "session-a/subagents" / ("agent-" + worker + ".jsonl")
        worker_path.parent.mkdir(parents=True)
        worker_path.write_text(
            json.dumps(
                self.assistant(
                    [
                        {"type": "thinking", "thinking": "WORKER_HIDDEN"},
                        {"type": "text", "text": "Worker read six objects"},
                    ],
                    "worker-message",
                )
            )
            + "\n"
        )
        source = self.log(
            [
                self.assistant(
                    [
                        {
                            "type": "tool_use",
                            "id": "spawn",
                            "name": "Agent",
                            "input": {"subagent_type": "worker-a"},
                        }
                    ]
                ),
                {
                    "type": "user",
                    "timestamp": "2026-09-06T14:01:00Z",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "spawn",
                                "content": "launched",
                            }
                        ],
                    },
                    "toolUseResult": {"agentId": worker, "outputFile": str(worker_path)},
                },
                {
                    "type": "user",
                    "timestamp": "2026-09-06T14:02:00Z",
                    "message": {
                        "role": "user",
                        "content": "<task-notification><task-id>agent123</task-id>"
                        "<status>completed</status></task-notification>",
                    },
                },
            ]
        )
        with patch.object(Path, "home", return_value=native_home):
            result = observer.snapshot(self.project, [source])
        self.assertEqual(result["stats"]["linked_workers"], 1)
        self.assertNotIn("WORKER_HIDDEN", json.dumps(result))
        worker_events = [e for e in result["events"] if e["worker"] == worker]
        self.assertTrue(worker_events)
        self.assertTrue(all(e["lane"] == "meta" for e in worker_events))
        lane = next(lane for lane in result["lanes"] if lane["id"] == "meta")
        self.assertEqual(lane["worker_status"], "completed notification observed")

    def test_native_output_symlink_only_follows_matching_worker_store(self) -> None:
        native_home = self.root / "home"
        native = native_home / ".claude/projects" / observer._encoded(self.project)
        target = native / "session-a/subagents/agent-worker1.jsonl"
        target.parent.mkdir(parents=True)
        target.write_text("{}\n")
        link = self.root / "worker1.output"
        link.symlink_to(target)
        with patch.object(Path, "home", return_value=native_home):
            reader = observer._Observer(self.project)
            self.assertEqual(reader.linked_path(str(link), "worker1"), target)
            self.assertIsNone(reader.linked_path(str(link), "other-worker"))
        link.unlink()
        private = self.root / "private.jsonl"
        private.write_text("{}\n")
        link.symlink_to(private)
        self.assertIsNone(observer._Observer(self.project).linked_path(str(link), "worker1"))

    def test_arbitrary_worker_output_path_refused(self) -> None:
        private = self.root / "worker.output"
        private.write_text(
            json.dumps(self.assistant([{"type": "text", "text": "PRIVATE_FILE"}]))
        )
        source = self.log(
            [
                self.assistant(
                    [{"type": "tool_use", "id": "spawn", "name": "Agent", "input": {}}]
                ),
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "spawn",
                                "content": "launched",
                            },
                        ],
                    },
                    "toolUseResult": {"agentId": "worker", "outputFile": str(private)},
                },
            ]
        )
        result = observer.snapshot(self.project, [source])
        self.assertNotIn("PRIVATE_FILE", json.dumps(result))
        self.assertEqual(result["stats"]["linked_workers"], 0)
        self.assertTrue(any("Unsafe linked worker" in e for e in result["errors"]))

    def test_refresh_and_duplicate_sources_keep_stable_event_ids(self) -> None:
        row = self.assistant([{"type": "text", "text": "stable"}])
        source = self.log([row, row])
        first = observer.snapshot(self.project, [source, source])
        second = observer.snapshot(self.project, [source])
        self.assertEqual(len(first["events"]), 1)
        self.assertEqual(first["events"], second["events"])

    def test_source_hash_tracks_bytes_even_with_same_size_and_mtime(self) -> None:
        source = self.log([self.assistant([{"type": "text", "text": "before"}])])
        path = Path(source["path"])
        stamp = path.stat()
        first = observer.snapshot(self.project, [source])
        path.write_text(path.read_text().replace("before", "after!"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        second = observer.snapshot(self.project, [source])
        self.assertEqual(first["sources"][0]["bytes"], second["sources"][0]["bytes"])
        self.assertEqual(first["sources"][0]["mtime"], second["sources"][0]["mtime"])
        self.assertNotEqual(
            next(s["sha256"] for s in first["sources"] if s["path"] == str(path)),
            next(s["sha256"] for s in second["sources"] if s["path"] == str(path)),
        )
        self.assertEqual(
            next(s["hash_scope"] for s in second["sources"] if s["path"] == str(path)),
            "full captured file",
        )

    def test_chronology_handles_whole_and_fractional_seconds(self) -> None:
        whole = self.assistant([{"type": "text", "text": "whole second"}], "whole")
        fraction = self.assistant([{"type": "text", "text": "half second"}], "half")
        fraction["timestamp"] = "2026-09-06T14:00:00.5Z"
        source = self.log([fraction, whole])
        result = observer.snapshot(self.project, [source])
        self.assertEqual(
            [e["detail"] for e in result["events"]], ["whole second", "half second"]
        )

    def test_malformed_optional_project_arrays_do_not_break_snapshot(self) -> None:
        self.setup_record({"claims": {}, "evidence": None, "open_questions": 3})
        self.write("team.json", "[]")
        result = observer.snapshot(self.project, [])
        self.assertEqual(len(result["workstreams"]), 6)
        self.assertTrue(any("roster must be" in error for error in result["errors"]))

    def test_explicit_event_cap_reports_omissions(self) -> None:
        source = self.log(
            [self.assistant([{"type": "text", "text": str(i)}], str(i)) for i in range(5)]
        )
        with patch.object(observer, "MAX_EVENTS", 2):
            result = observer.snapshot(self.project, [source])
        self.assertEqual(result["stats"]["events_omitted"], 3)
        self.assertEqual(len(result["events"]), 2)

    def test_ledger_review_is_reported_and_filtered_to_observed_session(self) -> None:
        self.write(
            "audit/events.jsonl",
            "\n".join(
                json.dumps(row)
                for row in [
                    {
                        "session_id": "other",
                        "lane": "meta",
                        "event": "signed-off",
                        "verdict": "accepted",
                        "contract": "not-this-session",
                        "ts": "2026-09-06T14:00:00Z",
                    },
                    {
                        "session_id": "session-a",
                        "lane": "meta",
                        "event": "signed-off",
                        "verdict": "accepted-with-gaps",
                        "contract": "current",
                        "ts": "2026-09-06T14:01:00Z",
                        "verified": (
                            "A reviewer reports a repeated count; one surface unavailable."
                        ),
                    },
                ]
            )
            + "\n",
        )
        source = self.log([self.assistant([{"type": "text", "text": "Visible"}])])
        result = observer.snapshot(self.project, [source])
        self.assertNotIn("not-this-session", json.dumps(result))
        review = next(e for e in result["events"] if e["kind"] == "contract")
        self.assertEqual(review["evidence_basis"], "reported")
        self.assertEqual(review["status"], "accepted-with-gaps")

    def test_discover_sources_matches_project_without_reading_other_transcripts(self) -> None:
        native_home = self.root / "home"
        claude = native_home / ".claude/projects" / observer._encoded(self.project)
        claude.mkdir(parents=True)
        (claude / "session.jsonl").write_text("{}\n")
        codex = native_home / ".codex/sessions/2026/09/06"
        codex.mkdir(parents=True)
        for name, cwd in (("match", self.project), ("other", self.root)):
            (codex / f"rollout-{name}.jsonl").write_text(
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {"cwd": str(cwd)},
                    }
                )
                + "\nDO_NOT_READ_TRANSCRIPT_BODY\n"
            )
        with (
            patch.object(Path, "home", return_value=native_home),
            patch.dict(os.environ, {"CODEX_HOME": str(native_home / ".codex")}),
        ):
            result = observer.discover_sources(self.project)
        self.assertEqual(len(result), 2)
        self.assertEqual({s["provider"] for s in result}, {"claude", "codex"})
        self.assertFalse(any("other" in s["path"] for s in result))

    def test_discovery_honors_native_codex_home(self) -> None:
        native_home = self.root / "custom-codex"
        path = native_home / "sessions/2026/09/06/rollout-native.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"type": "session_meta", "payload": {"cwd": str(self.project)}}) + "\n"
        )
        with patch.dict(os.environ, {"CODEX_HOME": str(native_home)}):
            sources = observer.discover_sources(self.project)
        self.assertIn(str(path), [source["path"] for source in sources])

    def test_discovery_resolves_relative_codex_home_from_project(self) -> None:
        path = self.project / "custom-codex/sessions/2026/09/06/rollout-relative.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"type": "session_meta", "payload": {"cwd": str(self.project)}}) + "\n"
        )
        self.assertNotEqual(Path.cwd(), self.project)
        with patch.dict(os.environ, {"CODEX_HOME": "custom-codex"}):
            sources = observer.discover_sources(self.project)
        self.assertIn(str(path), [source["path"] for source in sources])

    def test_content_list_excludes_analysis_and_nested_json_reasoning(self) -> None:
        visible = observer._visible_content(
            [
                {"type": "text", "channel": "analysis", "text": "HIDDEN_CHANNEL"},
                {
                    "type": "text",
                    "text": json.dumps({"reasoning": "HIDDEN_JSON", "answer": "public"}),
                },
            ]
        )
        self.assertNotIn("HIDDEN_CHANNEL", visible)
        self.assertNotIn("HIDDEN_JSON", visible)
        self.assertIn("public", visible)
        nested = observer._visible_content(
            json.dumps(
                [
                    {
                        "type": "text",
                        "text": json.dumps({"reasoning": "HIDDEN_NESTED", "answer": "public"}),
                    }
                ]
            )
        )
        self.assertNotIn("HIDDEN_NESTED", nested)
        self.assertIn("public", nested)

    def test_business_channel_arrays_and_type_objects_are_preserved(self) -> None:
        business = {
            "channel": ["paid_search", "paid_social"],
            "type": {"object": "object_report"},
            "reasoning": "HIDDEN_BUSINESS_ENVELOPE",
            "value": 42,
        }
        wrapped = json.dumps(business)
        source = self.log(
            [
                self.assistant(
                    [
                        {
                            "type": "tool_use",
                            "id": "report",
                            "name": "Report",
                            "input": {"query": wrapped},
                        },
                        {
                            "type": "text",
                            "channel": ["business"],
                            "text": "Visible business note",
                        },
                        {"type": {"unknown": "provider block"}, "text": "Unknown block"},
                        {"type": "text", "channel": "analysis", "text": "HIDDEN_ANALYSIS"},
                    ]
                ),
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "report",
                                "content": [
                                    {"type": "text", "channel": ["business"], "text": wrapped}
                                ],
                            }
                        ],
                    },
                },
            ]
        )
        result = observer.snapshot(self.project, [source])
        serialized = json.dumps(result)
        self.assertNotIn("HIDDEN_BUSINESS_ENVELOPE", serialized)
        self.assertNotIn("HIDDEN_ANALYSIS", serialized)
        self.assertIn("Visible business note", serialized)
        call = next(event for event in result["events"] if event["kind"] == "tool_call")
        self.assertIn("paid_search", call["detail"])
        self.assertIn("object_report", call["detail"])
        self.assertIn("42", call["detail"])
        for value in (business, wrapped, json.dumps([{"type": "text", "text": wrapped}])):
            visible = observer._visible_content(value)
            self.assertIn("paid_social", visible)
            self.assertIn("object_report", visible)
            self.assertNotIn("HIDDEN_BUSINESS_ENVELOPE", visible)

    def test_separate_native_logs_have_distinct_main_worker_identity(self) -> None:
        first = self.log([self.assistant([{"type": "text", "text": "first"}])])
        second_path = self.root / "another.jsonl"
        second_path.write_text(Path(first["path"]).read_text())
        result = observer.snapshot(
            self.project, [first, {"provider": "claude", "path": str(second_path)}]
        )
        self.assertEqual(len({event["worker"] for event in result["events"]}), 2)

    def test_record_cap_keeps_work_root_then_newest_and_names_the_unread(self) -> None:
        base = 1_700_000_000
        priority = []
        for index in range(3):
            path = self.write(
                f"documents/nested/records/work-{index}.json",
                json.dumps({"title": f"Old work {index}", "lane": "alpha"}),
            )
            os.utime(path, (base, base))  # oldest of all, but under the work root
            priority.append(path)
        extra = []
        for index in range(observer.RECORD_CAP - 1):
            path = self.write(
                f"extra/record-{index:03d}.json",
                json.dumps({"title": f"Extra {index}", "lane": "beta"}),
            )
            os.utime(path, (base + 10 + index, base + 10 + index))
            extra.append(path)
        run = observer._Observer(self.project)
        run.records(priority + extra, priority=("documents/nested/records",))
        capped = [x for x in run.limits if x.startswith("Record observation capped")]
        self.assertEqual(len(capped), 1)
        self.assertIn(
            f"capped at {observer.RECORD_CAP} of {observer.RECORD_CAP + 2}", capped[0]
        )
        self.assertIn("2 unread", capped[0])
        self.assertIn("extra/record-000.json", capped[0])
        self.assertIn("extra/record-001.json", capped[0])
        self.assertNotIn("documents/nested/records", capped[0])
        read = {ref["path"] for lane in run.lanes.values() for ref in lane["source_refs"]}
        self.assertTrue(all(str(p) in read for p in priority))
        self.assertNotIn(str(extra[0]), read)
        self.assertIn(str(extra[-1]), read)

    def test_non_sidecar_json_is_data_and_a_broken_sidecar_is_an_error(self) -> None:
        self.write("documents/nested/records/register.json", json.dumps([{"value": 1}]))
        self.write("documents/nested/records/broken.counterfoil.json", json.dumps({"foo": 1}))
        result = observer.snapshot(self.project, [])
        unsupported = [e for e in result["errors"] if "Unsupported work record" in e]
        self.assertEqual(len(unsupported), 1)
        self.assertIn("broken.counterfoil.json", unsupported[0])
        self.assertNotIn("register.json", unsupported[0])
        skipped = [x for x in result["limits"] if x.startswith("Record observation skipped")]
        self.assertEqual(len(skipped), 1)
        self.assertIn("documents/nested/records/register.json", skipped[0])

    def test_ledger_rows_identify_the_contract_by_contract_or_legacy_id(self) -> None:
        rows = [
            {
                "ts": "2026-08-20T14:10:00Z",
                "event": "dispatched",
                "id": "legacy-1",
                "lane": "a",
            },
            {
                "ts": "2026-09-17T18:54:15Z",
                "event": "dispatched",
                "contract": "new-1",
                "lane": "a",
            },
            {"ts": "2026-09-17T18:55:00Z", "event": "dispatched", "lane": "a"},
        ]
        self.write("audit/events.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        result = observer.snapshot(self.project, [])
        unsupported = [e for e in result["errors"] if "Unsupported ledger event" in e]
        self.assertEqual(len(unsupported), 1)
        self.assertTrue(unsupported[0].endswith(":3"))
        labels = [event["label"] for event in result["events"]]
        self.assertIn("legacy-1 · dispatched", labels)
        self.assertIn("new-1 · dispatched", labels)

    def test_ledger_row_about_several_contracts_is_one_labelled_event(self) -> None:
        rows = [
            {
                "ts": "2026-09-15T11:37:09Z",
                "event": "note",
                "contracts": ["c-1", "c-2", "c-3"],
                "lane": "a",
            },
            {"ts": "2026-09-15T11:38:00Z", "event": "note", "contracts": [], "lane": "a"},
            {"ts": "2026-09-15T11:39:00Z", "event": "note", "contracts": ["", 1], "lane": "a"},
        ]
        self.write("audit/events.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        result = observer.snapshot(self.project, [])
        unsupported = [e for e in result["errors"] if "Unsupported ledger event" in e]
        self.assertEqual(sorted(e[-2:] for e in unsupported), [":2", ":3"])
        labels = [event["label"] for event in result["events"]]
        self.assertIn("c-1, c-2, c-3 · note", labels)

    def test_ledger_contract_source_is_read_from_the_latest_row(self) -> None:
        self.write("contracts/archive/c1.md", "# Contract c1, archived\n")
        rows = [
            {
                "ts": "2026-09-17T18:54:15Z",
                "event": "dispatched",
                "contract": "c1",
                "lane": "a",
                "source": "contracts/active/c1.md",
            },
            {
                "ts": "2026-09-17T19:23:11Z",
                "event": "signed-off",
                "contract": "c1",
                "lane": "a",
                "source": "contracts/archive/c1.md",
                "verdict": "accepted",
            },
            {
                "ts": "2026-09-17T19:30:00Z",
                "event": "dispatched",
                "contract": "c2",
                "lane": "a",
                "source": "contracts/active/c2.md",
            },
        ]
        self.write("audit/events.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        result = observer.snapshot(self.project, [])
        unavailable = [e for e in result["errors"] if "Document unavailable" in e]
        self.assertEqual(len(unavailable), 1)
        self.assertIn("contracts/active/c2.md", unavailable[0])
        lane = next(x for x in result["lanes"] if x["id"] == "a")
        refs = [ref["path"] for ref in lane["source_refs"]]
        self.assertTrue(any(r.endswith("contracts/archive/c1.md") for r in refs))
        self.assertFalse(any(r.endswith("contracts/active/c1.md") for r in refs))


class StatusPrintTests(unittest.TestCase):
    def test_status_names_the_overflow_and_the_record_limits(self) -> None:
        import contextlib
        import io

        from counterfoil_session import cli

        state = {
            "session": {"method_revision": 1, "project": "/p"},
            "lanes": [],
            "workstreams": [],
            "errors": [f"issue {i}" for i in range(11)],
            "limits": [
                "Primitive rows are attributed database assertions, not validated world facts.",
                "Record observation capped at 80 of 90 files; 10 unread (work root kept): a, b",
                "Record observation skipped 2 JSON file(s) as data (valid JSON): c, d",
            ],
        }
        inspector = type("Stub", (), {"state": lambda self: state})
        with (
            patch("counterfoil_session.app.Inspector", lambda store, sid: inspector()),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            cli.print_status(None, "s1")
        lines = out.getvalue().splitlines()
        issues = [line for line in lines if "observation issue" in line]
        self.assertEqual(len(issues), 9)
        self.assertEqual(issues[-1], "  observation issue: … and 3 more; see 'inspect'")
        limits = [line for line in lines if "observation limit" in line]
        self.assertEqual(len(limits), 2)
        self.assertTrue(all("Record observation" in line for line in limits))
        self.assertFalse(any("Primitive rows" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
