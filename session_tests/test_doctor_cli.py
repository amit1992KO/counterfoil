"""counterfoil doctor CLI: flags, output and exit codes 0, 1 and 2."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import doctor
from counterfoil_session.builtin_skill import load as load_builtin_skill
from counterfoil_session.cli import main
from counterfoil_session.doctor import RepairResult, StepOutcome
from counterfoil_session.repo_fingerprint import KEY_NAME, fingerprint_key
from counterfoil_session.skill_install import SkillTarget, install_skill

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


class DoctorCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / "git").chmod(0o755)
        self.user_state = self.root / "xdg" / "counterfoil"
        self.project_state = self.root / "counterfoil-state"
        environment = patch.dict(
            os.environ,
            {
                "PATH": str(bin_dir),
                "XDG_STATE_HOME": str(self.root / "xdg"),
                "COUNTERFOIL_STATE_DIR": str(self.project_state),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CODEX_HOME", None)  # restored by patch.dict
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        work = self.root / "work"
        work.mkdir()
        previous = os.getcwd()
        os.chdir(work)
        self.addCleanup(os.chdir, previous)
        for path in (self.user_state, self.project_state):
            path.mkdir(parents=True)
            path.chmod(0o700)
        fingerprint_key(self.user_state)

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_healthy_run_exits_0(self) -> None:
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 0)
        self.assertIn("Counterfoil doctor", out)
        self.assertIn(doctor.ACCESS_NOTE, out)
        self.assertNotIn("plan_digest", out)

    def test_a_failing_check_exits_1_and_prints_the_plan(self) -> None:
        (self.user_state / KEY_NAME).unlink()
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("plan_digest:", out)
        self.assertIn("counterfoil doctor --repair --expected-digest", out)

    def test_json_is_one_doctor_object(self) -> None:
        (self.user_state / KEY_NAME).unlink()
        code, out, _ = self.run_cli("doctor", "--json")
        value = json.loads(out)
        self.assertEqual(value["schema"], "counterfoil-doctor-v1")
        self.assertEqual((code, value["exit_code"]), (1, 1))

    def test_repair_without_a_digest_prints_the_plan_writes_nothing_and_exits_2(self) -> None:
        (self.user_state / KEY_NAME).unlink()
        before = snapshot(self.root)
        with patch.object(doctor, "apply_repairs") as apply:
            code, out, _ = self.run_cli("doctor", "--repair")
        apply.assert_not_called()
        self.assertEqual(code, 2)
        self.assertIn("--repair needs --expected-digest", out)
        self.assertIn("plan_digest:", out)
        self.assertEqual(snapshot(self.root), before)

    def test_expected_digest_without_repair_is_a_usage_error(self) -> None:
        code, _, err = self.run_cli("doctor", "--expected-digest", "a" * 64)
        self.assertEqual(code, 2)
        self.assertIn("only valid with --repair", err)

    def test_unknown_flag_exits_2(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            self.run_cli("doctor", "--bogus")
        self.assertEqual(caught.exception.code, 2)

    def test_repair_passes_the_digest_and_returns_the_result_exit_code(self) -> None:
        report = doctor.run_checks(cwd=Path.cwd())
        repaired = RepairResult(
            report=report, outcomes=(StepOutcome("create-key", "repaired"),)
        )
        with patch.object(doctor, "apply_repairs", return_value=repaired) as apply:
            code, out, _ = self.run_cli("doctor", "--repair", "--expected-digest", "d" * 64)
        self.assertEqual(code, 0)
        self.assertEqual(apply.call_args.args[1], "d" * 64)
        self.assertIn("create-key: repaired", out)

    def test_refused_repair_exits_2(self) -> None:
        report = doctor.run_checks(cwd=Path.cwd())
        refused = RepairResult(report=report, refused="digest does not match")
        with patch.object(doctor, "apply_repairs", return_value=refused):
            code, out, _ = self.run_cli("doctor", "--repair", "--expected-digest", "d" * 64)
        self.assertEqual(code, 2)
        self.assertIn("Repair refused: digest does not match", out)

    def test_repair_json_is_one_result_object(self) -> None:
        report = doctor.run_checks(cwd=Path.cwd())
        with patch.object(doctor, "apply_repairs", return_value=RepairResult(report=report)):
            code, out, _ = self.run_cli(
                "doctor", "--repair", "--expected-digest", "d" * 64, "--json"
            )
        self.assertEqual(json.loads(out)["schema"], "counterfoil-doctor-repair-result-v1")
        self.assertEqual(code, 0)

    def test_probe_reaches_run_checks(self) -> None:
        with patch.object(doctor, "run_checks", wraps=doctor.run_checks) as checks:
            code, _, _ = self.run_cli("doctor", "--probe")
        self.assertEqual(code, 0)
        self.assertIs(checks.call_args.kwargs["probe"], True)

    def test_state_dir_flag_selects_the_project_state_root(self) -> None:
        other = self.root / "other-state"
        other.mkdir()
        other.chmod(0o755)
        code, out, _ = self.run_cli("--state-dir", str(other), "doctor")
        self.assertEqual(code, 1)
        self.assertIn("chmod-dir:project-state", out)

    def repair_with_blocked_lock(self, make_lock: object) -> tuple[int, dict[str, object]]:
        (self.user_state / KEY_NAME).unlink()
        _, out, _ = self.run_cli("doctor", "--json")
        digest = json.loads(out)["plan_digest"]
        make_lock(self.user_state / "doctor-repair.lock")  # type: ignore[operator]
        code, out, _ = self.run_cli("doctor", "--repair", "--expected-digest", digest, "--json")
        return code, json.loads(out)

    def test_a_symlinked_lock_path_is_a_json_refusal_exiting_2(self) -> None:
        target = self.root / "victim"
        code, value = self.repair_with_blocked_lock(lambda lock: lock.symlink_to(target))
        self.assertEqual(code, 2)
        self.assertEqual(value["schema"], "counterfoil-doctor-repair-result-v1")
        self.assertTrue(value["refused"])
        self.assertFalse(target.exists())
        self.assertFalse((self.user_state / KEY_NAME).exists())

    def test_a_directory_lock_path_is_a_json_refusal_exiting_2(self) -> None:
        code, value = self.repair_with_blocked_lock(lambda lock: lock.mkdir())
        self.assertEqual(code, 2)
        self.assertTrue(value["refused"])
        self.assertFalse((self.user_state / KEY_NAME).exists())

    def test_plain_json_and_probe_runs_write_nothing_anywhere(self) -> None:
        package = self.root / "a" / "b" / "c" / "checkout"
        package.mkdir(parents=True)
        (package / "install-receipt.json").write_text('{"format": "x", "version": "0"}')
        provider = self.root / "bin" / "claude"
        provider.write_text("#!/bin/sh\nexit 1\n")
        provider.chmod(0o755)
        (self.home / ".claude").mkdir()
        skills = self.home / ".claude" / "skills"
        install_skill(load_builtin_skill(SKILL), [SkillTarget("claude", skills)])
        leftover = skills / f".{SKILL}-old-deadbeef"
        (skills / SKILL).rename(leftover)
        (self.user_state / KEY_NAME).chmod(0o644)
        with (
            patch.object(doctor, "PACKAGE_ROOT", package),
            patch.object(doctor, "_probe", return_value="fake 1.0"),
        ):
            for argv in (["doctor"], ["doctor", "--json"], ["doctor", "--probe"]):
                with self.subTest(argv=argv):
                    before = snapshot(self.root)
                    code, out, _ = self.run_cli(*argv)
                    self.assertEqual(snapshot(self.root), before)
                    self.assertTrue((leftover / "SKILL.md").is_file())
                    self.assertIn(code, (0, 1))
                    self.assertIn("plan_digest", out)
                    if argv[-1] == "--probe":
                        self.assertIn("claude --version: fake 1.0", out)

    def strict_cli(self, *argv: str) -> tuple[int, str]:
        """Run main with a strict UTF-8 stdout, as a real terminal pipe behaves."""
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="utf-8", errors="strict", write_through=True)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(list(argv))
        return code, raw.getvalue().decode("utf-8")

    def unusable_user_state(self) -> str:
        (self.home / ".claude").mkdir()
        blocker = self.root / "xdg-file"
        blocker.write_text("not a directory")
        os.environ["XDG_STATE_HOME"] = str(blocker)
        _, out, _ = self.run_cli("doctor", "--json")
        digest = json.loads(out)["plan_digest"]
        self.assertTrue(digest)
        return digest

    def test_repair_json_with_an_unusable_user_state_path_is_a_refusal_exiting_2(self) -> None:
        digest = self.unusable_user_state()
        before = snapshot(self.root)
        code, out, _ = self.run_cli("doctor", "--repair", "--expected-digest", digest, "--json")
        self.assertEqual(code, 2)
        self.assertTrue(json.loads(out)["refused"])
        self.assertEqual(snapshot(self.root), before)

    def test_repair_json_with_an_unlistable_parent_is_a_refusal_exiting_2(self) -> None:
        (self.home / ".claude").mkdir()
        parent = self.root / "locked-parent"
        parent.mkdir()
        os.environ["XDG_STATE_HOME"] = str(parent)
        parent.chmod(0)
        self.addCleanup(parent.chmod, 0o700)
        _, out, _ = self.run_cli("doctor", "--json")
        digest = json.loads(out)["plan_digest"]
        self.assertTrue(digest)
        code, out, _ = self.run_cli("doctor", "--repair", "--expected-digest", digest, "--json")
        self.assertEqual(code, 2)
        self.assertTrue(json.loads(out)["refused"])

    def test_a_surrogate_escaped_state_path_does_not_crash_the_output(self) -> None:
        os.environ["XDG_STATE_HOME"] = str(self.root / "xdg-\udcff")
        for argv in (["doctor"], ["doctor", "--json"]):
            with self.subTest(argv=argv):
                code, out = self.strict_cli(*argv)
                self.assertIn(code, (0, 1))
                if argv[-1] == "--json":
                    self.assertEqual(json.loads(out)["schema"], "counterfoil-doctor-v1")
                else:
                    self.assertIn("xdg-", out)

    def test_a_surrogate_escaped_state_path_repair_output_is_encodable(self) -> None:
        os.environ["XDG_STATE_HOME"] = str(self.root / "xdg-\udcff")
        for argv in (["--repair"], ["--repair", "--json"]):
            with self.subTest(argv=argv):
                code, out = self.strict_cli("doctor", *argv, "--expected-digest", "d" * 64)
                self.assertEqual(code, 2)
                if "--json" in argv:
                    self.assertTrue(json.loads(out)["refused"])
                else:
                    self.assertIn("Repair refused", out)

    def test_a_locked_user_state_dir_names_the_owner_command_and_no_digest(self) -> None:
        (self.home / ".claude").mkdir()
        self.user_state.chmod(0o500)
        self.addCleanup(self.user_state.chmod, 0o700)
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn(f"chmod 700 {self.user_state}", out)
        self.assertNotIn("Apply it with", out)
        self.assertNotIn("plan_digest", out)
        _, out, _ = self.run_cli("doctor", "--json")
        state_dirs = next(c for c in json.loads(out)["checks"] if c["id"] == "state-dirs")
        self.assertIn(f"chmod 700 {self.user_state}", state_dirs["fix"]["owner_command"])


if __name__ == "__main__":
    unittest.main()
