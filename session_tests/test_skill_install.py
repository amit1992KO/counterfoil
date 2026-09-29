"""Placing Astra's bundled skill in provider skills directories without clobbering."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from astra_session.builtin_skill import BuiltinSkill
from astra_session.builtin_skill import load as load_builtin_skill
from astra_session.skill_install import (
    MARKER_NAME,
    MARKER_SCHEMA,
    SkillTarget,
    install_skill,
    skill_targets,
    summary_lines,
)

NAME = "astra-work-session"


def older(skill: BuiltinSkill) -> BuiltinSkill:
    data = b"---\nname: astra-work-session\n---\nAn older bundled copy.\n"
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
        before = (self.skills / NAME / "SKILL.md").stat().st_mtime_ns
        result = self.run_once()
        self.assertEqual(result.outcome, "unchanged")
        self.assertEqual((self.skills / NAME / "SKILL.md").stat().st_mtime_ns, before)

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


class RecoveryTests(SkillCase):
    def test_crash_after_old_copy_moved_aside_recovers(self) -> None:
        self.run_once(older(self.skill))
        (self.skills / NAME).rename(self.skills / f".{NAME}-old-crash")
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
                    "reason": "no Astra marker",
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
        self.assertIn("no Astra marker", lines[1])
        self.assertEqual(lines[2], "skill gemini: provider-absent (no config)")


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
        return json.loads((self.prefix / "share/astra/app/install-receipt.json").read_text())

    def test_direct_install_without_targets_records_not_attempted(self) -> None:
        from astra_session.install import install

        install(self.prefix, allow_dirty=True)
        self.assertIsNone(self.receipt()["skill_installs"])
        self.assertEqual(list(self.claude.iterdir()), [])

    def test_install_with_targets_records_each_outcome(self) -> None:
        from astra_session.install import install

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

    def run_main(self, *extra: str) -> str:
        from contextlib import redirect_stdout
        from io import StringIO

        from astra_session import install as install_module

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
        self.assertIn("Installed Astra", text)
        self.assertIn(f"skill claude: installed {self.claude / 'skills' / NAME}", text)
        self.assertIn("skill codex: provider-absent", text)

    def test_main_no_skills_touches_no_provider_directory(self) -> None:
        text = self.run_main("--no-skills")
        self.assertIn("skills: not placed (--no-skills)", text)
        self.assertEqual(list(self.claude.iterdir()), [])
        self.assertIsNone(self.receipt()["skill_installs"])
