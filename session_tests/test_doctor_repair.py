"""counterfoil doctor --repair: digest gate, lock, journal, resume and untouched user state."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import doctor, doctor_repair
from counterfoil_session.builtin_skill import load as load_builtin_skill
from counterfoil_session.doctor import DoctorReport, RepairResult, RepairStep, run_checks
from counterfoil_session.doctor_repair import apply_repairs
from counterfoil_session.repo_fingerprint import KEY_NAME, _read_key, fingerprint_key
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


class RepairCase(unittest.TestCase):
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
        self.environ = {
            "PATH": str(bin_dir),
            "XDG_STATE_HOME": str(self.root / "xdg"),
            "COUNTERFOIL_STATE_DIR": str(self.project_state),
        }
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.package_root = self.root / "checkout"
        (self.package_root / "counterfoil_session").mkdir(parents=True)

    def report(self) -> DoctorReport:
        return run_checks(cwd=self.cwd, environ=self.environ, package_root=self.package_root)

    def digest(self, report: DoctorReport) -> str:
        assert report.plan_digest is not None
        return report.plan_digest

    def broken(self) -> DoctorReport:
        """A missing Claude skill, a 0755 user state dir and a missing key."""
        (self.home / ".claude").mkdir()
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o755)
        report = self.report()
        self.assertEqual(
            [step.id for step in report.plan],
            ["place-skill:claude", "chmod-dir:user-state", "create-key"],
        )
        return report

    def journal(self) -> Path:
        return self.user_state / "doctor-repair.json"

    def failing(self, report: DoctorReport) -> list[str]:
        return [check.id for check in report.checks if check.status == "fail"]

    def outcomes(self, result: RepairResult) -> list[tuple[str, str]]:
        return [(o.step_id, o.outcome) for o in result.outcomes]


class ApplyTests(RepairCase):
    def test_right_digest_repairs_everything_and_removes_the_journal(self) -> None:
        report = self.broken()
        result = apply_repairs(report, self.digest(report))
        self.assertIsNone(result.refused)
        self.assertEqual(
            self.outcomes(result),
            [
                ("place-skill:claude", "repaired"),
                ("chmod-dir:user-state", "repaired"),
                ("create-key", "repaired"),
            ],
        )
        self.assertEqual(self.failing(result.report), [])
        self.assertEqual(result.exit_code, 0)
        self.assertFalse(self.journal().exists())
        self.assertFalse(result.journal_kept)
        self.assertEqual(stat.S_IMODE(self.user_state.stat().st_mode), 0o700)
        self.assertEqual(len(_read_key(self.user_state / KEY_NAME)), 32)
        skill = self.home / ".claude" / "skills" / SKILL / "SKILL.md"
        self.assertEqual(skill.read_bytes(), load_builtin_skill(SKILL).data)

    def test_doctor_apply_repairs_delegates_here(self) -> None:
        report = self.broken()
        result = doctor.apply_repairs(report, self.digest(report))
        self.assertIsInstance(result, RepairResult)
        self.assertIsNone(result.refused)

    def test_wrong_or_empty_digest_writes_nothing_and_exits_2(self) -> None:
        report = self.broken()
        before = snapshot(self.root)
        for digest in ("0" * 64, ""):
            with self.subTest(digest=digest):
                result = apply_repairs(report, digest)
                self.assertIsNotNone(result.refused)
                self.assertEqual(result.exit_code, 2)
                self.assertEqual(result.outcomes, ())
                self.assertEqual(snapshot(self.root), before)

    def test_nothing_to_repair_is_refused(self) -> None:
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        fingerprint_key(self.user_state)
        report = self.report()
        self.assertIsNone(report.plan_digest)
        self.assertEqual(apply_repairs(report, "0" * 64).exit_code, 2)

    def test_a_held_lock_refuses_with_exit_2(self) -> None:
        report = self.broken()
        descriptor = os.open(
            self.user_state / "doctor-repair.lock", os.O_RDWR | os.O_CREAT, 0o600
        )
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        result = apply_repairs(report, self.digest(report))
        self.assertEqual(result.refused, "another doctor repair is running")
        self.assertEqual(result.exit_code, 2)
        self.assertFalse((self.home / ".claude" / "skills").exists())

    def test_a_failed_step_skips_its_dependents_and_keeps_the_journal(self) -> None:
        report = self.broken()
        real = doctor_repair.apply_step

        def failing(step: RepairStep) -> None:
            if step.action == "chmod-dir":
                raise OSError("read-only file system")
            real(step)

        with patch.object(doctor_repair, "apply_step", failing):
            result = apply_repairs(report, self.digest(report))
        self.assertEqual(
            self.outcomes(result),
            [
                ("place-skill:claude", "repaired"),
                ("chmod-dir:user-state", "failed"),
                ("create-key", "skipped"),
            ],
        )
        self.assertEqual(result.outcomes[1].reason, "OSError: read-only file system")
        self.assertIn("chmod-dir:user-state", result.outcomes[2].reason or "")
        self.assertFalse((self.user_state / KEY_NAME).exists())
        self.assertTrue(result.journal_kept)
        self.assertTrue(self.journal().exists())
        self.assertEqual(result.exit_code, 1)

    def test_repair_sweeps_a_pristine_leftover_and_keeps_an_edited_one(self) -> None:
        (self.home / ".claude").mkdir()
        skills = self.home / ".claude" / "skills"
        target = SkillTarget("claude", skills)
        skill = load_builtin_skill(SKILL)
        install_skill(skill, [target])
        pristine = skills / f".{SKILL}-old-deadbeef"
        (skills / SKILL).rename(pristine)
        install_skill(skill, [target])
        edited = skills / f".{SKILL}-mine"
        (skills / SKILL).rename(edited)
        (edited / "SKILL.md").write_bytes(b"edited by user\n")
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        fingerprint_key(self.user_state)
        report = self.report()
        self.assertEqual([s.id for s in report.plan], ["place-skill:claude"])
        result = apply_repairs(report, self.digest(report))
        self.assertEqual(self.outcomes(result), [("place-skill:claude", "repaired")])
        self.assertFalse(pristine.exists())
        self.assertEqual((edited / "SKILL.md").read_bytes(), b"edited by user\n")
        self.assertEqual((skills / SKILL / "SKILL.md").read_bytes(), skill.data)


class ResumeTests(RepairCase):
    def test_an_interrupted_repair_resumes_with_the_same_digest(self) -> None:
        report = self.broken()
        digest = self.digest(report)
        real = doctor_repair.apply_step
        calls: list[str] = []

        def interrupted(step: RepairStep) -> None:
            calls.append(step.id)
            if len(calls) == 2:
                raise KeyboardInterrupt
            real(step)

        with patch.object(doctor_repair, "apply_step", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                apply_repairs(report, digest)
        journal = json.loads(self.journal().read_text())
        self.assertEqual(journal["schema"], "counterfoil-doctor-repair-v1")
        self.assertEqual(journal["plan_digest"], digest)
        self.assertEqual(journal["completed"], ["place-skill:claude"])
        self.assertEqual(stat.S_IMODE(self.journal().stat().st_mode), 0o600)

        second = self.report()
        self.assertNotEqual(second.plan_digest, digest)
        result = apply_repairs(second, digest)
        self.assertTrue(result.resumed)
        self.assertEqual(result.previously_completed, ("place-skill:claude",))
        self.assertEqual(
            self.outcomes(result),
            [
                ("place-skill:claude", "already-done"),
                ("chmod-dir:user-state", "repaired"),
                ("create-key", "repaired"),
            ],
        )
        self.assertFalse(self.journal().exists())
        self.assertEqual(self.failing(result.report), [])

    def test_a_stale_journal_is_ignored_and_replaced(self) -> None:
        report = self.broken()
        digest = self.digest(report)
        stale = {
            "schema": "counterfoil-doctor-repair-v1",
            "plan_digest": "f" * 64,
            "started_at": "2026-01-01T00:00:00+00:00",
            "plan": [],
            "completed": ["old-step"],
        }
        self.journal().write_text(json.dumps(stale))
        seen: list[str] = []
        real = doctor_repair.run_step

        def observing(step: RepairStep) -> doctor.StepOutcome:
            seen.append(json.loads(self.journal().read_text())["plan_digest"])
            return real(step)

        with patch.object(doctor_repair, "run_step", observing):
            result = apply_repairs(report, digest)
        self.assertTrue(result.stale_journal)
        self.assertFalse(result.resumed)
        self.assertEqual(result.previously_completed, ())
        self.assertEqual(set(seen), {digest})
        self.assertFalse(self.journal().exists())

    def test_a_journal_whose_plan_does_not_hash_to_its_digest_is_refused(self) -> None:
        report = self.broken()
        forged = {
            "schema": "counterfoil-doctor-repair-v1",
            "plan_digest": "a" * 64,
            "started_at": "2026-01-01T00:00:00+00:00",
            "plan": [step.to_json() for step in report.plan],
            "completed": [],
        }
        self.journal().write_text(json.dumps(forged))
        result = apply_repairs(report, "a" * 64)
        self.assertEqual(result.exit_code, 2)
        self.assertFalse((self.home / ".claude" / "skills").exists())

    def forged_journal(self, steps: list[RepairStep]) -> str:
        digest = doctor.plan_digest(tuple(steps))
        assert digest is not None
        self.user_state.mkdir(parents=True, exist_ok=True)
        self.user_state.chmod(0o700)
        self.journal().write_text(
            json.dumps(
                {
                    "schema": "counterfoil-doctor-repair-v1",
                    "plan_digest": digest,
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "plan": [step.to_json() for step in steps],
                    "completed": [],
                }
            )
        )
        return digest

    def test_a_journal_plan_aiming_outside_the_current_inputs_is_refused(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        outside.chmod(0o755)
        skill = self.root / "outside-skills" / SKILL
        cases = {
            "chmod-dir": RepairStep(
                "chmod-dir:user-state",
                "state-dirs",
                "chmod-dir",
                str(outside),
                doctor.identity(outside.lstat()),
            ),
            "place-skill": RepairStep(
                "place-skill:claude",
                "skills",
                "place-skill",
                str(skill),
                {"provider": "claude", "planned": "installed"},
            ),
            "create-key": RepairStep(
                "create-key", "fingerprint-key", "create-key", str(outside / KEY_NAME), {}
            ),
        }
        for name, step in cases.items():
            with self.subTest(name):
                digest = self.forged_journal([step])
                report = self.report()
                before = snapshot(self.root)
                result = apply_repairs(report, digest)
                self.assertIn("would not plan", result.refused or "")
                self.assertEqual(result.exit_code, 2)
                self.assertEqual(result.outcomes, ())
                self.assertEqual(snapshot(self.root), before)
                self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o755)


class SafetyTests(RepairCase):
    def test_a_changed_precondition_is_reported_and_not_written(self) -> None:
        (self.home / ".claude").mkdir()
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        key = self.user_state / KEY_NAME
        fingerprint_key(self.user_state)
        key.chmod(0o644)
        report = self.report()
        self.assertEqual([s.id for s in report.plan], ["place-skill:claude", "chmod-key"])
        key_bytes = key.read_bytes()
        real = doctor_repair.run_step

        def tamper(step: RepairStep) -> doctor.StepOutcome:
            if step.id == "chmod-key":
                key.chmod(0o640)
            return real(step)

        with patch.object(doctor_repair, "run_step", tamper):
            result = apply_repairs(report, self.digest(report))
        self.assertEqual(
            self.outcomes(result),
            [("place-skill:claude", "repaired"), ("chmod-key", "changed-since-plan")],
        )
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o640)
        self.assertEqual(key.read_bytes(), key_bytes)
        self.assertTrue(result.journal_kept)
        self.assertEqual(result.exit_code, 1)

    def test_user_owned_and_unsafe_state_is_left_byte_for_byte(self) -> None:
        real_state = self.root / "real-state"
        real_state.mkdir()
        real_state.chmod(0o755)
        self.project_state.symlink_to(real_state)
        claude_skills = self.home / ".claude" / "skills"
        (self.home / ".claude").mkdir()
        install_skill(load_builtin_skill(SKILL), [SkillTarget("claude", claude_skills)])
        (claude_skills / SKILL / "SKILL.md").write_bytes(b"my edits\n")
        codex = self.home / ".codex" / "skills" / SKILL
        codex.mkdir(parents=True)
        (codex / "SKILL.md").write_bytes(b"mine\n")
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o755)
        fingerprint_key(self.user_state)
        key = self.user_state / KEY_NAME
        key_ino = key.lstat().st_ino

        def kept() -> tuple[object, ...]:
            return (
                snapshot(self.home / ".claude"),
                snapshot(self.home / ".codex"),
                real_state.lstat().st_mode,
                os.readlink(self.project_state),
                key.lstat().st_mode,
                key.read_bytes(),
            )

        with patch.object(doctor, "owned_by_user", lambda info: info.st_ino != key_ino):
            report = self.report()
            self.assertEqual([s.id for s in report.plan], ["chmod-dir:user-state"])
            before = kept()
            result = apply_repairs(report, self.digest(report))
        self.assertEqual(self.outcomes(result), [("chmod-dir:user-state", "repaired")])
        self.assertEqual(kept(), before)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("fingerprint-key", self.failing(result.report))

    def test_a_dir_swapped_after_the_precondition_check_is_not_chmodded(self) -> None:
        self.project_state.mkdir()
        self.project_state.chmod(0o755)
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        fingerprint_key(self.user_state)
        report = self.report()
        self.assertEqual([s.id for s in report.plan], ["chmod-dir:project-state"])
        aside = self.root / "aside"
        real = doctor_repair.precondition_problem

        def swapping(step: RepairStep) -> str | None:
            problem = real(step)
            self.project_state.rename(aside)
            self.project_state.mkdir()
            self.project_state.chmod(0o755)
            return problem

        with patch.object(doctor_repair, "precondition_problem", swapping):
            result = apply_repairs(report, self.digest(report))
        self.assertEqual(self.outcomes(result), [("chmod-dir:project-state", "failed")])
        self.assertIn("changed while it was being opened", result.outcomes[0].reason or "")
        self.assertEqual(stat.S_IMODE(self.project_state.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(aside.stat().st_mode), 0o755)

    def test_a_resumed_step_whose_target_changed_since_the_plan_is_not_applied(self) -> None:
        (self.home / ".claude").mkdir()
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        fingerprint_key(self.user_state)
        key = self.user_state / KEY_NAME
        key.chmod(0o644)
        self.addCleanup(key.chmod, 0o600)
        report = self.report()
        digest = self.digest(report)
        real = doctor_repair.apply_step

        def interrupted(step: RepairStep) -> None:
            if step.action == "chmod-key":
                raise KeyboardInterrupt
            real(step)

        with patch.object(doctor_repair, "apply_step", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                apply_repairs(report, digest)
        key.chmod(0o640)  # changed while the repair was interrupted
        second = self.report()
        self.assertNotEqual(second.plan_digest, digest)
        result = apply_repairs(second, digest)
        self.assertTrue(result.resumed)
        self.assertEqual(
            self.outcomes(result),
            [("place-skill:claude", "already-done"), ("chmod-key", "changed-since-plan")],
        )
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o640)
        self.assertTrue(result.journal_kept)
        self.assertTrue(self.journal().exists())


class LockAndJournalFailureTests(RepairCase):
    def refused_for_lock(self, make_lock: Callable[[Path], None]) -> None:
        report = self.broken()
        make_lock(self.user_state / "doctor-repair.lock")
        result = apply_repairs(report, self.digest(report))
        self.assertTrue(result.refused)
        self.assertNotIn("\n", result.refused or "")
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.outcomes, ())
        self.assertFalse((self.home / ".claude" / "skills").exists())
        self.assertFalse((self.root / "elsewhere").exists())

    def test_a_symlinked_lock_path_is_refused(self) -> None:
        self.refused_for_lock(lambda lock: lock.symlink_to(self.root / "elsewhere"))

    def test_a_directory_lock_path_is_refused(self) -> None:
        self.refused_for_lock(lambda lock: lock.mkdir())

    def test_an_oserror_on_the_first_journal_write_is_a_refusal(self) -> None:
        report = self.broken()
        with patch.object(doctor_repair, "write_journal", side_effect=OSError("disk full")):
            result = apply_repairs(report, self.digest(report))
        self.assertIn("disk full", result.refused or "")
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.outcomes, ())

    def test_a_step_journal_write_failure_continues_and_keeps_the_journal(self) -> None:
        report = self.broken()
        real = doctor_repair.write_journal
        calls: list[int] = []

        def flaky(*args: object) -> None:
            calls.append(1)
            if len(calls) > 1:
                raise OSError("disk full")
            real(*args)  # type: ignore[arg-type]

        with patch.object(doctor_repair, "write_journal", flaky):
            result = apply_repairs(report, self.digest(report))
        self.assertIsNone(result.refused)
        self.assertEqual([o for _, o in self.outcomes(result)], ["repaired"] * 3)
        self.assertTrue(result.journal_kept)
        self.assertIn("disk full", result.journal_error or "")
        self.assertEqual(self.failing(result.report), [])
        self.assertTrue(self.journal().exists())

    def test_an_unlink_failure_is_recorded_not_raised(self) -> None:
        report = self.broken()
        real = os.unlink

        def failing(path: object, *args: object, **kwargs: object) -> None:
            if path == "doctor-repair.json":
                raise OSError("busy")
            real(path, *args, **kwargs)  # type: ignore[arg-type]

        with patch.object(doctor_repair.os, "unlink", failing):
            result = apply_repairs(report, self.digest(report))
        self.assertIsNone(result.refused)
        self.assertTrue(result.journal_kept)
        self.assertIn("busy", result.journal_error or "")
        self.assertEqual(self.failing(result.report), [])

    def test_a_fifo_journal_is_reported_unreadable_without_blocking(self) -> None:
        self.user_state.mkdir(parents=True)
        os.mkfifo(self.journal())
        self.assertEqual(doctor_repair.read_journal(self.journal()), (None, True))


class ModeTests(RepairCase):
    def key_only(self, mode: int) -> Path:
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        fingerprint_key(self.user_state)
        key = self.user_state / KEY_NAME
        key.chmod(mode)
        self.addCleanup(key.chmod, 0o600)
        return key

    def test_a_readable_key_never_gains_owner_bits(self) -> None:
        key = self.key_only(0o444)
        report = self.report()
        self.assertEqual([s.id for s in report.plan], ["chmod-key"])
        result = apply_repairs(report, self.digest(report))
        self.assertEqual(self.outcomes(result), [("chmod-key", "repaired")])
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o400)
        self.assertEqual(len(_read_key(key)), 32)
        self.assertEqual(self.failing(result.report), [])

    def test_a_key_the_owner_cannot_read_is_report_only(self) -> None:
        self.key_only(0o044)
        report = self.report()
        self.assertEqual(report.plan, ())
        (check,) = [c for c in report.checks if c.id == "fingerprint-key"]
        self.assertEqual(check.status, "fail")
        self.assertIsInstance(check.fix, str)
        self.assertIn("chmod 600", str(check.fix))
        self.assertIn(str(self.user_state / KEY_NAME), str(check.fix))

    def test_a_dir_the_owner_cannot_use_is_report_only(self) -> None:
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o070)
        self.addCleanup(self.user_state.chmod, 0o700)
        report = self.report()
        self.assertNotIn("chmod-dir:user-state", [s.id for s in report.plan])
        (check,) = [c for c in report.checks if c.id == "state-dirs"]
        self.assertEqual(check.status, "fail")
        self.assertIn("chmod 700", str(check.fix))

    def test_a_group_readable_dir_becomes_owner_only(self) -> None:
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o750)
        fingerprint_key(self.user_state)
        report = self.report()
        result = apply_repairs(report, self.digest(report))
        self.assertEqual(stat.S_IMODE(self.user_state.stat().st_mode), 0o700)
        self.assertEqual(self.failing(result.report), [])


class PlanningTests(RepairCase):
    def fake_provider(self) -> doctor.Runner:
        provider = self.root / "bin" / "claude"
        provider.write_text("#!/bin/sh\nexit 1\n")
        provider.chmod(0o755)

        def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            return subprocess.CompletedProcess(command, 0, b"claude 9.9\n", b"")

        return runner

    def test_the_post_repair_report_keeps_probe_output_and_the_digest(self) -> None:
        runner = self.fake_provider()
        (self.home / ".claude").mkdir()
        plain = run_checks(cwd=self.cwd, environ=self.environ, package_root=self.package_root)
        probed = run_checks(
            cwd=self.cwd,
            environ=self.environ,
            package_root=self.package_root,
            probe=True,
            runner=runner,
        )
        self.assertEqual(plain.plan_digest, probed.plan_digest)
        result = apply_repairs(probed, self.digest(probed))
        detail = " ".join(line for check in result.report.checks for line in check.detail)
        self.assertIn("claude --version: claude 9.9", detail)

    def test_a_surrogate_escaped_state_path_never_raises(self) -> None:
        environ = {**self.environ, "XDG_STATE_HOME": str(self.root / "xdg-\udcff")}
        report = run_checks(cwd=self.cwd, environ=environ, package_root=self.package_root)
        self.assertIn("create-key", [s.id for s in report.plan])
        self.assertEqual(len(self.digest(report)), 64)

    def test_run_checks_survives_a_plan_that_cannot_be_hashed(self) -> None:
        with patch.object(doctor, "plan_digest", side_effect=ValueError("bad plan")):
            report = self.report()
        self.assertEqual(report.plan, ())
        self.assertIsNone(report.plan_digest)


class RobustnessTests(RepairCase):
    def write_plan_journal(self, plan: list[dict[str, object]], digest: str) -> None:
        self.user_state.mkdir(parents=True, exist_ok=True)
        self.user_state.chmod(0o700)
        text = json.dumps(
            {
                "schema": "counterfoil-doctor-repair-v1",
                "plan_digest": digest,
                "started_at": "2026-01-01T00:00:00+00:00",
                "plan": plan,
                "completed": [],
            }
        )
        self.journal().write_text(text.replace('"@@NAN@@"', "NaN"))

    def test_a_journal_step_holding_nan_is_a_refusal_not_an_exception(self) -> None:
        report = self.broken()
        plan = [step.to_json() for step in report.plan]
        plan[0]["precondition"] = {"planned": "@@NAN@@"}
        self.write_plan_journal(plan, "a" * 64)
        result = apply_repairs(report, "a" * 64)
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.outcomes, ())
        self.assertFalse((self.home / ".claude" / "skills").exists())

    def test_a_journal_step_holding_a_lone_surrogate_is_a_refusal(self) -> None:
        report = self.broken()
        plan = [step.to_json() for step in report.plan]
        plan[0]["target"] = "\ud800"
        self.write_plan_journal(plan, "a" * 64)
        result = apply_repairs(report, "a" * 64)
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.outcomes, ())

    def test_write_journal_encodes_a_surrogate_escaped_path(self) -> None:
        self.user_state.mkdir(parents=True)
        descriptor = os.open(self.user_state, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, descriptor)
        doctor_repair.write_journal(descriptor, {"plan": [{"target": "/x-\udcff"}]})
        loaded = json.loads(self.journal().read_bytes())
        self.assertEqual(loaded["plan"][0]["target"], "/x-\udcff")

    encode_error = UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates not allowed")

    def test_a_valueerror_on_the_first_journal_write_is_a_refusal(self) -> None:
        report = self.broken()
        with patch.object(doctor_repair, "write_journal", side_effect=self.encode_error):
            result = apply_repairs(report, self.digest(report))
        self.assertEqual(result.exit_code, 2)
        self.assertIn("cannot write the repair journal", result.refused or "")

    def test_a_valueerror_on_a_step_journal_write_is_recorded_not_raised(self) -> None:
        report = self.broken()
        real = doctor_repair.write_journal
        calls: list[int] = []

        def later(*args: object) -> None:
            calls.append(1)
            if len(calls) > 1:
                raise self.encode_error
            real(*args)  # type: ignore[arg-type]

        with patch.object(doctor_repair, "write_journal", later):
            result = apply_repairs(report, self.digest(report))
        self.assertIsNone(result.refused)
        self.assertTrue(result.journal_kept)
        self.assertIn("cannot update the repair journal", result.journal_error or "")

    def resume_forged(self, step: RepairStep) -> RepairResult:
        digest = doctor.plan_digest((step,))
        assert digest is not None
        self.write_plan_journal([step.to_json()], digest)
        return apply_repairs(self.report(), digest)

    def test_a_resumed_chmod_dir_on_a_dir_with_incomplete_owner_bits_is_not_applied(
        self,
    ) -> None:
        self.project_state.mkdir()
        self.project_state.chmod(0o670)
        self.addCleanup(self.project_state.chmod, 0o700)
        step = RepairStep(
            "chmod-dir:project-state",
            "state-dirs",
            "chmod-dir",
            str(self.project_state),
            doctor.identity(self.project_state.lstat()),
        )
        result = self.resume_forged(step)
        self.assertEqual(
            self.outcomes(result), [("chmod-dir:project-state", "changed-since-plan")]
        )
        self.assertEqual(stat.S_IMODE(self.project_state.stat().st_mode), 0o670)

    def test_a_resumed_chmod_key_on_a_key_without_owner_read_is_not_applied(self) -> None:
        self.user_state.mkdir(parents=True)
        self.user_state.chmod(0o700)
        fingerprint_key(self.user_state)
        key = self.user_state / KEY_NAME
        key.chmod(0o200)
        self.addCleanup(key.chmod, 0o600)
        step = RepairStep(
            "chmod-key",
            "fingerprint-key",
            "chmod-key",
            str(key),
            {**doctor.identity(key.lstat()), "size": key.stat().st_size},
        )
        result = self.resume_forged(step)
        self.assertEqual(self.outcomes(result), [("chmod-key", "changed-since-plan")])
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o200)

    def test_refusals_keep_the_callers_probe_flag(self) -> None:
        report = self.broken()
        probed = replace(report, inputs=replace(report.inputs, probe=True))
        refusals = [apply_repairs(probed, "b" * 64)]
        real = doctor_repair.write_journal
        with patch.object(doctor_repair, "write_journal", side_effect=OSError("full")):
            refusals.append(apply_repairs(probed, self.digest(probed)))
        self.assertEqual(real, doctor_repair.write_journal)
        for result in refusals:
            with self.subTest(refused=result.refused):
                self.assertTrue(result.refused)
                self.assertTrue(result.report.inputs.probe)

    def test_an_uninspectable_user_state_dir_is_a_refusal(self) -> None:
        (self.home / ".claude").mkdir()
        blocker = self.root / "blocker"
        blocker.write_text("x")
        environ = {**self.environ, "XDG_STATE_HOME": str(blocker)}
        report = run_checks(cwd=self.cwd, environ=environ, package_root=self.package_root)
        result = apply_repairs(report, self.digest(report))
        self.assertEqual(result.exit_code, 2)
        self.assertTrue(result.refused)
        self.assertFalse((self.home / ".claude" / "skills").exists())


if __name__ == "__main__":
    unittest.main()
