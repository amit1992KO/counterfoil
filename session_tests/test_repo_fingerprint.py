"""Keyed repository identity: normalization, key safety and real-checkout matching."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.repo_fingerprint import (
    KEY_NAME,
    PREFIX,
    fingerprint_key,
    normalize_remote,
    repository_fingerprint,
)

REMOTE = "github.com/example-org/example-repo"


def git(*argv: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=cwd, check=True, capture_output=True, text=True, timeout=10
    )
    return result.stdout.strip()


def repository(path: Path, remote: str | None) -> Path:
    path.mkdir(parents=True)
    git("init", "-q", cwd=path)
    git(
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
        cwd=path,
    )
    if remote is not None:
        git("remote", "add", "origin", remote, cwd=path)
    return path


class NormalizeRemoteTests(unittest.TestCase):
    def test_equivalent_forms_normalize_to_one_identity(self) -> None:
        for url in (
            "https://github.com/Example-Org/Example-Repo.git",
            "git@github.com:example-org/example-repo.git",
            "ssh://git@github.com:22/example-org/example-repo",
            "https://user:token@GitHub.com/example-org/example-repo/",
            "https://github.com/example-org/example-repo.git/",
        ):
            with self.subTest(url=url):
                self.assertEqual(normalize_remote(url), REMOTE)

    def test_path_case_is_kept_for_unknown_hosts(self) -> None:
        self.assertEqual(
            normalize_remote("https://git.example.com:8443/Team/Repo.git"),
            "git.example.com/Team/Repo",
        )

    def test_local_and_unparseable_inputs_have_no_identity(self) -> None:
        for url in (
            "/srv/git/repo.git",
            "file:///srv/repo.git",
            "",
            "not a url",
            "C:\\repo",
            "https://github.com/",
            "../relative/repo",
        ):
            with self.subTest(url=url):
                self.assertIsNone(normalize_remote(url))


class FingerprintKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve() / "state"

    def test_key_is_created_private_and_reused(self) -> None:
        first = fingerprint_key(self.state)
        self.assertEqual(len(first), 32)
        mode = stat.S_IMODE((self.state / KEY_NAME).stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(fingerprint_key(self.state), first)
        self.assertEqual([p.name for p in self.state.iterdir()], [KEY_NAME])  # no temp left

    def test_world_readable_key_is_refused_naming_the_path(self) -> None:
        fingerprint_key(self.state)
        (self.state / KEY_NAME).chmod(0o644)
        with self.assertRaisesRegex(ValueError, str(self.state / KEY_NAME)):
            fingerprint_key(self.state)

    def test_symlinked_key_is_refused(self) -> None:
        self.state.mkdir(mode=0o700)
        real = self.state / "real.key"
        real.write_bytes(os.urandom(32))
        real.chmod(0o600)
        (self.state / KEY_NAME).symlink_to(real)
        with self.assertRaisesRegex(ValueError, "not a regular file"):
            fingerprint_key(self.state)


class DescriptorRecheckTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve() / "state"
        fingerprint_key(self.state)
        self.path = self.state / KEY_NAME

    def swapped_open(self, replacement: bytes, mode: int = 0o600):
        """os.open that hands back a different file than the one lstat inspected."""
        other = self.state / "other.key"
        other.write_bytes(replacement)
        other.chmod(mode)
        real = os.open
        return patch(
            "counterfoil_session.repo_fingerprint.os.open",
            lambda path, flags, *a, **k: real(other, flags, *a, **k),
        )

    def test_a_file_swapped_after_lstat_is_refused(self) -> None:
        with self.swapped_open(os.urandom(32)):
            with self.assertRaisesRegex(ValueError, str(self.path)):
                fingerprint_key(self.state)

    def test_a_descriptor_that_is_readable_by_others_is_refused(self) -> None:
        with self.swapped_open(os.urandom(32), 0o644):
            with self.assertRaisesRegex(ValueError, str(self.path)):
                fingerprint_key(self.state)


class RepositoryFingerprintTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.key = fingerprint_key(self.root / "state")

    def test_two_clones_of_one_remote_share_a_fingerprint(self) -> None:
        one = repository(self.root / "one", "https://github.com/example-org/example-repo.git")
        two = repository(self.root / "two", "git@github.com:Example-Org/example-repo.git")
        a, b = repository_fingerprint(one, self.key), repository_fingerprint(two, self.key)
        assert a is not None and b is not None
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertNotEqual(a.common_dir, b.common_dir)
        self.assertTrue(a.fingerprint.startswith(PREFIX))
        self.assertEqual(len(a.fingerprint), len(PREFIX) + 32)
        self.assertNotIn("counterfoil-cli", a.fingerprint)

    def test_a_different_key_gives_a_different_fingerprint(self) -> None:
        one = repository(self.root / "one", "https://github.com/example-org/example-repo.git")
        other = repository_fingerprint(one, b"\x01" * 32)
        mine = repository_fingerprint(one, self.key)
        assert other is not None and mine is not None
        self.assertNotEqual(other.fingerprint, mine.fingerprint)

    def test_worktree_shares_the_common_dir(self) -> None:
        main = repository(self.root / "main", "https://github.com/example-org/example-repo.git")
        git("worktree", "add", "-q", str(self.root / "wt"), "-b", "wt", cwd=main)
        a = repository_fingerprint(main, self.key)
        b = repository_fingerprint(self.root / "wt", self.key)
        assert a is not None and b is not None
        self.assertEqual(a.common_dir, b.common_dir)
        self.assertNotEqual(a.toplevel, b.toplevel)

    def test_subdirectory_reports_its_relative_cwd(self) -> None:
        main = repository(self.root / "main", None)
        (main / "src/app").mkdir(parents=True)
        result = repository_fingerprint(main / "src/app", self.key)
        assert result is not None
        self.assertEqual(result.relative_cwd, "src/app")
        self.assertIsNone(result.fingerprint)  # no remote
        self.assertEqual(repository_fingerprint(main, self.key).relative_cwd, ".")

    def test_non_checkout_and_missing_key_degrade_quietly(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(repository_fingerprint(plain, self.key))
        self.assertIsNone(repository_fingerprint(self.root / "absent", self.key))
        main = repository(self.root / "main", "https://github.com/example-org/example-repo.git")
        result = repository_fingerprint(main, None)
        assert result is not None
        self.assertIsNone(result.fingerprint)
