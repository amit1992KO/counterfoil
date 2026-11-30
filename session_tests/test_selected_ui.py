"""Selected-project continuity, bounded guide work and scoped status regressions."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from counterfoil_session import workspace_status as status_module
from counterfoil_session.app import Inspector
from counterfoil_session.guide import GuideCancelled, _run_provider, guide_context
from counterfoil_session.lifecycle import context_inventory
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.replica import initialize_project_replica
from counterfoil_session.review_cli import selected_sources
from counterfoil_session.store import Store
from counterfoil_session.tui import CounterfoilTui
from session_tests import test_internal_work_session as internal_fixture


class SelectedUiTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = internal_fixture.InternalStartTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.ref = initialize_project_replica(
            resolve_project(fixture.repository, "project-alpha"),
            "00000000-0000-4000-8000-000000000031",
        )
        self.store = Store(fixture.state_root)
        self.saved = self.store.create(self.ref, "Alpha purpose", project_bound=True)
        self.notices: list[str] = []
        widget = SimpleNamespace(update=lambda _text: None)
        self.fake = SimpleNamespace(
            session_id=self.saved["id"],
            store=self.store,
            coordination_id=None,
            query_one=lambda *_args: widget,
            _notice=self.notices.append,
        )

    def test_guide_home_and_budget_retain_selected_internal_project(self) -> None:
        context = guide_context(self.store, self.saved["id"])
        self.assertEqual(
            [row["work_ref"] for row in context["sources"]["work_list"]["items"]],
            [self.fixture.work_ref],
        )
        CounterfoilTui._refresh_home(self.fake)
        self.assertEqual(
            [row["work_ref"] for row in self.fake.work_rows], [self.fixture.work_ref]
        )
        budget = CounterfoilTui._current_budget(self.fake)
        self.assertEqual(budget["session"]["project_id"], self.ref.project_id)

    def test_inspector_status_does_not_enumerate_registered_repositories(self) -> None:
        key = asdict(
            status_module.workspace_status(self.store.root, self.fixture.repository)
            .project(self.ref.project_id)
            .key
        )
        counts = []
        for count in (0, 10):
            if count:
                from counterfoil_session.project import initialize
                from counterfoil_session.workspace_registry import (
                    apply_registry_change,
                    preview_registry_change,
                )

                for index in range(count):
                    repository = self.fixture.repository.parent / f"unrelated-{index}"
                    repository.mkdir()
                    subprocess.run(["git", "init", "-q", str(repository)], check=True)
                    initialize(repository)
                    plan = preview_registry_change(self.store.root, "register", repository)
                    apply_registry_change(
                        plan, expected_digest=plan.digest, retry_key=f"register-{index}"
                    )
            with (
                patch.object(
                    status_module, "read_registry", wraps=status_module.read_registry
                ) as registry,
                patch.object(
                    status_module,
                    "inspect_git_identity",
                    wraps=status_module.inspect_git_identity,
                ) as inspected,
            ):
                row, _ = Inspector(self.store, self.saved["id"]).scoped_workspace_status(
                    self.ref, key
                )
            self.assertEqual(len(row["projects"]), 1)
            counts.append(inspected.call_count)
            registry.assert_not_called()
        self.assertEqual(counts, [1, 1])

    def test_exact_nondefault_private_ref_reaches_check_evidence_and_review(self) -> None:
        external = self.fixture.repository.parent / "external-private"
        ref = initialize_project_replica(
            resolve_project(self.fixture.repository, "project-alpha", state_root=external),
            "00000000-0000-4000-8000-000000000032",
        )
        saved = self.store.create(ref, "Keep alpha purpose", project_bound=True)
        self.store.select_work(saved["id"], self.fixture.work_ref)
        self.fake.session_id = saved["id"]
        self.fake._refresh_home = lambda: CounterfoilTui._refresh_home(self.fake)
        inventory = context_inventory(ref)
        self.assertEqual(inventory["project_id"], ref.project_id)
        self.assertEqual(len(inventory["sources"]), 3)
        self.assertTrue(
            all(".counterfoil/projects/alpha/" in row["path"] for row in inventory["sources"])
        )
        self.assertEqual(selected_sources(saved, self.fixture.work_ref, project_ref=ref), [])
        with self.assertRaisesRegex(ValueError, "selected project replica"):
            selected_sources(saved, self.fixture.work_ref, project_ref=self.ref)
        with patch(
            "counterfoil_session.tui.assessment.assess",
            return_value={"id": "checked", "findings": []},
        ) as checked:
            CounterfoilTui.action_check_work(self.fake)
        self.assertEqual(checked.call_args.args[0], ref)
        with patch(
            "counterfoil_session.tui.assessment.assessment_history", return_value=[]
        ) as history:
            CounterfoilTui._evidence_text(self.fake)
            CounterfoilTui.action_review(self.fake)
        self.assertTrue(all(call.args[0] == ref for call in history.call_args_list))
        self.fake.review_target = ("assessment", "digest")
        self.fake.query_one = lambda selector, *_: SimpleNamespace(
            value={
                "#review-verdict": "accepted",
                "#reviewer": "operator",
                "#review-rationale": "purpose examined",
            }.get(selector),
            update=lambda _: None,
            focus=lambda: None,
        )
        self.fake._show = lambda _: None
        with patch(
            "counterfoil_session.tui.assessment.review_assessment",
            return_value={"id": "review"},
        ) as reviewed:
            CounterfoilTui._save_review(self.fake)
        self.assertEqual(reviewed.call_args.args[0], ref)
        with patch("counterfoil_session.tui.preview_handoff") as handoff:
            CounterfoilTui.action_handoff(self.fake)
        handoff.assert_not_called()
        self.assertIn("project-scoped handoff service", self.notices[-1])
        self.assertEqual(
            guide_context(self.store, saved["id"])["sources"]["session"]["purpose"],
            "Keep alpha purpose",
        )


class GuideConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_replacement_waits_for_cancelled_job_and_does_not_overlap(self) -> None:
        started = threading.Event()
        live = 0
        peak = 0
        finished: list[str] = []
        mutex = threading.Lock()

        def guide(_store: object, _session: str, question: str, **kwargs: object) -> object:
            nonlocal live, peak
            with mutex:
                live += 1
                peak = max(peak, live)
            started.set()
            cancellation = kwargs.get("cancel_event", threading.Event())
            cancellation.wait(timeout=0.3)
            with mutex:
                live -= 1
                finished.append(question)
            return SimpleNamespace()

        fake = SimpleNamespace(store=None, session_id="different", _guide_lock=asyncio.Lock())
        with patch("counterfoil_session.tui.ask_guide", side_effect=guide):
            first = asyncio.create_task(CounterfoilTui._ask_async(fake, "session", "first"))
            await asyncio.to_thread(started.wait, 1)
            first.cancel()
            second = asyncio.create_task(CounterfoilTui._ask_async(fake, "session", "second"))
            await asyncio.gather(first, second, return_exceptions=True)
            await asyncio.sleep(0.35)
        self.assertEqual(peak, 1)
        self.assertEqual(live, 0)
        self.assertEqual(finished, ["first", "second"])

    async def test_cancellation_terminates_and_reaps_real_fixture_process(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "started"
            executable = Path(directory) / "fixture"
            executable.write_text(
                f"#!{sys.executable}\n"
                "import os, signal, time\n"
                "from pathlib import Path\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"Path({str(marker)!r}).write_text(str(os.getpid()))\n"
                "time.sleep(30)\n"
            )
            executable.chmod(0o700)
            cancellation = threading.Event()
            processes = []
            native_popen = subprocess.Popen

            def start(*args: object, **kwargs: object) -> subprocess.Popen:
                process = native_popen(*args, **kwargs)
                processes.append(process)
                return process

            with (
                patch("counterfoil_session.guide.shutil.which", return_value=str(executable)),
                patch("counterfoil_session.guide.subprocess.Popen", side_effect=start),
            ):
                job = asyncio.create_task(
                    asyncio.to_thread(_run_provider, "claude", "fixture only", cancellation)
                )
                deadline = time.monotonic() + 3
                while not marker.exists():
                    if time.monotonic() >= deadline:
                        cancellation.set()
                        self.fail("fixture process did not start")
                    await asyncio.sleep(0.01)
                started = time.monotonic()
                cancellation.set()
                with self.assertRaises(GuideCancelled):
                    await asyncio.wait_for(job, 3)
                self.assertLess(time.monotonic() - started, 2.5)
                self.assertEqual(len(processes), 1)
                self.assertIsNotNone(processes[0].returncode)
                self.assertEqual(processes[0].wait(), processes[0].returncode)
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(marker.read_text()), 0)

    async def test_cancellation_reaches_owned_process_group_descendant(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "pids"
            executable = Path(directory) / "fixture-tree"
            executable.write_text(
                f"#!{sys.executable}\n"
                "import os, signal, subprocess, sys, time\n"
                "from pathlib import Path\n"
                "child = subprocess.Popen([sys.executable, '-c', "
                "'import time; time.sleep(30)'])\n"
                "def stop(_signal, _frame):\n"
                "    child.wait(timeout=1)\n"
                "    raise SystemExit(0)\n"
                "signal.signal(signal.SIGTERM, stop)\n"
                f"Path({str(marker)!r}).write_text(str(os.getpid()) + ' ' + str(child.pid))\n"
                "time.sleep(30)\n"
            )
            executable.chmod(0o700)
            cancellation = threading.Event()
            with patch("counterfoil_session.guide.shutil.which", return_value=str(executable)):
                job = asyncio.create_task(
                    asyncio.to_thread(_run_provider, "claude", "fixture only", cancellation)
                )
                deadline = time.monotonic() + 3
                while not marker.exists():
                    if time.monotonic() >= deadline:
                        cancellation.set()
                        self.fail("fixture process tree did not start")
                    await asyncio.sleep(0.01)
                cancellation.set()
                with self.assertRaises(GuideCancelled):
                    await asyncio.wait_for(job, 3)
                for pid in marker.read_text().split():
                    with self.assertRaises(ProcessLookupError):
                        os.kill(int(pid), 0)


class SelectedWorkspaceRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_initial_read_does_not_block_exact_resume_input(self) -> None:
        import tempfile

        from textual.widgets import OptionList, Static

        from counterfoil_session.project import initialize

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            initialize(project)
            store = Store(root / "sessions")
            saved = store.create(project, "Exact saved purpose", project_bound=True)
            app = CounterfoilTui(store, project)
            started, release = threading.Event(), threading.Event()
            calls = 0

            def blocked_status(*_args: object) -> object:
                nonlocal calls
                calls += 1
                started.set()
                if not release.wait(timeout=5):
                    raise ValueError("fixture initial read timed out")
                return status_module.WorkspaceView((), ())

            with patch("counterfoil_session.tui.workspace_status", side_effect=blocked_status):
                try:
                    async with app.run_test(size=(60, 20)) as pilot:
                        self.assertTrue(await asyncio.to_thread(started.wait, 1))
                        self.assertEqual(app.view, "workspace")
                        self.assertTrue(
                            app.query_one("#workspace-list", OptionList).is_on_screen
                        )
                        scope = str(app.query_one("#workspace-scope", Static).render())
                        self.assertIn("no cached result", scope)
                        self.assertIn("refreshing", scope)
                        await pilot.press("r")
                        self.assertEqual(app.view, "launcher")
                        self.assertEqual(app.visible_choices[0].id, saved["id"])
                        self.assertFalse(release.is_set())
                        self.assertEqual(calls, 1)
                        release.set()
                        await app.workers.wait_for_complete()
                finally:
                    release.set()
            self.assertEqual(store.read(saved["id"])["launches"], [])

    async def test_slow_refresh_keeps_ui_responsive_and_cached_failure_visible(self) -> None:
        from textual.widgets import Static

        fixture = internal_fixture.InternalStartTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = CounterfoilTui(Store(fixture.state_root), fixture.repository)
        started = threading.Event()
        release = threading.Event()
        calls = 0
        live = 0
        peak = 0

        def slow_status(*_args: object) -> object:
            nonlocal calls, live, peak
            calls += 1
            live += 1
            peak = max(peak, live)
            started.set()
            try:
                release.wait(timeout=2)
                raise ValueError("fixture read unavailable")
            finally:
                live -= 1

        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            cached = app.workspace_view
            app.workspace_observed_at = time.monotonic() - 5
            with patch("counterfoil_session.tui.workspace_status", side_effect=slow_status):
                app._refresh_workspace()
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                for _ in range(12):
                    app._refresh_workspace()
                try:
                    await pilot.press("r")
                    self.assertEqual(app.view, "launcher")
                    self.assertEqual(app.workspace_view, cached)
                    self.assertIn(
                        "cached 5s ago", str(app.query_one("#workspace-scope", Static).render())
                    )
                    self.assertIn(
                        "refreshing", str(app.query_one("#workspace-scope", Static).render())
                    )
                finally:
                    release.set()
                await app.workers.wait_for_complete()
                self.assertEqual(peak, 1)
                self.assertEqual(calls, 2)
                self.assertEqual(app.workspace_view, cached)
                self.assertIn(
                    "refresh failed: fixture read unavailable",
                    str(app.query_one("#workspace-scope", Static).render()),
                )
