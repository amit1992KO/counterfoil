from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from counterfoil_session import __version__
from counterfoil_session.builtin_skill import load as load_builtin_skill
from counterfoil_session.install import install


class InstallTests(unittest.TestCase):
    def test_installed_copy_runs_outside_checkout_and_updates_owned_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            prefix = root / "prefix with spaces"
            # The checkout under test is routinely mid-edit; dirtiness is the
            # subject of test_lane_runtime, not of this installation fixture.
            binary = install(prefix, allow_dirty=True)
            result = subprocess.run(
                [str(binary), "--version"], cwd=root, text=True, capture_output=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"Counterfoil {__version__}", result.stdout)
            self.assertTrue(os.access(binary, os.X_OK))
            self.assertTrue(
                (prefix / "share/counterfoil/app/counterfoil_session/web/app.js").is_file()
            )
            installed_skill = (
                prefix
                / "share/counterfoil/app/counterfoil_session"
                / "builtin_skills/counterfoil-work-session/SKILL.md"
            )
            self.assertTrue(installed_skill.is_file())
            self.assertEqual(
                hashlib.sha256(installed_skill.read_bytes()).hexdigest(),
                load_builtin_skill("counterfoil-work-session").sha256,
            )
            self.assertEqual(install(prefix, allow_dirty=True), binary)
            self.assertTrue(
                (prefix / "share/counterfoil/previous/install-receipt.json").is_file()
            )

    def test_foreign_executable_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            binary = prefix / "bin/counterfoil"
            binary.parent.mkdir()
            binary.write_text("foreign executable")
            with self.assertRaises(ValueError):
                install(prefix)
            self.assertEqual(binary.read_text(), "foreign executable")


if __name__ == "__main__":
    unittest.main()
