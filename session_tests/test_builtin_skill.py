"""Packaged coordination skill is exact-byte supply, not provider compliance."""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

from counterfoil_session import builtin_skill


class BuiltinSkillTests(unittest.TestCase):
    def test_canonical_skill_metadata_matches_exact_packaged_bytes(self) -> None:
        skill = builtin_skill.load("counterfoil-work-session")
        path = (
            Path(builtin_skill.__file__).parent
            / "builtin_skills/counterfoil-work-session/SKILL.md"
        )
        self.assertEqual(skill.data, path.read_bytes())
        self.assertEqual(skill.sha256, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(skill.version, "1")
        self.assertIn("Do not merge, push, reset", skill.text)
        self.assertNotIn("provider-confirmed", skill.metadata())

    def test_unknown_skill_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            builtin_skill.load("another-skill")
