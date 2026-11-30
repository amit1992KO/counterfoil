"""counterfoil doctor checks: each row, the no-write guarantee, the plan digest and output."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import __version__, doctor
from counterfoil_session.builtin_skill import BuiltinSkill
from counterfoil_session.builtin_skill import load as load_builtin_skill
from counterfoil_session.doctor import (
    ACCESS_NOTE,
    INSTALL_FIX,
    RUNNING_FROM_SOURCE,
    CheckResult,
    DoctorReport,
    RepairResult,
    StepOutcome,
    canonical,
    project_state_path,
    render_repair_text,
    render_text,
    repair_to_json,
    report_exit_code,
    run_checks,
    to_json,
    user_state_path,
)
from counterfoil_session.install import MARKER
from counterfoil_session.project import (
    MANIFEST,
    METHOD_VERSION,
    PENDING,
    SETUP_PENDING,
    initialize,
)
from counterfoil_session.repo_fingerprint import KEY_NAME, fingerprint_key, user_state_dir
from counterfoil_session.skill_install import SkillTarget, install_skill
from counterfoil_session.store import state_root

SKILL = "counterfoil-work-session"


def snapshot(root: Path) -> dict[str, tuple[int, int, bytes | str | None]]:
    """Every path under root: mode, mtime, and bytes (link text for a symlink)."""
    found: dict[str, tuple[int, int, bytes | str | None]] = {}
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames]:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                content: bytes | str | None = os.readlink(path)
            elif stat.S_ISREG(info.st_mode):
                content = path.read_bytes()
            else:
                content = None
            found[str(path.relative_to(root))] = (info.st_mode, info.st_mtime_ns, content)
    return found


def git(*argv: str, cwd: Path) -> str:
    completed = subprocess.run(
        ["git", *argv], cwd=cwd, check=True, capture_output=True, text=True, timeout=10
    )
    return completed.stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        message,
        cwd=repo,
    )
    return git("rev-parse", "HEAD", cwd=repo)


class DoctorCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.executable("git")
        self.user_state = self.root / "xdg" / "counterfoil"
        self.project_state = self.root / "counterfoil-state"
        self.environ = {
            "PATH": str(self.bin),
            "XDG_STATE_HOME": str(self.root / "xdg"),
            "COUNTERFOIL_STATE_DIR": str(self.project_state),
        }
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.prefix = self.root / "prefix"
        self.package_root = self.root / "checkout"  # a source checkout: no receipt
        (self.package_root / "counterfoil_session").mkdir(parents=True)

    def executable(self, name: str, directory: Path | None = None) -> Path:
        path = (directory or self.bin) / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        return path

    def private_dir(self, path: Path, mode: int = 0o700) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(mode)
        return path

    def healthy_state(self) -> None:
        self.private_dir(self.project_state)
        self.private_dir(self.user_state)
        fingerprint_key(self.user_state)

    def report(
        self, *, probe: bool = False, runner: doctor.Runner | None = None
    ) -> DoctorReport:
        return run_checks(
            cwd=self.cwd,
            environ=self.environ,
            probe=probe,
            package_root=self.package_root,
            runner=runner,
        )

    def check(self, report: DoctorReport, check_id: str) -> CheckResult:
        return next(check for check in report.checks if check.id == check_id)

    def install_layout(self, **receipt: object) -> Path:
        prefix = self.prefix
        app = prefix / "share" / "counterfoil" / "app"
        (app / "counterfoil_session").mkdir(parents=True)
        value: dict[str, object] = {
            "version": __version__,
            "format": 2,
            "source": None,
            "source_revision": None,
            "source_status": "unversioned",
            "installed_from_dirty_tree": False,
        }
        value.update(receipt)
        (app / "install-receipt.json").write_text(json.dumps(value))
        shim = prefix / "bin" / "counterfoil"
        shim.parent.mkdir(parents=True)
        run_py = shlex.quote(str(app / "counterfoil_session" / "run.py"))
        shim.write_text(
            f'#!/bin/sh\n{MARKER}\nexec {shlex.quote(sys.executable)} {run_py} "$@"\n'
        )
        shim.chmod(0o755)
        self.environ["PATH"] = f"{prefix / 'bin'}{os.pathsep}{self.bin}"
        self.package_root = app
        return app

    def claude_skills(self) -> Path:
        (self.home / ".claude").mkdir(exist_ok=True)
        return self.home / ".claude" / "skills"


class StatePathTests(DoctorCase):
    def test_paths_match_store_and_fingerprint_resolution(self) -> None:
        values = {
            "XDG_STATE_HOME": str(self.root / "x"),
            "COUNTERFOIL_STATE_DIR": str(self.root / "s"),
        }
        with patch.dict(os.environ, values):
            self.assertEqual(user_state_path(os.environ), user_state_dir())
            self.assertEqual(project_state_path(os.environ).resolve(), state_root())

    def test_defaults_follow_the_home_directory_and_the_override_wins(self) -> None:
        default = self.home / ".local" / "state" / "counterfoil"
        self.assertEqual(user_state_path({}), default)
        self.assertEqual(project_state_path({}), default)
        self.assertEqual(project_state_path({}, self.root / "other"), self.root / "other")


class RuntimeAndExecutableTests(DoctorCase):
    def test_runtime_reports_versions_and_both_state_paths(self) -> None:
        check = self.check(self.report(), "runtime")
        self.assertEqual(check.status, "ok")
        self.assertIn(__version__, check.summary)
        self.assertIn(f"project state root: {self.project_state}", check.detail)
        self.assertIn(f"user state dir: {self.user_state}", check.detail)

    def test_runtime_below_the_floor_fails(self) -> None:
        with patch.object(doctor, "PYTHON_FLOOR", (99, 0)):
            check = self.check(self.report(), "runtime")
        self.assertEqual(check.status, "fail")
        self.assertIsNone(check.fix)

    def test_git_missing_fails(self) -> None:
        (self.bin / "git").unlink()
        check = self.check(self.report(), "executables")
        self.assertEqual(check.status, "fail")
        self.assertIn(ACCESS_NOTE, check.detail)

    def test_a_missing_provider_warns(self) -> None:
        claude = self.executable("claude")
        check = self.check(self.report(), "executables")
        self.assertEqual(check.status, "warn")
        self.assertIn(f"claude: {claude}", check.detail)
        self.assertIn("codex: not installed", check.detail)
        self.assertIn(ACCESS_NOTE, check.detail)

    def test_every_provider_present_is_ok(self) -> None:
        for name in ("claude", "codex", "gemini"):
            self.executable(name)
        self.assertEqual(self.check(self.report(), "executables").status, "ok")

    def test_probe_is_off_by_default(self) -> None:
        self.executable("claude")

        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            raise AssertionError("a probe ran without --probe")

        self.report(runner=runner)

    def test_probe_runs_a_bounded_version_for_each_found_provider(self) -> None:
        claude = self.executable("claude")
        calls: list[tuple[list[str], dict[str, object]]] = []

        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b"2.1.0 (Claude Code)\n", b"")

        check = self.check(self.report(probe=True, runner=runner), "executables")
        self.assertEqual([argv for argv, _ in calls], [[str(claude), "--version"]])
        self.assertEqual(calls[0][1]["timeout"], 5)
        self.assertIs(calls[0][1]["shell"], False)
        self.assertIn("claude --version: 2.1.0 (Claude Code)", check.detail)

    def test_probe_timeout_warns(self) -> None:
        for name in ("claude", "codex", "gemini"):
            self.executable(name)

        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            raise subprocess.TimeoutExpired(argv, 5)

        check = self.check(self.report(probe=True, runner=runner), "executables")
        self.assertEqual(check.status, "warn")
        self.assertIn("claude --version: failed: no answer within 5 s", check.detail)


class InstallTests(DoctorCase):
    def test_running_from_source_warns_and_skips_drift(self) -> None:
        report = self.report()
        install = self.check(report, "install")
        self.assertEqual((install.status, install.summary), ("warn", RUNNING_FROM_SOURCE))
        self.assertIsNone(install.fix)
        drift = self.check(report, "source-drift")
        self.assertEqual((drift.status, drift.summary), ("skip", RUNNING_FROM_SOURCE))
        self.assertNotEqual(self.check(report, "skills").status, "skip")

    def test_a_complete_install_is_ok(self) -> None:
        self.install_layout()
        self.assertEqual(self.check(self.report(), "install").status, "ok")

    def test_failures_name_the_installer(self) -> None:
        cases = {
            "version": {"version": "0.0.1"},
            "format": {"format": 1},
        }
        for name, receipt in cases.items():
            with self.subTest(name=name):
                self.setUp()
                self.install_layout(**receipt)
                check = self.check(self.report(), "install")
                self.assertEqual((check.status, check.fix), ("fail", INSTALL_FIX))

    def test_unparseable_receipt_fails(self) -> None:
        app = self.install_layout()
        (app / "install-receipt.json").write_text("{")
        check = self.check(self.report(), "install")
        self.assertEqual((check.status, check.fix), ("fail", INSTALL_FIX))
        self.assertIn("unreadable", check.summary)

    def test_shim_without_the_marker_fails(self) -> None:
        self.install_layout()
        (self.root / "prefix" / "bin" / "counterfoil").write_text("#!/bin/sh\nexec other\n")
        check = self.check(self.report(), "install")
        self.assertEqual(check.status, "fail")
        self.assertIn("marker", check.summary)

    def test_counterfoil_on_path_elsewhere_fails(self) -> None:
        self.install_layout()
        self.executable("counterfoil")
        self.environ["PATH"] = f"{self.bin}{os.pathsep}{self.root / 'prefix' / 'bin'}"
        check = self.check(self.report(), "install")
        self.assertEqual(check.status, "fail")
        self.assertIn("counterfoil on PATH", check.summary)


class WrapperTests(DoctorCase):
    def setUp(self) -> None:
        super().setUp()
        self.prefix = self.home / ".local"
        self.install_layout()
        self.shim = self.prefix / "bin" / "counterfoil"
        self.wrapper_dir = self.root / "launcher"
        self.wrapper_dir.mkdir()
        self.environ["PATH"] = f"{self.wrapper_dir}{os.pathsep}{self.bin}"

    def wrapper(self, text: str) -> Path:
        path = self.wrapper_dir / "counterfoil"
        path.write_text(text)
        path.chmod(0o755)
        return path

    def install_check(self) -> CheckResult:
        return self.check(self.report(), "install")

    def test_wrapper_using_home_variable_is_ok(self) -> None:
        wrapper = self.wrapper(
            '#!/bin/sh\nREAL="$HOME/.local/bin/counterfoil"\nexec "$REAL" "$@"\n'
        )
        report = self.report()
        install = self.check(report, "install")
        self.assertEqual(install.status, "ok")
        expected = f"counterfoil on PATH is a wrapper that references the shim: {wrapper}"
        self.assertIn(expected, install.detail)
        self.assertNotEqual(self.check(report, "skills").status, "skip")

    def test_wrapper_with_the_literal_shim_path_is_ok(self) -> None:
        self.wrapper(f'#!/bin/sh\nexec "{self.shim}" "$@"\n')
        self.assertEqual(self.install_check().status, "ok")

    def test_wrapper_home_spellings_are_ok(self) -> None:
        for spelling in ("${HOME}", "~", "$HOME"):
            with self.subTest(spelling=spelling):
                self.wrapper(f'#!/bin/sh\nexec {spelling}/.local/bin/counterfoil "$@"\n')
                self.assertEqual(self.install_check().status, "ok")

    def test_script_that_does_not_reference_the_shim_fails(self) -> None:
        self.wrapper('#!/bin/sh\nexec /usr/bin/other "$@"\n')
        check = self.install_check()
        self.assertEqual((check.status, check.fix), ("fail", INSTALL_FIX))
        self.assertEqual(
            check.summary,
            f"counterfoil on PATH is {self.wrapper_dir / 'counterfoil'}, not {self.shim}",
        )

    def test_symlink_to_the_shim_is_ok(self) -> None:
        (self.wrapper_dir / "counterfoil").symlink_to(self.shim)
        check = self.install_check()
        self.assertEqual(check.status, "ok")
        self.assertFalse(any("wrapper" in line for line in check.detail))

    def test_oversized_wrapper_fails(self) -> None:
        self.wrapper(f'#!/bin/sh\n# {"x" * 70_000}\nexec "{self.shim}"\n')
        self.assertEqual(self.install_check().status, "fail")

    def test_binary_wrapper_fails(self) -> None:
        path = self.wrapper_dir / "counterfoil"
        path.write_bytes(b"\xff\xfe\x00\x80" + str(self.shim).encode())
        path.chmod(0o755)
        self.assertEqual(self.install_check().status, "fail")

    def test_fifo_named_counterfoil_fails_without_hanging(self) -> None:
        fifo = self.wrapper_dir / "counterfoil"
        os.mkfifo(fifo)
        fifo.chmod(0o755)
        result: list[CheckResult] = []
        thread = threading.Thread(
            target=lambda: result.append(self.install_check()), daemon=True
        )
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "doctor hung on a FIFO")
        self.assertEqual(result[0].status, "fail")


class SourceDriftTests(DoctorCase):
    def repository(self) -> tuple[Path, str]:
        repo = self.root / "src"
        (repo / "counterfoil_session").mkdir(parents=True)
        git("init", "-q", cwd=repo)
        return repo, commit(repo, "one")

    def test_unversioned_and_missing_sources_skip(self) -> None:
        self.install_layout()
        self.assertEqual(self.check(self.report(), "source-drift").status, "skip")
        self.setUp()
        self.install_layout(
            source=str(self.root / "gone"), source_revision="a" * 40, source_status="clean"
        )
        drift = self.check(self.report(), "source-drift")
        self.assertEqual(drift.status, "skip")
        self.assertIn("no longer exists", drift.summary)

    def test_matching_head_is_ok(self) -> None:
        repo, head = self.repository()
        self.install_layout(
            source=str(repo / "counterfoil_session"),
            source_revision=head,
            source_status="clean",
        )
        self.assertEqual(self.check(self.report(), "source-drift").status, "ok")

    def test_moved_head_warns_with_the_installer(self) -> None:
        repo, head = self.repository()
        self.install_layout(
            source=str(repo / "counterfoil_session"),
            source_revision=head,
            source_status="clean",
        )
        commit(repo, "two")
        drift = self.check(self.report(), "source-drift")
        self.assertEqual((drift.status, drift.fix), ("warn", INSTALL_FIX))

    def test_dirty_install_warns(self) -> None:
        repo, head = self.repository()
        self.install_layout(
            source=str(repo / "counterfoil_session"),
            source_revision=head,
            source_status="dirty",
            installed_from_dirty_tree=True,
        )
        drift = self.check(self.report(), "source-drift")
        self.assertEqual(drift.status, "warn")
        self.assertIn("uncommitted", drift.summary)

    def test_failed_install_skips_drift_and_skills(self) -> None:
        self.install_layout(format=1)
        report = self.report()
        self.assertEqual(self.check(report, "source-drift").status, "skip")
        self.assertEqual(self.check(report, "skills").status, "skip")


class SkillTests(DoctorCase):
    def test_absent_providers_are_ok(self) -> None:
        check = self.check(self.report(), "skills")
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.repairs, ())
        self.assertTrue(any("not installed" in line for line in check.detail))
        self.assertTrue(any("Placement is not activation" in line for line in check.detail))

    def test_missing_skill_fails_with_a_place_step_and_plans_without_writing(self) -> None:
        skills = self.claude_skills()
        check = self.check(self.report(), "skills")
        self.assertEqual(check.status, "fail")
        (step,) = check.repairs
        self.assertEqual((step.id, step.action), ("place-skill:claude", "place-skill"))
        self.assertEqual(step.target, str(skills / SKILL))
        self.assertEqual(
            step.precondition,
            {
                "provider": "claude",
                "planned": "installed",
                "bundled_sha256": load_builtin_skill(SKILL).sha256,
                "present_sha256": None,
            },
        )
        self.assertFalse(skills.exists())

    def test_older_copy_fails_with_an_update_step(self) -> None:
        skills = self.claude_skills()
        data = b"---\nname: counterfoil-work-session\n---\nOlder.\n"
        older = BuiltinSkill(SKILL, "0", data, hashlib.sha256(data).hexdigest())
        install_skill(older, [SkillTarget("claude", skills)])
        (step,) = self.check(self.report(), "skills").repairs
        self.assertEqual(step.precondition["planned"], "updated")
        self.assertEqual(step.precondition["present_sha256"], older.sha256)

    def test_current_copy_is_ok(self) -> None:
        install_skill(load_builtin_skill(SKILL), [SkillTarget("claude", self.claude_skills())])
        self.assertEqual(self.check(self.report(), "skills").status, "ok")

    def test_edited_and_user_owned_copies_warn_without_a_step(self) -> None:
        skills = self.claude_skills()
        install_skill(load_builtin_skill(SKILL), [SkillTarget("claude", skills)])
        (skills / SKILL / "SKILL.md").write_bytes(b"my edits\n")
        codex = self.home / ".codex" / "skills" / SKILL
        codex.mkdir(parents=True)
        (codex / "SKILL.md").write_bytes(b"mine\n")
        check = self.check(self.report(), "skills")
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.repairs, ())
        self.assertTrue(any("locally modified" in line for line in check.detail))
        self.assertTrue(any("conflict" in line for line in check.detail))

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unreadable_skills_dir_is_a_report_only_failure(self) -> None:
        skills = self.claude_skills()
        skills.mkdir()
        skills.chmod(0)
        self.addCleanup(skills.chmod, 0o755)
        check = self.check(self.report(), "skills")
        self.assertEqual(check.status, "fail")
        self.assertEqual(check.repairs, ())


class StateDirTests(DoctorCase):
    def test_missing_and_private_dirs_are_ok(self) -> None:
        self.assertEqual(self.check(self.report(), "state-dirs").status, "ok")
        self.private_dir(self.user_state)
        self.private_dir(self.project_state)
        self.assertEqual(self.check(self.report(), "state-dirs").status, "ok")

    def test_open_mode_fails_with_a_chmod_step_bound_to_the_inode(self) -> None:
        self.private_dir(self.user_state, 0o755)
        check = self.check(self.report(), "state-dirs")
        self.assertEqual(check.status, "fail")
        (step,) = check.repairs
        info = self.user_state.lstat()
        self.assertEqual((step.id, step.action), ("chmod-dir:user-state", "chmod-dir"))
        self.assertEqual(
            step.precondition,
            {"dev": info.st_dev, "ino": info.st_ino, "uid": info.st_uid, "mode": 0o755},
        )

    def test_symlinked_state_dir_is_report_only(self) -> None:
        real = self.private_dir(self.root / "real", 0o755)
        self.project_state.symlink_to(real)
        check = self.check(self.report(), "state-dirs")
        self.assertEqual(check.status, "fail")
        self.assertEqual(check.repairs, ())
        self.assertIn("symlink", check.summary)

    def test_one_path_for_both_roots_is_checked_once(self) -> None:
        self.environ["COUNTERFOIL_STATE_DIR"] = str(self.user_state)
        self.private_dir(self.user_state, 0o755)
        check = self.check(self.report(), "state-dirs")
        self.assertEqual([step.id for step in check.repairs], ["chmod-dir:user-state"])

    def test_a_dir_with_incomplete_owner_bits_is_locked_and_report_only(self) -> None:
        for mode in (0o500, 0o600, 0o000, 0o670):
            with self.subTest(mode=f"{mode:04o}"):
                self.setUp()
                self.private_dir(self.user_state, 0o700)
                self.private_dir(self.user_state, mode)
                self.addCleanup(self.user_state.chmod, 0o700)
                self.assertEqual(doctor.dir_state(self.user_state).kind, "locked")
                check = self.check(self.report(), "state-dirs")
                self.assertEqual((check.status, check.repairs), ("fail", ()))
                command = f"chmod 700 {shlex.quote(str(self.user_state))}"
                self.assertEqual(check.owner_command, command)
                self.assertIn("the owner cannot use it", check.summary)
                self.assertIn(command, check.summary)

    def test_a_locked_user_state_dir_offers_no_digest(self) -> None:
        (self.home / ".claude").mkdir()
        self.private_dir(self.user_state, 0o500)
        self.addCleanup(self.user_state.chmod, 0o700)
        report = self.report()
        text = render_text(report)
        self.assertNotIn("Apply it with", text)
        self.assertNotIn("plan_digest", text)
        self.assertIn(f"chmod 700 {shlex.quote(str(self.user_state))}", text)

    def test_json_fix_carries_the_owner_command_beside_the_repair_steps(self) -> None:
        self.private_dir(self.project_state, 0o755)
        self.private_dir(self.user_state, 0o500)
        self.addCleanup(self.user_state.chmod, 0o700)
        fix = self.check(self.report(), "state-dirs").to_json()["fix"]
        self.assertEqual(fix["repair_steps"], ["chmod-dir:project-state"])
        self.assertEqual(fix["owner_command"], f"chmod 700 {shlex.quote(str(self.user_state))}")

    def test_an_uninspectable_state_dir_is_unsafe_not_an_exception(self) -> None:
        blocker = self.root / "blocker"
        blocker.write_text("x")
        state = doctor.dir_state(blocker / "counterfoil")
        self.assertEqual(state.kind, "unsafe")
        self.assertIn("NotADirectoryError", state.reason)


class FingerprintKeyTests(DoctorCase):
    def key(self) -> Path:
        return self.user_state / KEY_NAME

    def test_valid_key_is_ok(self) -> None:
        self.healthy_state()
        self.assertEqual(self.check(self.report(), "fingerprint-key").status, "ok")

    def test_missing_key_fails_with_a_create_step(self) -> None:
        self.private_dir(self.user_state)
        (step,) = self.check(self.report(), "fingerprint-key").repairs
        self.assertEqual((step.id, step.target), ("create-key", str(self.key())))
        self.assertEqual((step.precondition, step.depends_on), ({"exists": False}, ()))

    def test_open_state_dir_orders_the_key_after_its_chmod(self) -> None:
        self.private_dir(self.user_state, 0o755)
        (step,) = self.check(self.report(), "fingerprint-key").repairs
        self.assertEqual(step.depends_on, ("chmod-dir:user-state",))

    def test_readable_key_fails_with_a_chmod_step(self) -> None:
        self.healthy_state()
        self.key().chmod(0o644)
        (step,) = self.check(self.report(), "fingerprint-key").repairs
        self.assertEqual((step.id, step.action), ("chmod-key", "chmod-key"))
        self.assertEqual((step.precondition["mode"], step.precondition["size"]), (0o644, 32))

    def test_report_only_key_failures(self) -> None:
        def wrong_length() -> None:
            self.key().write_bytes(b"short")
            self.key().chmod(0o600)

        def directory() -> None:
            self.key().mkdir()

        def symlink() -> None:
            (self.root / "elsewhere").write_bytes(b"k" * 32)
            self.key().symlink_to(self.root / "elsewhere")

        for prepare in (wrong_length, directory, symlink):
            with self.subTest(case=prepare.__name__):
                self.setUp()
                self.private_dir(self.user_state)
                prepare()
                check = self.check(self.report(), "fingerprint-key")
                self.assertEqual((check.status, check.repairs), ("fail", ()))

    def test_key_owned_by_another_user_is_report_only(self) -> None:
        self.healthy_state()
        key_ino = self.key().lstat().st_ino
        with patch.object(doctor, "owned_by_user", lambda info: info.st_ino != key_ino):
            check = self.check(self.report(), "fingerprint-key")
        self.assertEqual((check.status, check.repairs), ("fail", ()))
        self.assertIn("another user", check.summary)

    def test_unsafe_user_state_dir_skips_the_key(self) -> None:
        real = self.private_dir(self.root / "real")
        self.user_state.parent.mkdir(parents=True)
        self.user_state.symlink_to(real)
        self.assertEqual(self.check(self.report(), "fingerprint-key").status, "skip")

    def test_a_key_without_owner_read_is_report_only_with_a_chmod_command(self) -> None:
        self.healthy_state()
        self.key().chmod(0o200)
        self.addCleanup(self.key().chmod, 0o600)
        check = self.check(self.report(), "fingerprint-key")
        self.assertEqual((check.status, check.repairs), ("fail", ()))
        self.assertEqual(check.fix, f"chmod 600 {shlex.quote(str(self.key()))}")


class ProjectTests(DoctorCase):
    def adopt(self) -> Path:
        project = self.root / "project"
        project.mkdir()
        initialize(project)
        self.cwd = project
        return project

    def test_outside_a_project_both_skip(self) -> None:
        report = self.report()
        self.assertEqual(self.check(report, "project").status, "skip")
        self.assertEqual(self.check(report, "interrupted").status, "skip")

    def test_adopted_project_is_ok(self) -> None:
        self.adopt()
        report = self.report()
        project = self.check(report, "project")
        self.assertEqual(project.status, "ok")
        self.assertIn(METHOD_VERSION, project.summary)
        self.assertEqual(self.check(report, "interrupted").status, "ok")

    def test_edited_bridge_fails_with_init(self) -> None:
        project = self.adopt()
        (project / "AGENTS.md").write_text("edited\n")
        check = self.check(self.report(), "project")
        self.assertEqual((check.status, check.fix), ("fail", "counterfoil init ."))

    def test_old_method_fails_with_method_upgrade(self) -> None:
        project = self.adopt()
        manifest = json.loads((project / MANIFEST).read_text())
        manifest["method_version"] = "2.0.0"
        (project / MANIFEST).write_text(json.dumps(manifest, indent=2))
        check = self.check(self.report(), "project")
        self.assertEqual((check.status, check.fix), ("fail", "counterfoil method upgrade"))

    def test_setup_journal_skips_project_and_warns_with_its_owner(self) -> None:
        project = self.adopt()
        (project / SETUP_PENDING).parent.mkdir(parents=True, exist_ok=True)
        (project / SETUP_PENDING).write_text("{}")
        report = self.report()
        self.assertEqual(self.check(report, "project").status, "skip")
        interrupted = self.check(report, "interrupted")
        self.assertEqual(interrupted.status, "warn")
        self.assertIn("counterfoil setup apply", str(interrupted.fix))

    def test_adoption_journal_warns_with_init_and_is_never_replayed(self) -> None:
        project = self.adopt()
        (project / PENDING).write_text("{}")
        before = (project / PENDING).read_bytes()
        check = self.check(self.report(), "interrupted")
        self.assertEqual((check.status, check.fix), ("warn", "counterfoil init ."))
        self.assertTrue(any("never replays" in line for line in check.detail))
        self.assertEqual((project / PENDING).read_bytes(), before)


class GuardAndDigestTests(DoctorCase):
    def test_a_raising_check_becomes_a_fail_and_dependents_skip(self) -> None:
        with patch.object(doctor, "_install", side_effect=RuntimeError("boom")):
            report = self.report()
        install = self.check(report, "install")
        self.assertEqual((install.status, install.summary), ("fail", "RuntimeError: boom"))
        self.assertEqual(self.check(report, "source-drift").status, "skip")
        self.assertEqual(self.check(report, "skills").status, "skip")

    def test_digest_is_the_sha256_of_the_canonical_plan_and_is_stable(self) -> None:
        self.private_dir(self.user_state, 0o755)
        report = self.report()
        expected = hashlib.sha256(canonical([s.to_json() for s in report.plan])).hexdigest()
        self.assertEqual(report.plan_digest, expected)
        self.assertEqual(self.report().plan_digest, expected)

    def test_a_changed_precondition_changes_the_digest(self) -> None:
        self.private_dir(self.user_state, 0o755)
        first = self.report().plan_digest
        self.user_state.chmod(0o750)
        self.assertNotEqual(self.report().plan_digest, first)

    def test_no_plan_has_no_digest(self) -> None:
        self.healthy_state()
        report = self.report()
        self.assertEqual((report.plan, report.plan_digest), ((), None))
        self.assertNotIn("plan_digest", render_text(report))

    def test_a_plain_run_writes_nothing(self) -> None:
        self.claude_skills()
        self.private_dir(self.user_state, 0o755)
        project = self.root / "project"
        project.mkdir()
        initialize(project)
        self.cwd = project
        before = snapshot(self.root)
        report = self.report()
        self.assertEqual(
            [step.id for step in report.plan],
            ["place-skill:claude", "chmod-dir:user-state", "create-key"],
        )
        self.assertEqual(snapshot(self.root), before)


class RenderTests(DoctorCase):
    def test_text_lists_checks_then_the_plan_and_digest(self) -> None:
        self.private_dir(self.user_state, 0o755)
        report = self.report()
        text = render_text(report)
        for check_id in doctor.CHECK_IDS:
            self.assertIn(check_id, text)
        self.assertIn(ACCESS_NOTE, text)
        self.assertIn(f"plan_digest: {report.plan_digest}", text)
        self.assertIn(
            f"counterfoil doctor --repair --expected-digest {report.plan_digest}", text
        )
        self.assertLess(text.index("interrupted"), text.index("plan_digest"))

    def test_json_is_one_versioned_object_without_the_environment(self) -> None:
        self.private_dir(self.user_state, 0o755)
        report = self.report()
        value = to_json(report)
        self.assertEqual(value["schema"], "counterfoil-doctor-v1")
        self.assertEqual([check["id"] for check in value["checks"]], list(doctor.CHECK_IDS))
        self.assertEqual((value["plan_digest"], value["exit_code"]), (report.plan_digest, 1))
        self.assertNotIn("inputs", value)
        state_dirs = next(c for c in value["checks"] if c["id"] == "state-dirs")
        self.assertEqual(state_dirs["fix"], {"repair_steps": ["chmod-dir:user-state"]})
        self.assertIsInstance(json.dumps(value), str)

    def test_warn_never_fails_the_run(self) -> None:
        self.healthy_state()
        report = self.report()
        self.assertIn("warn", {check.status for check in report.checks})
        self.assertEqual(report_exit_code(report), 0)
        (self.user_state / KEY_NAME).unlink()
        self.assertEqual(report_exit_code(self.report()), 1)

    def test_repair_output(self) -> None:
        report = self.report()
        result = RepairResult(
            report=report,
            outcomes=(
                StepOutcome("chmod-dir:user-state", "repaired"),
                StepOutcome("create-key", "failed", "OSError: x"),
            ),
            resumed=True,
            previously_completed=("place-skill:claude",),
            journal_kept=True,
        )
        text = render_repair_text(result)
        self.assertIn("chmod-dir:user-state: repaired", text)
        self.assertIn("create-key: failed (OSError: x)", text)
        self.assertIn("place-skill:claude", text)
        self.assertIn("remaining: create-key", text)
        value = repair_to_json(result)
        self.assertEqual(value["schema"], "counterfoil-doctor-repair-result-v1")
        self.assertEqual(value["report"]["schema"], "counterfoil-doctor-v1")
        refused = RepairResult(report=report, refused="digest mismatch")
        self.assertEqual(refused.exit_code, 2)
        self.assertIn("Repair refused: digest mismatch", render_repair_text(refused))


if __name__ == "__main__":
    unittest.main()
