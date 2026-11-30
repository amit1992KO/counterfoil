"""Placing Counterfoil's bundled skill in provider skills directories without clobbering."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.builtin_skill import BuiltinSkill
from counterfoil_session.builtin_skill import load as load_builtin_skill
from counterfoil_session.skill_install import (
    MARKER_NAME,
    MARKER_SCHEMA,
    SkillTarget,
    install_skill,
    place_skills,
    plan_skill,
    skill_targets,
    summary_lines,
)

NAME = "counterfoil-work-session"


def older(skill: BuiltinSkill) -> BuiltinSkill:
    data = b"---\nname: counterfoil-work-session\n---\nAn older bundled copy.\n"
    return BuiltinSkill(skill.name, "0", data, hashlib.sha256(data).hexdigest())


class SkillCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.skills = self.root / "claude" / "skills"
        self.skills.parent.mkdir()
        self.skill = load_builtin_skill(NAME)
        self.target = SkillTarget("claude", self.skills)

    def run_once(self, skill: BuiltinSkill | None = None):
        (result,) = install_skill(skill or self.skill, [self.target])
        return result

    def tree(self) -> dict[str, bytes]:
        base = self.skills / NAME
        return {p.name: p.read_bytes() for p in sorted(base.iterdir())}


class OutcomeTests(SkillCase):
    def test_absent_target_is_installed_with_exact_bytes_and_marker(self) -> None:
        result = self.run_once()
        self.assertEqual(result.outcome, "installed")
        self.assertEqual(result.sha256, self.skill.sha256)
        self.assertEqual(result.path, str(self.skills / NAME))
        files = self.tree()
        self.assertEqual(files["SKILL.md"], self.skill.data)
        marker = json.loads(files[MARKER_NAME])
        self.assertEqual(
            marker,
            {
                "schema": MARKER_SCHEMA,
                "name": NAME,
                "version": "1",
                "sha256": self.skill.sha256,
            },
        )
        self.assertEqual(stat.S_IMODE((self.skills / NAME / "SKILL.md").stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((self.skills / NAME).stat().st_mode), 0o755)
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])  # no leftovers

    def test_rerun_is_unchanged_and_writes_nothing(self) -> None:
        self.run_once()
        files = [self.skills / NAME / "SKILL.md", self.skills / NAME / MARKER_NAME]
        before = [f.stat().st_mtime_ns for f in files]
        listing = sorted(p.name for p in self.skills.iterdir())
        result = self.run_once()
        self.assertEqual(result.outcome, "unchanged")
        self.assertEqual([f.stat().st_mtime_ns for f in files], before)
        self.assertEqual(sorted(p.name for p in self.skills.iterdir()), listing)
        self.assertEqual(
            sorted(p.name for p in (self.skills / NAME).iterdir()),
            sorted(["SKILL.md", MARKER_NAME]),
        )

    def test_older_managed_copy_is_updated(self) -> None:
        self.run_once(older(self.skill))
        result = self.run_once()
        self.assertEqual(result.outcome, "updated")
        self.assertEqual(self.tree()["SKILL.md"], self.skill.data)
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])

    def test_locally_edited_copy_is_left_alone(self) -> None:
        self.run_once(older(self.skill))
        edited = b"my own edits\n"
        (self.skills / NAME / "SKILL.md").write_bytes(edited)
        result = self.run_once()
        self.assertEqual(result.outcome, "locally-modified")
        self.assertEqual(result.sha256, hashlib.sha256(edited).hexdigest())
        self.assertEqual(self.tree()["SKILL.md"], edited)

    def test_user_skill_without_marker_is_a_conflict(self) -> None:
        user = self.skills / NAME
        user.mkdir(parents=True)
        (user / "SKILL.md").write_bytes(b"user owned\n")
        result = self.run_once()
        self.assertEqual(result.outcome, "conflict")
        self.assertEqual(self.tree(), {"SKILL.md": b"user owned\n"})

    def test_invalid_marker_is_a_conflict(self) -> None:
        user = self.skills / NAME
        user.mkdir(parents=True)
        (user / "SKILL.md").write_bytes(b"x\n")
        (user / MARKER_NAME).write_text(json.dumps({"schema": "other", "name": NAME}))
        self.assertEqual(self.run_once().outcome, "conflict")

    def test_symlinked_target_and_file_target_are_conflicts(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.skills.mkdir()
        (self.skills / NAME).symlink_to(elsewhere)
        self.assertEqual(self.run_once().outcome, "conflict")
        self.assertEqual(list(elsewhere.iterdir()), [])
        (self.skills / NAME).unlink()
        (self.skills / NAME).write_text("a file")
        self.assertEqual(self.run_once().outcome, "conflict")
        self.assertEqual((self.skills / NAME).read_text(), "a file")

    def test_symlinked_skills_root_is_a_conflict(self) -> None:
        real = self.root / "real-skills"
        real.mkdir()
        self.skills.symlink_to(real)
        self.assertEqual(self.run_once().outcome, "conflict")
        self.assertEqual(list(real.iterdir()), [])

    def test_missing_skills_dir_is_created_under_an_existing_config_dir(self) -> None:
        self.assertFalse(self.skills.exists())
        self.assertEqual(self.run_once().outcome, "installed")
        self.assertEqual(stat.S_IMODE(self.skills.stat().st_mode), 0o755)

    def test_absent_provider_is_reported_without_writing(self) -> None:
        (result,) = install_skill(self.skill, [SkillTarget("codex", None, "no ~/.codex")])
        self.assertEqual(
            (result.outcome, result.path, result.reason),
            ("provider-absent", None, "no ~/.codex"),
        )

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unwritable_root_is_an_error_not_an_exception(self) -> None:
        self.skills.mkdir()
        self.skills.chmod(0o555)
        self.addCleanup(self.skills.chmod, 0o755)
        result = self.run_once()
        self.assertEqual(result.outcome, "error")
        self.assertTrue(result.reason)


class OwnershipTests(SkillCase):
    def test_user_file_added_to_older_copy_blocks_the_update(self) -> None:
        self.run_once(older(self.skill))
        notes = self.skills / NAME / "references" / "my-notes.md"
        notes.parent.mkdir()
        notes.write_text("mine")
        result = self.run_once()
        self.assertEqual(result.outcome, "locally-modified")
        self.assertIn("references", result.reason or "")
        self.assertEqual(notes.read_text(), "mine")
        skill_file = self.skills / NAME / "SKILL.md"
        self.assertEqual(skill_file.read_bytes(), older(self.skill).data)

    def test_user_file_added_to_current_copy_is_not_unchanged(self) -> None:
        self.run_once()
        (self.skills / NAME / "extra.txt").write_text("mine")
        result = self.run_once()
        self.assertEqual(result.outcome, "locally-modified")
        self.assertEqual((self.skills / NAME / "extra.txt").read_text(), "mine")

    def test_symlinked_skill_file_is_not_owned(self) -> None:
        self.run_once(older(self.skill))
        real = self.root / "real.md"
        real.write_bytes(older(self.skill).data)
        (self.skills / NAME / "SKILL.md").unlink()
        (self.skills / NAME / "SKILL.md").symlink_to(real)
        self.assertEqual(self.run_once().outcome, "locally-modified")
        self.assertEqual(real.read_bytes(), older(self.skill).data)

    def test_edit_reason_names_skill_md(self) -> None:
        self.run_once(older(self.skill))
        (self.skills / NAME / "SKILL.md").write_bytes(b"edited\n")
        self.assertIn("SKILL.md", self.run_once().reason or "")

    def test_target_replaced_during_update_is_not_swapped(self) -> None:
        self.run_once(older(self.skill))
        from counterfoil_session import skill_install

        real_stage = skill_install._stage

        def stage_then_add_file(root, skill):
            staged = real_stage(root, skill)
            (self.skills / NAME / "late.txt").write_text("mine")
            return staged

        with patch.object(skill_install, "_stage", stage_then_add_file):
            result = self.run_once()
        self.assertEqual(result.outcome, "locally-modified")
        self.assertEqual((self.skills / NAME / "late.txt").read_text(), "mine")
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])


class FailureTests(SkillCase):
    def test_hostile_marker_does_not_raise(self) -> None:
        user = self.skills / NAME
        user.mkdir(parents=True)
        (user / "SKILL.md").write_bytes(b"x\n")
        (user / MARKER_NAME).write_text("[" * 200000)
        self.assertIn(self.run_once().outcome, ("conflict", "error"))
        self.assertEqual((user / "SKILL.md").read_bytes(), b"x\n")

    def test_unexpected_exception_becomes_a_bounded_error(self) -> None:
        from counterfoil_session import skill_install

        with patch.object(skill_install, "_place", side_effect=RuntimeError("x" * 500)):
            result = self.run_once()
        self.assertEqual(result.outcome, "error")
        self.assertTrue((result.reason or "").startswith("RuntimeError: xxx"))
        self.assertLessEqual(len(result.reason or ""), 200)

    def test_old_copy_removal_failure_still_reports_updated(self) -> None:
        self.run_once(older(self.skill))
        real_rmtree = shutil.rmtree

        def rmtree(path, *args, **kwargs):
            if ".counterfoil-work-session-old-" in str(path):
                raise OSError("busy")
            return real_rmtree(path, *args, **kwargs)

        with patch("shutil.rmtree", rmtree):
            result = self.run_once()
        self.assertEqual(result.outcome, "updated")
        self.assertEqual(result.sha256, self.skill.sha256)
        self.assertIn("previous copy could not be removed", result.reason or "")
        self.assertEqual(self.tree()["SKILL.md"], self.skill.data)

    def test_file_added_during_the_swap_is_kept_not_deleted(self) -> None:
        from counterfoil_session import skill_install

        self.run_once(older(self.skill))
        source = self.skills / NAME
        real_rename = os.rename

        def rename(src, dst, *args, **kwargs):
            if Path(src) == source and ".counterfoil-work-session-old-" in str(dst):
                (source / "user-notes.md").write_text("mine")
            return real_rename(src, dst, *args, **kwargs)

        with patch.object(skill_install.os, "rename", rename):
            result = self.run_once()
        self.assertEqual(result.outcome, "updated")
        self.assertEqual(result.sha256, self.skill.sha256)
        self.assertIn("previous copy kept at", result.reason or "")
        self.assertIn("it changed during the update", result.reason or "")
        kept = [
            p
            for p in self.skills.iterdir()
            if p.name.startswith(".counterfoil-work-session-old-")
        ]
        self.assertEqual(len(kept), 1)
        self.assertIn(str(kept[0]), result.reason or "")
        self.assertEqual((kept[0] / "user-notes.md").read_text(), "mine")
        self.assertEqual(self.tree()["SKILL.md"], self.skill.data)

    def test_target_appearing_before_rename_is_a_conflict(self) -> None:
        from counterfoil_session import skill_install

        real_stage = skill_install._stage

        def stage_then_create_target(root, skill):
            staged = real_stage(root, skill)
            (root / skill.name).mkdir()
            return staged

        with patch.object(skill_install, "_stage", stage_then_create_target):
            result = self.run_once()
        self.assertEqual(result.outcome, "conflict")
        self.assertEqual(list((self.skills / NAME).iterdir()), [])
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])


class RecoveryTests(SkillCase):
    def marked_leftover(self, name: str, *, edit: bool = False) -> Path:
        self.run_once(older(self.skill))
        leftover = self.skills / name
        (self.skills / NAME).rename(leftover)
        if edit:
            (leftover / "SKILL.md").write_bytes(b"edited by user\n")
        return leftover

    def test_edited_copy_renamed_by_user_survives_an_install(self) -> None:
        kept = self.marked_leftover(f".{NAME}-mine", edit=True)
        self.assertEqual(self.run_once().outcome, "installed")
        self.assertEqual((kept / "SKILL.md").read_bytes(), b"edited by user\n")

    def test_edited_marked_leftover_with_counterfoil_name_survives(self) -> None:
        kept = self.marked_leftover(f".{NAME}-old-deadbeef", edit=True)
        self.assertEqual(self.run_once().outcome, "installed")
        self.assertEqual((kept / "SKILL.md").read_bytes(), b"edited by user\n")

    def test_leftover_with_extra_file_survives(self) -> None:
        kept = self.marked_leftover(f".{NAME}-stage-deadbeef")
        (kept / "mine.txt").write_text("keep")
        self.run_once()
        self.assertEqual((kept / "mine.txt").read_text(), "keep")

    def test_pristine_marked_leftover_is_swept(self) -> None:
        self.marked_leftover(f".{NAME}-old-deadbeef")
        self.assertEqual(self.run_once().outcome, "installed")
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])

    def test_unchanged_copy_still_sweeps_a_pristine_leftover(self) -> None:
        self.run_once()
        leftover = self.skills / f".{NAME}-old-deadbeef"
        shutil.copytree(self.skills / NAME, leftover)
        self.assertEqual(self.run_once().outcome, "unchanged")
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])

    def test_plan_leaves_the_leftover_in_place(self) -> None:
        self.run_once()
        leftover = self.skills / f".{NAME}-old-deadbeef"
        shutil.copytree(self.skills / NAME, leftover)
        self.assertEqual(plan_skill(self.skill, self.target).outcome, "unchanged")
        self.assertTrue(leftover.is_dir())

    def test_crash_after_old_copy_moved_aside_recovers(self) -> None:
        self.run_once(older(self.skill))
        (self.skills / NAME).rename(self.skills / f".{NAME}-old-deadbeef")
        result = self.run_once()
        self.assertEqual(result.outcome, "installed")
        self.assertEqual(self.tree()["SKILL.md"], self.skill.data)
        self.assertEqual([p.name for p in self.skills.iterdir()], [NAME])

    def test_unmarked_dot_directory_is_left_alone(self) -> None:
        self.skills.mkdir()
        stray = self.skills / f".{NAME}-mine"
        stray.mkdir()
        (stray / "notes.txt").write_text("keep")
        self.run_once()
        self.assertEqual((stray / "notes.txt").read_text(), "keep")


class TargetTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        patcher = patch.object(Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_defaults_follow_existing_config_dirs(self) -> None:
        (self.home / ".claude").mkdir()
        claude, codex = skill_targets({})
        self.assertEqual(
            (claude.provider, claude.root), ("claude", self.home / ".claude/skills")
        )
        self.assertEqual((codex.provider, codex.root), ("codex", None))
        self.assertIn(".codex", codex.reason or "")

    def test_environment_overrides_and_relative_paths(self) -> None:
        config = self.home / "cfg"
        config.mkdir()
        claude, codex = skill_targets({"CLAUDE_CONFIG_DIR": str(config), "CODEX_HOME": "rel"})
        self.assertEqual(claude.root, config / "skills")
        self.assertIsNone(codex.root)
        self.assertIn("relative", codex.reason or "")

    def test_symlinked_config_dir_is_resolved(self) -> None:
        real = self.home / "dotfiles-claude"
        real.mkdir()
        (self.home / ".claude").symlink_to(real)
        claude, _ = skill_targets({})
        self.assertEqual(claude.root, real / "skills")

    def test_one_provider_resolution_error_does_not_block_the_other(self) -> None:
        claude_config = self.home / "cfg-claude"
        claude_config.mkdir()
        codex_config = self.home / "cfg-codex"
        codex_config.mkdir()
        real_is_dir = Path.is_dir

        def is_dir(path, *args, **kwargs):
            if path == codex_config:
                raise PermissionError("denied")
            return real_is_dir(path, *args, **kwargs)

        environ = {"CLAUDE_CONFIG_DIR": str(claude_config), "CODEX_HOME": str(codex_config)}
        with patch.object(Path, "is_dir", is_dir):
            claude, codex = skill_targets(environ)
        self.assertEqual(claude.root, claude_config / "skills")
        self.assertIsNone(codex.root)
        self.assertEqual(codex.reason, "PermissionError: denied")
        results = install_skill(load_builtin_skill(NAME), [claude, codex])
        self.assertEqual([r.outcome for r in results], ["installed", "error"])
        self.assertEqual(results[1].reason, "PermissionError: denied")
        self.assertEqual(
            (claude_config / "skills" / NAME / "SKILL.md").read_bytes(),
            load_builtin_skill(NAME).data,
        )

    def test_resolution_error_still_records_both_rows_in_the_receipt(self) -> None:
        claude_config = self.home / "cfg-claude"
        claude_config.mkdir()
        codex_config = self.home / "cfg-codex"
        codex_config.mkdir()
        real_is_dir = Path.is_dir

        def is_dir(path, *args, **kwargs):
            if path == codex_config:
                raise PermissionError("denied")
            return real_is_dir(path, *args, **kwargs)

        environ = {"CLAUDE_CONFIG_DIR": str(claude_config), "CODEX_HOME": str(codex_config)}
        receipt = self.home / "receipt.json"
        receipt.write_text("{}")
        with patch.object(Path, "is_dir", is_dir):
            targets = skill_targets(environ)
        results, warning = place_skills(receipt, targets)
        self.assertIsNone(warning)
        rows = json.loads(receipt.read_text())["skill_installs"]
        self.assertEqual([r["provider"] for r in rows], ["claude", "codex"])
        self.assertEqual([r["outcome"] for r in rows], ["installed", "error"])
        self.assertEqual(len(results), 2)


class SummaryTests(unittest.TestCase):
    def test_lines(self) -> None:
        self.assertEqual(summary_lines(None), ["skills: not placed (--no-skills)"])
        lines = summary_lines(
            [
                {
                    "provider": "claude",
                    "path": "/h/.claude/skills/x",
                    "outcome": "installed",
                    "sha256": "a",
                    "reason": None,
                },
                {
                    "provider": "codex",
                    "path": "/h/.codex/skills/x",
                    "outcome": "conflict",
                    "sha256": None,
                    "reason": "no Counterfoil marker",
                },
                {
                    "provider": "gemini",
                    "path": None,
                    "outcome": "provider-absent",
                    "sha256": None,
                    "reason": "no config",
                },
            ]
        )
        self.assertEqual(lines[0], "skill claude: installed /h/.claude/skills/x")
        self.assertIn("left in place", lines[1])
        self.assertIn("move it out of this skills directory", lines[1])
        self.assertIn("no Counterfoil marker", lines[1])
        self.assertEqual(lines[2], "skill gemini: provider-absent (no config)")

    def test_updated_line_shows_its_reason(self) -> None:
        item = {
            "provider": "claude",
            "path": "/h/.claude/skills/x",
            "outcome": "updated",
            "sha256": "a",
            "reason": "previous copy kept at /h/old: it changed during the update",
        }
        (line,) = summary_lines([item])
        self.assertEqual(
            line,
            "skill claude: updated /h/.claude/skills/x "
            "(previous copy kept at /h/old: it changed during the update)",
        )
        (plain,) = summary_lines([{**item, "reason": None}])
        self.assertEqual(plain, "skill claude: updated /h/.claude/skills/x")


class InstallIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.prefix = self.root / "prefix"
        self.claude = self.root / "claude-config"
        self.claude.mkdir()
        self.codex = self.root / "codex-config"  # absent on purpose

    def receipt(self) -> dict:
        return json.loads(
            (self.prefix / "share/counterfoil/app/install-receipt.json").read_text()
        )

    def test_direct_install_without_targets_records_not_attempted(self) -> None:
        from counterfoil_session.install import install

        install(self.prefix, allow_dirty=True)
        self.assertIsNone(self.receipt()["skill_installs"])
        self.assertEqual(list(self.claude.iterdir()), [])

    def test_install_with_targets_records_each_outcome(self) -> None:
        from counterfoil_session.install import install

        targets = skill_targets(
            {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex)}
        )
        install(self.prefix, allow_dirty=True, skill_targets=targets)
        installs = self.receipt()["skill_installs"]
        self.assertEqual([i["provider"] for i in installs], ["claude", "codex"])
        self.assertEqual(installs[0]["outcome"], "installed")
        self.assertEqual(installs[0]["sha256"], load_builtin_skill(NAME).sha256)
        self.assertEqual(installs[1]["outcome"], "provider-absent")
        self.assertEqual(
            (self.claude / "skills" / NAME / "SKILL.md").read_bytes(),
            load_builtin_skill(NAME).data,
        )

    def test_direct_install_prints_the_receipt_warning_to_stderr(self) -> None:
        from contextlib import redirect_stderr
        from io import StringIO

        from counterfoil_session.install import install

        targets = skill_targets(
            {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex)}
        )
        with (
            patch(
                "counterfoil_session.skill_install.record_skill_installs",
                side_effect=OSError("disk full"),
            ),
            redirect_stderr(StringIO()) as errors,
        ):
            binary = install(self.prefix, allow_dirty=True, skill_targets=targets)
        self.assertTrue(binary.exists())
        self.assertIn("warning: ", errors.getvalue())
        self.assertIn("disk full", errors.getvalue())

    def run_main(self, *extra: str) -> str:
        from contextlib import redirect_stdout
        from io import StringIO

        from counterfoil_session import install as install_module

        argv = ["install", "--prefix", str(self.prefix), "--allow-dirty", *extra]
        env = {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex)}
        with (
            patch("sys.argv", argv),
            patch.dict(os.environ, env),
            redirect_stdout(StringIO()) as output,
        ):
            install_module.main()
        return output.getvalue()

    def test_main_places_skills_and_prints_a_line_per_provider(self) -> None:
        text = self.run_main()
        self.assertIn("Installed Counterfoil", text)
        self.assertIn(f"skill claude: installed {self.claude / 'skills' / NAME}", text)
        self.assertIn("skill codex: provider-absent", text)

    def test_receipt_failure_does_not_change_the_exit(self) -> None:
        with patch(
            "counterfoil_session.skill_install.record_skill_installs",
            side_effect=OSError("disk full"),
        ):
            text = self.run_main()
        self.assertIn("skill claude: installed", text)
        self.assertIn("warning: ", text)
        self.assertIn("disk full", text)

    def test_target_resolution_failure_does_not_change_the_exit(self) -> None:
        with patch(
            "counterfoil_session.skill_install.skill_targets",
            side_effect=PermissionError("denied"),
        ):
            text = self.run_main()
        self.assertIn("Installed Counterfoil", text)
        self.assertIn("warning: ", text)

    def test_place_skills_never_raises_on_unwritable_receipt(self) -> None:
        results, warning = place_skills(
            self.root / "missing" / "receipt.json",
            skill_targets(
                {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex)}
            ),
        )
        self.assertEqual([r.outcome for r in results], ["installed", "provider-absent"])
        self.assertTrue(warning)

    def test_main_no_skills_touches_no_provider_directory(self) -> None:
        text = self.run_main("--no-skills")
        self.assertIn("skills: not placed (--no-skills)", text)
        self.assertEqual(list(self.claude.iterdir()), [])
        self.assertIsNone(self.receipt()["skill_installs"])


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


class PlanParityTests(SkillCase):
    def rows(self) -> list[tuple[str, Callable[[Path], None]]]:
        skill = self.skill

        def fresh(skills: Path) -> None:
            return None

        def current(skills: Path) -> None:
            install_skill(skill, [SkillTarget("claude", skills)])

        def older_copy(skills: Path) -> None:
            install_skill(older(skill), [SkillTarget("claude", skills)])

        def edited(skills: Path) -> None:
            install_skill(older(skill), [SkillTarget("claude", skills)])
            (skills / NAME / "SKILL.md").write_bytes(b"my edits\n")

        def extra_file(skills: Path) -> None:
            install_skill(skill, [SkillTarget("claude", skills)])
            (skills / NAME / "extra.txt").write_text("mine")

        def user_owned(skills: Path) -> None:
            (skills / NAME).mkdir(parents=True)
            (skills / NAME / "SKILL.md").write_bytes(b"user owned\n")

        def file_target(skills: Path) -> None:
            skills.mkdir()
            (skills / NAME).write_text("a file")

        def symlinked_root(skills: Path) -> None:
            real = skills.parent / "real-skills"
            real.mkdir()
            skills.symlink_to(real)

        return [
            ("installed", fresh),
            ("unchanged", current),
            ("updated", older_copy),
            ("locally-modified", edited),
            ("locally-modified", extra_file),
            ("conflict", user_owned),
            ("conflict", file_target),
            ("conflict", symlinked_root),
        ]

    def test_plan_and_install_agree_on_every_outcome_row(self) -> None:
        for index, (expected, prepare) in enumerate(self.rows()):
            with self.subTest(expected=expected, row=prepare.__name__):
                base = self.root / f"row-{index}"
                base.mkdir()
                skills = base / "skills"
                prepare(skills)
                target = SkillTarget("claude", skills)
                before = snapshot(base)
                planned = plan_skill(self.skill, target)
                self.assertEqual(snapshot(base), before)  # planning writes nothing
                (installed,) = install_skill(self.skill, [target])
                self.assertEqual(planned.outcome, expected)
                self.assertEqual(installed, planned)

    def test_absent_provider_rows_agree(self) -> None:
        target = SkillTarget("codex", None, "no ~/.codex")
        (installed,) = install_skill(self.skill, [target])
        self.assertEqual(plan_skill(self.skill, target), installed)
        self.assertEqual(installed.outcome, "provider-absent")

    def test_error_rows_agree_and_never_raise(self) -> None:
        from counterfoil_session import skill_install

        with patch.object(skill_install, "_decide", side_effect=OSError(5, "I/O error")):
            planned = plan_skill(self.skill, self.target)
            (installed,) = install_skill(self.skill, [self.target])
        self.assertEqual(planned.outcome, "error")
        self.assertEqual(planned.reason, "OSError: I/O error")
        self.assertEqual(installed, planned)

    def test_install_skill_decides_through_plan_skill(self) -> None:
        from counterfoil_session import skill_install

        with patch.object(skill_install, "plan_skill", wraps=skill_install.plan_skill) as spy:
            install_skill(self.skill, [self.target])
        spy.assert_called_once_with(self.skill, self.target)

    def test_plan_does_not_create_a_missing_skills_dir(self) -> None:
        self.assertEqual(plan_skill(self.skill, self.target).outcome, "installed")
        self.assertFalse(self.skills.exists())

    def test_resolution_error_target_plans_and_installs_as_error(self) -> None:
        target = SkillTarget("codex", None, "OSError: boom", error=True)
        (installed,) = install_skill(self.skill, [target])
        planned = plan_skill(self.skill, target)
        self.assertEqual(planned.outcome, "error")
        self.assertEqual(planned.reason, "OSError: boom")
        self.assertEqual(installed, planned)
