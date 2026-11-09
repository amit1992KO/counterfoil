"""Strict, no-write project-local Astra setup previews."""

from __future__ import annotations

import concurrent.futures
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from astra_session import setup
from astra_session.context_budget import measure_launch_context
from astra_session.project import (
    BRIDGE,
    LEGACY_BRIDGE,
    initialize,
    load_project,
    project_context,
    validate_bridges,
)
from astra_session.setup import (
    SETUP_END,
    SETUP_START,
    deterministic_setup_proposal,
    preview_setup,
    validate_setup_proposal,
)


class SetupTestCase(unittest.TestCase):
    """Real adopted projects keep validation and preview boundaries observable."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.project = Path(self.temporary.name) / "project"
        self.project.mkdir()
        (self.project / "evidence.md").write_text("Bounded local evidence.\n")
        self.manifest = initialize(self.project)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def proposal(self) -> dict:
        return {
            "schema": "astra-setup-proposal-v1",
            "project_id": self.manifest["project_id"],
            "cards": {
                "AGENTS.md": "Local agent orientation.",
                "CLAUDE.md": "Local Claude orientation.",
                "GEMINI.md": "Local Gemini orientation.",
            },
            "setup_guide": "Review this local setup before an external action.",
            "sources": ["evidence.md"],
            "owner_recommendations": [
                {"owner": "project operator", "recommendation": "Review this preview."}
            ],
            "limits": ["This proposal does not authorize any external action."],
        }


class SetupProposalTests(SetupTestCase):
    """The production break caught here is accepting model text outside its schema."""

    def test_rejects_missing_and_extra_schema_fields(self) -> None:
        missing = self.proposal()
        del missing["cards"]
        extra = self.proposal() | {"command": "git reset --hard"}

        with self.assertRaisesRegex(ValueError, "fields"):
            validate_setup_proposal(self.project, missing)
        with self.assertRaisesRegex(ValueError, "fields|command"):
            validate_setup_proposal(self.project, extra)

    def test_rejects_a_proposal_for_another_project(self) -> None:
        value = self.proposal()
        value["project_id"] = "00000000-0000-0000-0000-000000000000"

        with self.assertRaisesRegex(ValueError, "project identity"):
            validate_setup_proposal(self.project, value)

    def test_rejects_over_limit_sources_and_owner_recommendations(self) -> None:
        sources = self.proposal()
        sources["sources"] = ["evidence.md"] * 33
        owners = self.proposal()
        owners["owner_recommendations"] = [{"owner": "owner", "recommendation": "review"}] * 17

        with self.assertRaisesRegex(ValueError, "32"):
            validate_setup_proposal(self.project, sources)
        with self.assertRaisesRegex(ValueError, "16"):
            validate_setup_proposal(self.project, owners)

    def test_rejects_absolute_parent_secret_and_symlink_sources(self) -> None:
        outside = Path(self.temporary.name) / "outside.md"
        outside.write_text("outside\n")
        linked = self.project / "linked.md"
        linked.symlink_to(outside)

        for source in ("/tmp/outside.md", "../outside.md", ".env", "linked.md"):
            value = self.proposal()
            value["sources"] = [source]
            with (
                self.subTest(source=source),
                self.assertRaisesRegex(ValueError, "path|Path|Secret|Symlink"),
            ):
                validate_setup_proposal(self.project, value)

    def test_rejects_oversized_text_and_commands_embedded_in_nested_fields(self) -> None:
        oversized = self.proposal()
        oversized["cards"]["AGENTS.md"] = "x" * 16_001
        command = self.proposal()
        command["owner_recommendations"][0]["command"] = "rm -rf /"

        with self.assertRaisesRegex(ValueError, "exceeds"):
            validate_setup_proposal(self.project, oversized)
        with self.assertRaisesRegex(ValueError, "fields|command"):
            validate_setup_proposal(self.project, command)

    def test_rejects_markers_embedded_in_a_managed_body(self) -> None:
        value = self.proposal()
        value["cards"]["AGENTS.md"] = f"orientation\n{SETUP_START}"

        with self.assertRaisesRegex(ValueError, "marker"):
            validate_setup_proposal(self.project, value)

    def test_accepts_a_valid_deterministic_provider_off_proposal(self) -> None:
        context = project_context(self.project)
        budget = measure_launch_context(
            {
                "id": "session-1",
                "project": str(self.project),
                "project_id": self.manifest["project_id"],
                "method_revision": context["method_revision"],
                "method_digest": context["method_digest"],
            },
            "Astra prompt",
            {
                "project": str(self.project),
                "project_id": self.manifest["project_id"],
                "method_revision": context["method_revision"],
                "method_digest": context["method_digest"],
                "manifest": self.manifest,
                "sources": [],
            },
        )

        proposal = deterministic_setup_proposal(self.project, budget)

        self.assertEqual(validate_setup_proposal(self.project, proposal), proposal)
        self.assertIn("capability availability is unknown", proposal["limits"])
        self.assertIn("whole-repository coverage is unknown", proposal["limits"])


class SetupPreviewTests(SetupTestCase):
    """The production breaks caught here mutate or mis-pin a no-write preview."""

    def test_preview_creates_one_managed_block_without_writing(self) -> None:
        proposal = self.proposal()
        before = {path: path.read_bytes() for path in self.project.rglob("*") if path.is_file()}

        plan = preview_setup(self.project, proposal)

        self.assertTrue(plan["ready"])
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        changes = {change["path"]: change for change in plan["targets"]}
        agents = changes["AGENTS.md"]
        self.assertEqual(agents["action"], "replace")
        self.assertIn(SETUP_START, agents["after"])
        self.assertIn(SETUP_END, agents["after"])
        self.assertEqual(agents["before_sha256"], _sha256(before[self.project / "AGENTS.md"]))
        self.assertEqual(agents["after_sha256"], _sha256(agents["after"].encode()))
        self.assertEqual(changes[".astra/SETUP.md"]["action"], "create")

    def test_preview_replaces_exactly_one_block_and_preserves_lf_and_crlf_outside_bytes(
        self,
    ) -> None:
        agents = self.project / "AGENTS.md"
        agents.write_bytes(
            b"before\r\n"
            + SETUP_START.encode()
            + b"\r\nold\r\n"
            + SETUP_END.encode()
            + b"\r\nafter\r\n"
        )
        claude = self.project / "CLAUDE.md"
        claude.write_bytes(
            b"before\n" + SETUP_START.encode() + b"\nold\n" + SETUP_END.encode() + b"\nafter\n"
        )

        plan = preview_setup(self.project, self.proposal())
        targets = {item["path"]: item for item in plan["targets"]}

        self.assertTrue(targets["AGENTS.md"]["after"].encode().startswith(b"before\r\n"))
        self.assertTrue(targets["AGENTS.md"]["after"].encode().endswith(b"\r\nafter\r\n"))
        self.assertNotIn(b"\n", targets["AGENTS.md"]["after"].encode().replace(b"\r\n", b""))
        self.assertTrue(targets["CLAUDE.md"]["after"].encode().startswith(b"before\n"))
        self.assertTrue(targets["CLAUDE.md"]["after"].encode().endswith(b"\nafter\n"))

    def test_preview_normalizes_multiline_managed_bodies_to_a_crlf_target(self) -> None:
        agents = self.project / "AGENTS.md"
        agents.write_bytes(
            b"before\r\n"
            + SETUP_START.encode()
            + b"\r\nold\r\n"
            + SETUP_END.encode()
            + b"\r\nafter\r\n"
        )
        proposal = self.proposal()
        proposal["cards"]["AGENTS.md"] = "first line\nsecond line\nthird line"

        plan = preview_setup(self.project, proposal)

        after = next(
            item["after"].encode() for item in plan["targets"] if item["path"] == "AGENTS.md"
        )
        self.assertTrue(after.startswith(b"before\r\n"))
        self.assertTrue(after.endswith(b"\r\nafter\r\n"))
        self.assertNotIn(b"\n", after.replace(b"\r\n", b""))

    def test_preview_reports_noop_hashes_source_pins_and_canonical_digest(self) -> None:
        first = preview_setup(self.project, self.proposal())
        proposal = self.proposal()
        for target in first["targets"]:
            (self.project / target["path"]).parent.mkdir(parents=True, exist_ok=True)
            (self.project / target["path"]).write_text(target["after"])

        plan = preview_setup(self.project, proposal)

        self.assertTrue(plan["ready"])
        self.assertTrue(all(item["action"] == "no-op" for item in plan["targets"]))
        self.assertEqual(
            plan["sources"],
            [
                {
                    "path": "evidence.md",
                    "sha256": _sha256(b"Bounded local evidence.\n"),
                    "bytes": 24,
                }
            ],
        )
        self.assertEqual(plan["project_id"], load_project(self.project)["project_id"])
        self.assertEqual(
            plan["manifest_sha256"],
            _sha256((self.project / ".astra/project.json").read_bytes()),
        )
        self.assertEqual(
            plan["method"]["revision"], project_context(self.project)["method_revision"]
        )
        self.assertEqual(plan["plan_digest"], _plan_digest(plan))

    def test_preview_refuses_invalid_managed_targets_without_writing(self) -> None:
        for contents in (
            SETUP_START + "\nonly start\n",
            SETUP_START + "\na\n" + SETUP_END + "\n" + SETUP_START + "\nb\n" + SETUP_END,
        ):
            agents = self.project / "AGENTS.md"
            agents.write_text(contents)
            before = agents.read_bytes()
            plan = preview_setup(self.project, self.proposal())
            self.assertFalse(plan["ready"])
            self.assertTrue(plan["conflicts"])
            self.assertEqual(agents.read_bytes(), before)

    def test_preview_refuses_symlink_non_utf8_oversized_and_unmanaged_setup_files(self) -> None:
        outside = Path(self.temporary.name) / "outside"
        outside.write_text("do not touch")
        agents = self.project / "AGENTS.md"
        agents.unlink()
        agents.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            preview_setup(self.project, self.proposal())
        agents.unlink()
        agents.write_bytes(b"\xff")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            preview_setup(self.project, self.proposal())
        agents.write_bytes(b"x" * 300_001)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            preview_setup(self.project, self.proposal())
        agents.write_text("restored\n")
        setup = self.project / ".astra/SETUP.md"
        setup.write_text("unmanaged local configuration\n")
        with self.assertRaisesRegex(ValueError, "Unmanaged"):
            preview_setup(self.project, self.proposal())

    def test_owner_recommendations_never_become_manifest_changes(self) -> None:
        before = (self.project / ".astra/project.json").read_bytes()
        proposal = self.proposal()
        proposal["owner_recommendations"] = [
            {"owner": "new owner", "recommendation": "This remains a recommendation."}
        ]

        plan = preview_setup(self.project, proposal)

        self.assertEqual((self.project / ".astra/project.json").read_bytes(), before)
        self.assertEqual(
            {target["path"] for target in plan["targets"]},
            {"AGENTS.md", "CLAUDE.md", "GEMINI.md", ".astra/SETUP.md"},
        )
        self.assertEqual(plan["owner_recommendations"], proposal["owner_recommendations"])

    def test_preview_omits_the_optional_setup_guide_target(self) -> None:
        proposal = self.proposal()
        del proposal["setup_guide"]

        plan = preview_setup(self.project, proposal)

        self.assertTrue(plan["ready"])
        self.assertEqual(
            {target["path"] for target in plan["targets"]},
            {"AGENTS.md", "CLAUDE.md", "GEMINI.md"},
        )


def _sha256(value: bytes) -> str:
    import hashlib

    return hashlib.sha256(value).hexdigest()


class SetupApplyTests(SetupTestCase):
    """Catch partial policy exposure, stale pins and unsafe recovery overwrites."""

    def apply(self, plan: dict) -> dict:
        self.assertTrue(callable(getattr(setup, "apply_setup", None)), "apply service missing")
        return setup.apply_setup(self.project, plan, plan["plan_digest"])

    def snapshot(self) -> dict:
        return {
            str(p.relative_to(self.project)): p.read_bytes()
            for p in self.project.rglob("*")
            if p.is_file()
        }

    def test_apply_consumes_exact_bytes_preserves_crlf_modes_and_bridges(self) -> None:
        path = self.project / "AGENTS.md"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        path.chmod(0o640)
        plan = preview_setup(self.project, self.proposal())
        result = self.apply(plan)
        self.assertTrue(result["applied"])
        for row in plan["targets"]:
            self.assertEqual((self.project / row["path"]).read_bytes(), row["after"].encode())
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertNotIn(b"\n", path.read_bytes().replace(b"\r\n", b""))
        self.assertEqual(load_project(self.project)["project_id"], self.manifest["project_id"])
        self.assertFalse((self.project / ".astra/state/.setup-apply.json").exists())

    def test_setup_preserves_all_root_card_surroundings_with_either_bridge(self) -> None:
        for routed in (False, True):
            with self.subTest(routed=routed):
                for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                    path = self.project / name
                    original = path.read_text()
                    original = original.replace(BRIDGE, LEGACY_BRIDGE)
                    if routed:
                        original = original.replace(LEGACY_BRIDGE, BRIDGE)
                    path.write_text(f"PREFIX {name}\n" + original + f"SUFFIX {name}\n")
                validate_bridges(self.project.resolve())
                plan = preview_setup(self.project, self.proposal())
                self.apply(plan)
                for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                    data = (self.project / name).read_text()
                    self.assertTrue(data.startswith(f"PREFIX {name}\n"))
                    self.assertIn(f"SUFFIX {name}\n", data)
                    self.assertEqual(data.count("<!-- ASTRA PROJECT START -->"), 1)
                validate_bridges(self.project.resolve())

    def test_every_changed_pin_refuses_before_target_writes(self) -> None:
        for name in (
            "AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            "evidence.md",
            ".astra/project.json",
            ".astra/method.json",
            ".astra/METHOD.md",
        ):
            with self.subTest(name=name):
                plan = preview_setup(self.project, self.proposal())
                path = self.project / name
                original = path.read_bytes()
                path.write_bytes(original + b" \n")
                before = self.snapshot()
                try:
                    with self.assertRaises((ValueError, RuntimeError)):
                        self.apply(plan)
                    self.assertEqual(self.snapshot(), before)
                finally:
                    path.write_bytes(original)

    def test_wrong_digest_project_and_rehashed_unsafe_plan_refuse(self) -> None:
        self.assertTrue(callable(getattr(setup, "apply_setup", None)), "apply service missing")
        plan = preview_setup(self.project, self.proposal())
        before = self.snapshot()
        with self.assertRaises(ValueError):
            setup.apply_setup(self.project, plan, "0" * 64)
        for mutation in ("project", "identity", "outside", "bridge", "size", "duplicate"):
            bad = copy.deepcopy(plan)
            if mutation == "project":
                bad["project"] = str(self.project.parent)
            elif mutation == "identity":
                bad["project_id"] = "00000000-0000-0000-0000-000000000000"
            elif mutation == "outside":
                bad["targets"][0]["path"] = "../outside.md"
            elif mutation == "duplicate":
                bad["targets"].append(bad["targets"][0])
            else:
                bad["targets"][0]["after"] = "x" * (300001 if mutation == "size" else 1)
                bad["targets"][0]["after_sha256"] = _sha256(bad["targets"][0]["after"].encode())
            bad["plan_digest"] = _plan_digest(bad)
            with self.subTest(mutation=mutation), self.assertRaises((ValueError, RuntimeError)):
                self.apply(bad)
        self.assertEqual(self.snapshot(), before)

    def test_concurrent_apply_has_one_winner(self) -> None:
        self.assertTrue(callable(getattr(setup, "apply_setup", None)), "apply service missing")
        plan = preview_setup(self.project, self.proposal())

        def attempt(_: int) -> bool:
            try:
                return setup.apply_setup(self.project, plan, plan["plan_digest"])["applied"]
            except (ValueError, RuntimeError):
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(attempt, range(4))).count(True), 1)

    def test_noop_plan_does_not_report_a_write(self) -> None:
        self.apply(preview_setup(self.project, self.proposal()))
        plan = preview_setup(self.project, self.proposal())
        before = self.snapshot()
        self.assertFalse(self.apply(plan)["applied"])
        self.assertEqual(self.snapshot(), before)

    def test_maximum_proposal_body_survives_crlf_expansion(self) -> None:
        path = self.project / "AGENTS.md"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        proposal = self.proposal()
        proposal["cards"]["AGENTS.md"] = "x" * 15000 + "\n" * 1000
        plan = preview_setup(self.project, proposal)
        try:
            result = self.apply(plan)
        except ValueError as exc:
            self.fail(f"Valid preview body must survive CRLF encoding: {exc}")
        self.assertTrue(result["applied"])
        self.assertEqual(path.read_bytes(), plan["targets"][0]["after"].encode())

    def test_process_concurrency_and_abrupt_crash_recovery(self) -> None:
        plan = preview_setup(self.project, self.proposal())
        plan_file = Path(self.temporary.name) / "plan.json"
        plan_file.write_text(json.dumps(plan))
        script = (
            "import json,sys; from pathlib import Path; "
            "from astra_session.setup import apply_setup; "
            "p=json.loads(Path(sys.argv[2]).read_text()); "
            "apply_setup(Path(sys.argv[1]), p, p['plan_digest'])"
        )
        argv = [sys.executable, "-c", script, str(self.project), str(plan_file)]
        before = self.snapshot()
        processes = [
            subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(3)
        ]
        for process in processes:
            process.communicate(timeout=10)
        self.assertEqual([p.returncode for p in processes].count(0), 1)
        for name, data in before.items():
            (self.project / name).write_bytes(data)
        (self.project / ".astra/SETUP.md").unlink()
        # A real os._exit bypasses exception handlers after the newly-created target.
        crash = (
            "import json,os,sys; from pathlib import Path; from astra_session import setup\n"
            "original=setup._write_text\n"
            "def fail(path,text):\n"
            " original(path,text)\n"
            " if path.name=='SETUP.md': os._exit(19)\n"
            "setup._write_text=fail\n"
            "p=json.loads(Path(sys.argv[2]).read_text())\n"
            "setup.apply_setup(Path(sys.argv[1]),p,p['plan_digest'])\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", crash, str(self.project), str(plan_file)],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 19, result.stderr)
        with self.assertRaisesRegex(ValueError, "setup"):
            load_project(self.project)
        self.assertTrue((self.project / ".astra/SETUP.md").exists())
        different = copy.deepcopy(plan)
        different["limits"].append("different reviewed plan")
        different["plan_digest"] = _plan_digest(different)
        snapshot = self.snapshot()
        with self.assertRaises(ValueError):
            self.apply(different)
        self.assertEqual(self.snapshot(), snapshot)
        self.assertTrue(self.apply(plan)["applied"])

    def test_journal_sync_failure_blocks_loading_and_same_plan_recovers(self) -> None:
        plan = preview_setup(self.project, self.proposal())
        before = self.snapshot()
        with patch.object(setup, "_sync_directory", side_effect=OSError("sync failed")):
            with self.assertRaisesRegex(OSError, "sync failed"):
                self.apply(plan)
        for name, data in before.items():
            self.assertEqual((self.project / name).read_bytes(), data)
        with self.assertRaisesRegex(ValueError, "setup"):
            load_project(self.project)
        self.assertTrue(self.apply(plan)["applied"])

    def test_fresh_clone_state_directory_is_durable_before_target_writes(self) -> None:
        (self.project / ".astra/state").rename(Path(self.temporary.name) / "saved-state")
        plan = preview_setup(self.project, self.proposal())
        original = setup._write_text
        with patch.object(setup, "_sync_directory", wraps=setup._sync_directory) as synced:

            def checked(path: Path, text: str) -> None:
                parents = [call.args[0] for call in synced.call_args_list]
                self.assertIn(self.project.resolve() / ".astra", parents)
                self.assertIn(self.project.resolve() / ".astra/state", parents)
                original(path, text)

            with patch.object(setup, "_write_text", side_effect=checked):
                self.assertTrue(self.apply(plan)["applied"])

    def test_journal_precedes_each_write_and_failure_rolls_back_then_retries(self) -> None:
        self.assertTrue(callable(getattr(setup, "apply_setup", None)), "apply service missing")
        for fail_at in range(1, 5):
            with self.subTest(fail_at=fail_at):
                plan = preview_setup(self.project, self.proposal())
                before = self.snapshot()
                original = setup._write_text
                calls = 0

                def interrupted(
                    path: Path,
                    content: str,
                    plan: dict = plan,
                    original=original,
                    fail_at: int = fail_at,
                ) -> None:
                    nonlocal calls
                    journal = self.project / ".astra/state/.setup-apply.json"
                    self.assertTrue(journal.exists())
                    self.assertEqual(
                        json.loads(journal.read_text())["plan_digest"], plan["plan_digest"]
                    )
                    self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
                    with self.assertRaisesRegex(ValueError, "setup"):
                        load_project(self.project)
                    original(path, content)
                    calls += 1
                    if calls == fail_at:
                        raise OSError("injected after write")

                with patch.object(setup, "_write_text", side_effect=interrupted):
                    with self.assertRaisesRegex(OSError, "injected"):
                        self.apply(plan)
                self.assertEqual(self.snapshot(), before)
                self.assertTrue(self.apply(plan)["applied"])
                # Restore this test fixture to exercise the next target failure.
                for row in plan["targets"]:
                    path = self.project / row["path"]
                    if row["path"] in before:
                        path.write_bytes(before[row["path"]])
                    else:
                        path.unlink()

    def test_pending_recovery_requires_same_digest_and_preserves_external_bytes(self) -> None:
        self.assertTrue(callable(getattr(setup, "apply_setup", None)), "apply service missing")
        plan = preview_setup(self.project, self.proposal())
        original = setup._write_text

        def external_edit(path: Path, content: str) -> None:
            original(path, content)
            path.write_bytes(b"external owner change\n")
            raise OSError("external edit")

        with patch.object(setup, "_write_text", side_effect=external_edit):
            with self.assertRaises((ValueError, RuntimeError, OSError)):
                self.apply(plan)
        journal = self.project / ".astra/state/.setup-apply.json"
        self.assertTrue(journal.exists())
        self.assertEqual((self.project / "AGENTS.md").read_bytes(), b"external owner change\n")
        before = self.snapshot()
        with self.assertRaises((ValueError, RuntimeError)):
            setup.apply_setup(self.project, plan, "0" * 64)
        with self.assertRaises((ValueError, RuntimeError)):
            self.apply(plan)
        self.assertEqual(self.snapshot(), before)
        # Operator reconciles to exact journaled after bytes; same plan can recover.
        (self.project / "AGENTS.md").write_bytes(plan["targets"][0]["after"].encode())
        self.assertTrue(self.apply(plan)["applied"])


class SetupProviderTests(SetupTestCase):
    """Native boundary fixtures catch dangerous argv, hangs, unbounded output and writes."""

    def fake_provider(self, mode: str = "valid") -> Path:
        path = Path(self.temporary.name) / "fake-provider"
        path.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            f"proposal = {self.proposal()!r}\n"
            f"mode = {mode!r}\n"
            "assert sys.stdin.read() == ''\n"
            "if mode == 'timeout': time.sleep(10)\n"
            "if mode == 'stderr': sys.stderr.write('x' * 80001)\n"
            "if mode == 'stdout': sys.stdout.write('x' * 1000001); sys.exit(0)\n"
            "if mode == 'exit': sys.exit(4)\n"
            "value = json.dumps(proposal)\n"
            "if mode == 'malformed': value = '{oops'\n"
            "if mode == 'duplicate': value = value[:-1] + "
            '\', \\"schema\\": \\"astra-setup-proposal-v1\\"}\'\n'
            "if mode == 'oversized-card':\n"
            "    proposal['cards']['AGENTS.md'] = 'x' * 16001\n"
            "    value = json.dumps(proposal)\n"
            "if '--output-last-message' in sys.argv:\n"
            "    name = sys.argv[sys.argv.index('--output-last-message') + 1]\n"
            "    open(name, 'w').write('x' * 1000001 if mode == 'file-flood' else value)\n"
            "else: print(json.dumps({'result': value}))\n"
        )
        path.chmod(0o700)
        return path

    def test_fixed_native_argv_cwd_stdin_receipts_and_no_project_writes(self) -> None:
        self.assertTrue(
            callable(getattr(setup, "run_setup_provider", None)), "setup runner missing"
        )
        before = {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        state = Path(self.temporary.name) / "private"
        fake = self.fake_provider()
        for provider in ("claude", "codex"):
            with (
                self.subTest(provider=provider),
                patch.dict(os.environ, {"ASTRA_STATE_DIR": str(state)}),
                patch("shutil.which", return_value=str(fake)),
                patch("subprocess.Popen", wraps=subprocess.Popen) as spawned,
            ):
                result = setup.run_setup_provider(
                    self.project, provider, "bounded fixture prompt"
                )
            self.assertEqual(result["proposal"], self.proposal())
            call = spawned.call_args
            self.assertEqual(call.kwargs["cwd"], self.project.resolve())
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            argv = call.args[0]
            if provider == "claude":
                self.assertEqual(
                    argv[1:],
                    [
                        "--print",
                        "--restricted",
                        "--safe-mode",
                        "--permission-mode",
                        "plan",
                        "--strict-mcp-config",
                        "--tools",
                        "",
                        "--no-session-persistence",
                        "--output-format",
                        "json",
                        "--",
                        "bounded fixture prompt",
                    ],
                )
            else:
                self.assertEqual(
                    argv[1:-3],
                    [
                        "--ask-for-approval",
                        "never",
                        "exec",
                        "--sandbox",
                        "read-only",
                        "--skip-git-repo-check",
                        "--ephemeral",
                        "--ignore-user-config",
                        "--ignore-rules",
                        "-c",
                        "mcp_servers={}",
                        "-c",
                        'web_search="disabled"',
                        "--color",
                        "never",
                        "--output-last-message",
                    ],
                )
                self.assertEqual(argv[-2:], ["--", "bounded fixture prompt"])
                self.assertFalse(Path(argv[-3]).is_relative_to(self.project))
            receipt = result["receipt"]
            self.assertEqual(receipt["states"], ["prepared", "supplied", "exited", "validated"])
            self.assertEqual(receipt["timeout_seconds"], 90)
            path = Path(receipt["path"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(path.is_relative_to(self.project))
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        )

    def test_rejects_invalid_excess_output_timeout_and_unsupported_adapters(self) -> None:
        self.assertTrue(
            callable(getattr(setup, "run_setup_provider", None)), "setup runner missing"
        )
        before = {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        for provider in ("gemini", "custom", "off"):
            with self.subTest(provider=provider), self.assertRaises(ValueError):
                setup.run_setup_provider(self.project, provider, "prompt")
        for provider, mode in (
            ("claude", "malformed"),
            ("claude", "duplicate"),
            ("claude", "oversized-card"),
            ("claude", "stdout"),
            ("claude", "stderr"),
            ("codex", "file-flood"),
            ("claude", "exit"),
            ("codex", "timeout"),
        ):
            fake = self.fake_provider(mode)
            with (
                self.subTest(mode=mode),
                patch.dict(
                    os.environ, {"ASTRA_STATE_DIR": str(Path(self.temporary.name) / "private")}
                ),
                patch("shutil.which", return_value=str(fake)),
                patch.object(setup, "SETUP_TIMEOUT_SECONDS", 0.2),
                self.assertRaises(ValueError),
            ):
                setup.run_setup_provider(self.project, provider, "prompt")
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        )

    def test_private_receipt_directory_cannot_resolve_into_project(self) -> None:
        state = Path(self.temporary.name) / "private"
        state.mkdir()
        (state / "setup").symlink_to(self.project, target_is_directory=True)
        before = set(self.project.iterdir())
        with (
            patch.dict(os.environ, {"ASTRA_STATE_DIR": str(state)}),
            patch("shutil.which", return_value=str(self.fake_provider())),
            self.assertRaises(ValueError),
        ):
            setup.run_setup_provider(self.project, "claude", "prompt")
        self.assertEqual(set(self.project.iterdir()), before)


class SetupCliTests(SetupTestCase):
    def test_source_snapshot_races_never_validate_mismatched_model_input(self) -> None:
        from astra_session.store import Store

        manifest_path = self.project / ".astra/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["context"] = ["evidence.md"]
        manifest_path.write_text(json.dumps(manifest))
        source = self.project / "evidence.md"
        original = source.read_bytes()
        changed = b"External editor replaced evidence after prompt capture.\n"
        preview = setup.preview_setup
        fake = SetupProviderTests.fake_provider(self)
        for phase in (1, 2):
            with self.subTest(snapshot_phase=phase):
                source.write_bytes(original)
                store = Store(Path(self.temporary.name) / f"race-state-{phase}")
                session = store.project_session(self.project)
                calls = 0

                def raced_preview(project: Path, proposal: dict, phase: int = phase) -> dict:
                    nonlocal calls
                    calls += 1
                    if calls == phase:
                        source.write_bytes(changed)
                    return preview(project, proposal)

                result = None
                persisted_states = []
                write_json = setup.atomic_json

                def recorded_write(
                    path: Path,
                    value: dict,
                    persisted_states: list = persisted_states,
                    write_json=write_json,
                ) -> None:
                    if path.name == "receipt.json":
                        persisted_states.append(tuple(value["states"]))
                    write_json(path, value)

                with (
                    patch.object(setup, "preview_setup", side_effect=raced_preview),
                    patch("shutil.which", return_value=str(fake)),
                    patch("subprocess.Popen", wraps=subprocess.Popen) as spawned,
                    patch.object(setup, "atomic_json", side_effect=recorded_write),
                ):
                    try:
                        result = setup.propose_setup(
                            store, self.project, "claude", session["id"]
                        )
                    except ValueError:
                        pass
                if result is not None:
                    # Demonstrate the precise failure before asserting refusal:
                    # model consumed A and its A hash, yet the accepted plan pins B.
                    supplied = json.loads(spawned.call_args.args[0][-1].split("\n", 1)[1])
                    model_source = next(
                        row for row in supplied["sources"] if row["path"] == "evidence.md"
                    )
                    plan_source = next(
                        row for row in result["plan"]["sources"] if row["path"] == "evidence.md"
                    )
                    self.assertEqual(model_source["content"].encode(), original)
                    self.assertEqual(model_source["sha256"], _sha256(original))
                    self.assertEqual(plan_source["sha256"], _sha256(changed))
                    self.fail("Accepted a plan pinning B after supplying source A to the model")
                for receipt in store.root.rglob("receipt.json"):
                    self.assertNotIn("validated", json.loads(receipt.read_text())["states"])
                self.assertTrue(all("validated" not in states for states in persisted_states))
                self.assertEqual(list(store.root.rglob("proposal.json")), [])
                self.assertFalse((self.project / ".astra/SETUP.md").exists())

    def cli(self, arguments: list[str]) -> tuple[int, dict]:
        from astra_session.cli import main

        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(
                    [
                        "--state-dir",
                        str(Path(self.temporary.name) / "state"),
                        "setup",
                        *arguments,
                    ]
                )
            except SystemExit as exc:
                self.fail(f"setup CLI route missing: {exc}; {stderr.getvalue()}")
        return code, json.loads(stdout.getvalue()) if stdout.getvalue().strip() else {}

    def test_off_propose_preview_and_digest_pinned_apply_use_real_projects(self) -> None:
        from astra_session.store import Store

        store = Store(Path(self.temporary.name) / "state")
        session = store.project_session(self.project)
        before = {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        code, proposed = self.cli(
            [
                "propose",
                str(self.project),
                "--provider",
                "off",
                "--session",
                session["id"],
                "--json",
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(proposed["proposal"]["project_id"], self.manifest["project_id"])
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        )
        proposal = Path(self.temporary.name) / "proposal.json"
        proposal.write_text(json.dumps(proposed["proposal"]))
        code, plan = self.cli(
            ["preview", str(self.project), "--proposal", str(proposal), "--json"]
        )
        self.assertEqual(code, 0)
        saved = Path(self.temporary.name) / "plan.json"
        saved.write_text(json.dumps(plan))
        code, result = self.cli(
            [
                "apply",
                str(self.project),
                "--plan",
                str(saved),
                "--expected-plan-digest",
                "0" * 64,
            ]
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        )
        code, result = self.cli(
            [
                "apply",
                str(self.project),
                "--plan",
                str(saved),
                "--expected-plan-digest",
                plan["plan_digest"],
            ]
        )
        self.assertEqual(code, 0)
        self.assertTrue(result["applied"])

    def refused(self, arguments: list[str], *, environment: dict[str, str] | None = None):
        """Run a setup CLI command that must refuse: (exit code, stdout, stderr)."""
        from astra_session.cli import main

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, environment or {}),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = main(
                ["--state-dir", str(Path(self.temporary.name) / "state"), "setup", *arguments]
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_propose_requires_exact_matching_session(self) -> None:
        from astra_session.store import Store

        propose = ["propose", str(self.project), "--provider", "off", "--json"]
        code, output, errors = self.refused(propose)
        self.assertEqual((code, output), (1, ""))
        self.assertIn("requires an explicit session", errors)
        other = Path(self.temporary.name) / "other"
        other.mkdir()
        initialize(other)
        store = Store(Path(self.temporary.name) / "state")
        session = store.project_session(other)
        code, output, errors = self.refused([*propose, "--session", session["id"]])
        self.assertEqual((code, output), (1, ""))
        self.assertIn("Session belongs to a different project", errors)
        code, output, errors = self.refused([*propose, "--session", "no-such-session"])
        self.assertEqual((code, output), (1, ""))
        self.assertIn("is not saved in", errors)

    def test_propose_binds_the_launch_environment_and_refuses_a_foreign_one(self) -> None:
        from astra_session.store import Store

        store = Store(Path(self.temporary.name) / "state")
        mine = store.project_session(self.project)
        other = Path(self.temporary.name) / "other"
        other.mkdir()
        initialize(other)
        theirs = store.project_session(other)
        propose = ["propose", str(self.project), "--provider", "off", "--json"]

        code, output, errors = self.refused(
            propose, environment={"ASTRA_SESSION_ID": mine["id"]}
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["budget"]["session"]["id"], mine["id"])

        code, output, errors = self.refused(
            propose, environment={"ASTRA_SESSION_ID": theirs["id"]}
        )
        self.assertEqual((code, output), (1, ""))
        self.assertIn("Session belongs to a different project", errors)
        self.assertIn("env -u ASTRA_SESSION_ID", errors)

    def test_propose_setup_reads_only_the_environment_it_is_given(self) -> None:
        from astra_session.session_binding import RefusalKind, SessionBindingRefusal
        from astra_session.store import Store

        store = Store(Path(self.temporary.name) / "state")
        session = store.project_session(self.project)
        named = {"ASTRA_SESSION_ID": session["id"]}
        with patch.dict(os.environ, named), self.assertRaises(SessionBindingRefusal) as refusal:
            setup.propose_setup(store, self.project, "off", None)
        self.assertIs(refusal.exception.kind, RefusalKind.EXPLICIT_SESSION_REQUIRED)
        result = setup.propose_setup(store, self.project, "off", None, environment=named)
        self.assertEqual(result["budget"]["session"]["id"], session["id"])

    def test_changed_source_during_provider_run_refuses_preview(self) -> None:
        from astra_session.store import Store

        store = Store(Path(self.temporary.name) / "state")
        session = store.project_session(self.project)
        output = setup._bounded_provider_output
        fake = SetupProviderTests.fake_provider(self)

        def changed(*args, **kwargs) -> tuple[bytes, int]:
            result = output(*args, **kwargs)
            with (self.project / ".astra/METHOD.md").open("a") as handle:
                handle.write("\nOwner edited guide during provider execution.\n")
            return result

        with (
            patch.object(setup, "_bounded_provider_output", side_effect=changed),
            patch("shutil.which", return_value=str(fake)),
        ):
            code, _ = self.cli(
                [
                    "propose",
                    str(self.project),
                    "--provider",
                    "claude",
                    "--session",
                    session["id"],
                ]
            )
        self.assertNotEqual(code, 0)
        self.assertFalse((self.project / ".astra/SETUP.md").exists())
        receipts = list(store.root.rglob("receipt.json"))
        self.assertEqual(len(receipts), 1)
        self.assertNotIn("validated", json.loads(receipts[0].read_text())["states"])
        self.assertEqual(list(store.root.rglob("proposal.json")), [])

    def test_native_propose_receipts_use_selected_cli_state_and_pin_all_inputs(self) -> None:
        from astra_session.store import Store

        manifest = self.project / ".astra/project.json"
        value = json.loads(manifest.read_text())
        value["context"] = ["evidence.md"]
        manifest.write_text(json.dumps(value))
        store = Store(Path(self.temporary.name) / "state")
        session = store.project_session(self.project)
        fake = SetupProviderTests.fake_provider(self)
        elsewhere = Path(self.temporary.name) / "environment-state"
        with (
            patch.dict(os.environ, {"ASTRA_STATE_DIR": str(elsewhere)}),
            patch("shutil.which", return_value=str(fake)),
        ):
            code, result = self.cli(
                [
                    "propose",
                    str(self.project),
                    "--provider",
                    "claude",
                    "--session",
                    session["id"],
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        self.assertTrue(Path(result["receipt"]["path"]).is_relative_to(store.root))
        self.assertEqual(
            {row["path"] for row in result["plan"]["sources"]},
            {
                "AGENTS.md",
                "CLAUDE.md",
                "GEMINI.md",
                ".astra/project.json",
                ".astra/method.json",
                ".astra/METHOD.md",
                "evidence.md",
            },
        )


def _plan_digest(plan: dict) -> str:
    import hashlib
    import json

    value = copy.deepcopy(plan)
    del value["plan_digest"]
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


if __name__ == "__main__":
    unittest.main()
