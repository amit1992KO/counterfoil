"""Confidence-stated discovery of native provider sessions, without message bodies."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from counterfoil_session import native_sessions
from counterfoil_session.native_sessions import (
    AmbiguousIdentity,
    find_sessions,
    parse_since,
    resolve_self_identity,
)
from counterfoil_session.observer import _encoded

SENTINEL = "BODY_SENTINEL_NEVER_EMITTED"
REMOTE = "https://github.com/example-org/example-repo.git"


def git(*argv: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=cwd, check=True, capture_output=True, text=True, timeout=10
    )
    return result.stdout.strip()


def repository(path: Path, remote: str | None = REMOTE) -> Path:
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


class FinderCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "state"
        self.project = self.root / "work" / "a b"
        self.project.mkdir(parents=True)
        patcher = patch.object(Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(name, None)

    def claude_log(
        self,
        session_id: str,
        cwd: Path | None,
        *,
        folder: Path | None = None,
        tail: list[dict] | None = None,
        mtime: float | None = None,
    ) -> Path:
        directory = self.home / ".claude/projects" / _encoded(folder or self.project)
        directory.mkdir(parents=True, exist_ok=True)
        rows: list[dict] = [{"type": "summary"}]
        identity: dict = {"type": "user", "sessionId": session_id, "gitBranch": "main"}
        if cwd is not None:
            identity["cwd"] = str(cwd)
        identity["message"] = {"content": SENTINEL}
        rows.append(identity)
        rows.append({"type": "assistant", "message": {"content": SENTINEL}})
        rows.extend(tail or [])
        path = directory / f"{session_id}.jsonl"
        path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def codex_log(self, home: Path, name: str, cwd: Path, *, session_id: str = "cx-1") -> Path:
        path = home / "sessions/2026/09/29" / f"rollout-{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = {"type": "session_meta", "payload": {"id": session_id, "cwd": str(cwd)}}
        body = {"type": "response_item", "payload": {"content": SENTINEL}}
        path.write_text(json.dumps(meta) + "\n" + json.dumps(body) + "\n")
        return path

    def find(self, **options: object):
        return find_sessions(self.project, state_dir=self.state, **options)


class ConfidenceTests(FinderCase):
    def test_recorded_cwd_in_project_or_descendant_is_authoritative(self) -> None:
        (self.project / "sub").mkdir()
        self.claude_log("s-exact", self.project)
        self.claude_log("s-child", self.project / "sub")
        result = self.find()
        rows = {s.session_id: s for s in result.sessions}
        for key in ("s-exact", "s-child"):
            self.assertEqual(rows[key].confidence, "authoritative")
            self.assertEqual(rows[key].match, "exact")
            self.assertEqual(rows[key].cwd_evidence, "log-cwd")
            self.assertEqual(rows[key].git_branch, "main")

    def test_no_cwd_in_matching_folder_is_heuristic(self) -> None:
        self.claude_log("s-folder", None)
        (session,) = self.find().sessions
        self.assertEqual((session.confidence, session.match), ("heuristic", "folder-name"))
        self.assertEqual(session.cwd_evidence, "folder-name")

    def test_lossy_encoding_collision_is_not_authoritative(self) -> None:
        sibling = self.root / "work" / "a-b"
        sibling.mkdir()
        self.assertEqual(_encoded(sibling), _encoded(self.project))
        self.claude_log("s-sibling", sibling)
        self.assertEqual(self.find().sessions, ())
        result = self.find(include_unresolved=True)
        (session,) = result.sessions
        self.assertEqual((session.confidence, session.match), ("unresolved", "none"))
        self.assertEqual(result.omissions.unresolved, 1)

    def test_worktree_of_the_project_repository_is_corroborated(self) -> None:
        repo = repository(self.root / "repo")
        git("worktree", "add", "-q", str(self.root / "wt"), "-b", "wt", cwd=repo)
        self.claude_log("s-wt", self.root / "wt", folder=self.root / "wt")
        (session,) = find_sessions(repo, state_dir=self.state).sessions
        self.assertEqual((session.confidence, session.match), ("corroborated", "worktree"))
        assert session.workspace is not None
        self.assertEqual(session.workspace.relative_cwd, ".")

    def test_other_clone_of_the_same_remote_is_corroborated(self) -> None:
        repo = repository(self.root / "repo")
        clone = repository(self.root / "clone", "git@github.com:example-org/example-repo.git")
        self.claude_log("s-clone", clone, folder=clone)
        (session,) = find_sessions(repo, state_dir=self.state).sessions
        self.assertEqual((session.confidence, session.match), ("corroborated", "same-remote"))

    def test_codex_roots_are_both_read_and_deduplicated(self) -> None:
        custom = self.root / "custom-codex"
        self.codex_log(custom, "custom", self.project, session_id="cx-custom")
        self.codex_log(self.home / ".codex", "default", self.project, session_id="cx-default")
        with patch.dict(os.environ, {"CODEX_HOME": str(custom)}):
            ids = sorted(s.session_id for s in self.find().sessions)
        self.assertEqual(ids, ["cx-custom", "cx-default"])
        with patch.dict(os.environ, {"CODEX_HOME": str(self.home / ".codex")}):
            self.assertEqual(len(self.find().sessions), 1)

    def test_relative_codex_home_resolves_from_the_project(self) -> None:
        self.codex_log(self.project / "rel-codex", "rel", self.project, session_id="cx-rel")
        with patch.dict(os.environ, {"CODEX_HOME": "rel-codex"}):
            self.assertEqual([s.session_id for s in self.find().sessions], ["cx-rel"])

    def test_claude_config_dir_replaces_the_default_root(self) -> None:
        config = self.root / "claude-config"
        folder = config / "projects" / _encoded(self.project)
        folder.mkdir(parents=True)
        (folder / "s-config.jsonl").write_text(json.dumps({"cwd": str(self.project)}) + "\n")
        self.claude_log("s-default", self.project)
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config)}):
            self.assertEqual([s.session_id for s in self.find().sessions], ["s-config"])

    def test_provider_filter_and_since(self) -> None:
        old = time.time() - 3 * 86400
        self.claude_log("s-old", self.project, mtime=old)
        self.claude_log("s-new", self.project)
        self.codex_log(self.home / ".codex", "x", self.project)
        self.assertEqual(
            {s.provider for s in self.find(providers=("codex",)).sessions}, {"codex"}
        )
        recent = self.find(since=datetime.now(UTC) - timedelta(days=1))
        self.assertNotIn("s-old", [s.session_id for s in recent.sessions])
        self.assertEqual(recent.omissions.capped, 0)
        with self.assertRaisesRegex(ValueError, "Unknown provider"):
            self.find(providers=("gemini",))


class BoundaryTests(FinderCase):
    def test_message_bodies_never_reach_output(self) -> None:
        self.claude_log("s-1", self.project)
        self.codex_log(self.home / ".codex", "x", self.project)
        payload = json.dumps(self.find(include_unresolved=True).to_json())
        self.assertNotIn(SENTINEL, payload)

    def test_symlinked_log_is_refused_and_counted(self) -> None:
        real = self.claude_log("s-real", self.project)
        link = real.with_name("s-link.jsonl")
        link.symlink_to(real)
        result = self.find()
        self.assertEqual([s.session_id for s in result.sessions], ["s-real"])
        self.assertEqual(result.omissions.unsafe, 1)

    def test_newest_three_hundred_per_provider_then_capped(self) -> None:
        now = time.time()
        for index in range(native_sessions.MAX_FILES + 5):
            self.claude_log(f"s-{index:03d}", self.project, mtime=now - index)
        result = self.find()
        self.assertEqual(len(result.sessions), native_sessions.MAX_FILES)
        self.assertEqual(result.omissions.capped, 5)
        self.assertEqual(result.sessions[0].session_id, "s-000")  # newest first

    def test_codex_cap_is_three_hundred_files(self) -> None:
        now = time.time()
        for index in range(native_sessions.MAX_FILES + 5):
            path = self.codex_log(
                self.home / ".codex", f"n{index:03d}", self.project, session_id=f"c-{index}"
            )
            os.utime(path, (now - index, now - index))
        result = self.find(providers=("codex",))
        self.assertEqual(len(result.sessions), native_sessions.MAX_FILES)
        self.assertEqual(result.omissions.capped, 5)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "mkfifo unavailable")
    def test_fifo_named_like_a_log_is_skipped_as_unsafe_without_blocking(self) -> None:
        good = self.claude_log("s-good", self.project)
        os.mkfifo(good.with_name("s-fifo.jsonl"))
        result = self.find()
        self.assertEqual([s.session_id for s in result.sessions], ["s-good"])
        self.assertEqual(result.omissions.unsafe, 1)

    def test_symlinked_codex_home_is_read_once_and_not_unsafe(self) -> None:
        real = self.root / "dotfiles-codex"
        self.codex_log(real, "sym", self.project, session_id="cx-sym")
        (self.home / ".codex").symlink_to(real)
        result = self.find()
        self.assertEqual([s.session_id for s in result.sessions], ["cx-sym"])
        self.assertEqual(result.omissions.unsafe, 0)
        with patch.dict(os.environ, {"CODEX_HOME": str(real)}):
            self.assertEqual([s.session_id for s in self.find().sessions], ["cx-sym"])

    def test_lone_surrogate_cwd_is_ignored_and_discovery_continues(self) -> None:
        self.claude_log("s-good", self.project)
        bad = self.claude_log("s-bad", None)
        bad.write_bytes(json.dumps({"cwd": "/x\ud800y"}).encode("ascii") + b"\n")
        result = self.find()
        rows = {s.session_id: s for s in result.sessions}
        self.assertEqual(rows["s-good"].confidence, "authoritative")
        self.assertEqual(rows["s-bad"].confidence, "heuristic")  # no usable cwd remains
        self.assertIsNone(rows["s-bad"].cwd)
        json.dumps(result.to_json()).encode("utf-8")

    def test_classification_failure_for_one_file_counts_unreadable(self) -> None:
        self.claude_log("s-good", self.project)
        self.claude_log("s-loop", self.root / "somewhere")
        real = Path.resolve

        def resolve(path: Path, *args: object, **kwargs: object) -> Path:
            if path.name == "somewhere":
                raise RuntimeError("Symlink loop")
            return real(path, *args, **kwargs)  # type: ignore[arg-type]

        with patch.object(Path, "resolve", resolve):
            result = self.find()
        self.assertEqual([s.session_id for s in result.sessions], ["s-good"])
        self.assertEqual(result.omissions.unreadable, 1)

    def test_malformed_lines_are_skipped_and_unreadable_files_counted(self) -> None:
        path = self.claude_log("s-bad", None)
        path.write_text("not json\n" + json.dumps({"cwd": str(self.project)}) + "\n")
        unreadable = self.claude_log("s-locked", self.project)
        unreadable.chmod(0o000)
        self.addCleanup(unreadable.chmod, 0o600)
        result = self.find()
        self.assertEqual([s.session_id for s in result.sessions], ["s-bad"])
        self.assertEqual(result.sessions[0].confidence, "authoritative")
        self.assertEqual(result.omissions.unreadable, 1)

    def test_missing_roots_are_not_errors(self) -> None:
        result = self.find()
        self.assertEqual(result.sessions, ())
        self.assertEqual(result.omissions.unreadable, 0)

    def test_unsafe_key_becomes_a_warning_and_worktree_matching_still_works(self) -> None:
        repo = repository(self.root / "repo")
        git("worktree", "add", "-q", str(self.root / "wt"), "-b", "wt", cwd=repo)
        self.claude_log("s-wt", self.root / "wt", folder=self.root / "wt")
        from counterfoil_session.repo_fingerprint import KEY_NAME, fingerprint_key

        fingerprint_key(self.state)
        (self.state / KEY_NAME).chmod(0o644)
        result = find_sessions(repo, state_dir=self.state)
        self.assertEqual(result.sessions[0].match, "worktree")
        self.assertTrue(any(str(self.state / KEY_NAME) in w for w in result.warnings))


class TitleTests(FinderCase):
    def test_custom_title_beats_ai_title(self) -> None:
        self.claude_log(
            "s-t",
            self.project,
            tail=[
                {"type": "custom-title", "customTitle": "Chosen by operator"},
                {"type": "ai-title", "aiTitle": "Generated later"},
            ],
        )
        (session,) = self.find().sessions
        self.assertEqual(
            (session.title, session.title_source), ("Chosen by operator", "custom")
        )

    def test_ai_title_is_used_alone_and_titles_are_redacted_and_truncated(self) -> None:
        long = "api_key=sk-proj-abcdefghijklmnop " + "x" * 300
        self.claude_log("s-a", self.project, tail=[{"type": "ai-title", "aiTitle": long}])
        (session,) = self.find().sessions
        assert session.title is not None
        self.assertEqual(session.title_source, "ai")
        self.assertNotIn("sk-proj-abcdefghijklmnop", session.title)
        self.assertLessEqual(len(session.title), native_sessions.TITLE_LIMIT)

    def test_control_characters_are_stripped_from_titles(self) -> None:
        hostile = "hi \x1b]0;OWNED\x07\x1b[2J\x7f\x9b title"
        self.claude_log("s-c", self.project, tail=[{"type": "ai-title", "aiTitle": hostile}])
        (session,) = self.find().sessions
        assert session.title is not None
        for char in ("\x1b", "\x07", "\x7f", "\x9b"):
            self.assertNotIn(char, session.title)
        self.assertEqual(native_sessions.printable("a\x1b[2Jb\nc\x85d"), "a[2Jbcd")

    def test_lone_surrogate_title_is_ignored(self) -> None:
        path = self.claude_log("s-t", self.project)
        with path.open("ab") as handle:
            handle.write(
                json.dumps({"type": "custom-title", "customTitle": "t\ud800"}).encode("ascii")
                + b"\n"
            )
        (session,) = self.find().sessions
        self.assertIsNone(session.title)

    def test_no_title_line_leaves_title_empty(self) -> None:
        self.claude_log("s-none", self.project)
        (session,) = self.find().sessions
        self.assertIsNone(session.title)
        self.assertIsNone(session.title_source)


class SelfIdentityTests(FinderCase):
    def test_environment_session_id_wins(self) -> None:
        path = self.claude_log("env-id", self.project)
        identity = resolve_self_identity(
            self.project, state_dir=self.state, environ={"CLAUDE_CODE_SESSION_ID": "env-id"}
        )
        self.assertEqual((identity.provider, identity.session_id), ("claude", "env-id"))
        self.assertEqual(identity.identity_source, "provider-environment")
        self.assertEqual(identity.match_confidence, "authoritative")
        self.assertEqual(identity.log_path, path)

    def test_environment_id_is_validated_beyond_discovery_cap(self) -> None:
        other = self.root / "elsewhere"
        other.mkdir()
        path = self.claude_log("old-foreign", other, folder=other, mtime=1)
        for index in range(native_sessions.MAX_FILES):
            self.claude_log(f"new-{index}", self.project)
        self.assertEqual(self.find().omissions.capped, 1)
        with self.assertRaisesRegex(AmbiguousIdentity, "unresolved") as refusal:
            resolve_self_identity(
                self.project,
                state_dir=self.state,
                environ={"CLAUDE_CODE_SESSION_ID": "old-foreign"},
            )
        self.assertEqual(refusal.exception.candidates[0].path, path)

    def test_environment_owned_id_beyond_discovery_cap_keeps_its_exact_log(self) -> None:
        path = self.claude_log("old-owned", self.project, mtime=1)
        for index in range(native_sessions.MAX_FILES):
            self.claude_log(f"recent-{index}", self.project)
        identity = resolve_self_identity(
            self.project,
            state_dir=self.state,
            environ={"CLAUDE_CODE_SESSION_ID": "old-owned"},
        )
        self.assertEqual(identity.log_path, path)
        self.assertEqual(identity.match_confidence, "authoritative")

    def test_exact_environment_id_refuses_unsafe_duplicate_and_path_patterns(self) -> None:
        path = self.claude_log("duplicate", self.project)
        self.claude_log("duplicate", self.project, folder=self.root / "other")
        with self.assertRaisesRegex(AmbiguousIdentity, "ambiguous"):
            resolve_self_identity(
                self.project,
                state_dir=self.state,
                environ={"CLAUDE_CODE_SESSION_ID": "duplicate"},
            )
        path.unlink()
        path.symlink_to(self.root / "not-yet-written")
        with self.assertRaisesRegex(AmbiguousIdentity, "unsafe"):
            resolve_self_identity(
                self.project,
                state_dir=self.state,
                environ={"CLAUDE_CODE_SESSION_ID": "duplicate"},
            )
        for session_id in ("../other", "*", "with/slash"):
            with (
                self.subTest(session_id=session_id),
                self.assertRaisesRegex(ValueError, "safe bounded"),
            ):
                resolve_self_identity(
                    self.project,
                    state_dir=self.state,
                    environ={"CLAUDE_CODE_SESSION_ID": session_id},
                )

    def test_declared_descendant_session_with_an_intervening_owner_is_refused(self) -> None:
        nested = self.project / "nested"
        nested.mkdir()
        (nested / ".git").mkdir()
        self.claude_log("nested-owner", nested)
        with self.assertRaisesRegex(AmbiguousIdentity, "unresolved"):
            resolve_self_identity(
                self.project,
                state_dir=self.state,
                environ={"CLAUDE_CODE_SESSION_ID": "nested-owner"},
            )

    def test_environment_id_without_a_log_still_binds_by_id(self) -> None:
        identity = resolve_self_identity(
            self.project, state_dir=self.state, environ={"CLAUDE_CODE_SESSION_ID": "fresh"}
        )
        self.assertEqual(identity.session_id, "fresh")
        self.assertIsNone(identity.match_confidence)
        self.assertIsNone(identity.log_path)

    def test_unique_recent_authoritative_session(self) -> None:
        self.claude_log("recent", self.project)
        self.claude_log("stale", self.project, mtime=time.time() - 3600)
        self.claude_log("guess", None, mtime=time.time() - 3600)  # stale heuristic
        identity = resolve_self_identity(self.project, state_dir=self.state, environ={})
        self.assertEqual(identity.session_id, "recent")
        self.assertEqual(identity.identity_source, "unique-recent-session")

    def test_recent_heuristic_beside_an_authoritative_session_refuses(self) -> None:
        self.claude_log("solid", self.project)
        self.claude_log("guess", None)
        with self.assertRaises(AmbiguousIdentity) as refusal:
            resolve_self_identity(self.project, state_dir=self.state, environ={})
        self.assertEqual(
            {c.session_id for c in refusal.exception.candidates}, {"solid", "guess"}
        )

    def test_only_recent_heuristic_session_never_binds(self) -> None:
        self.claude_log("guess", None)
        with self.assertRaisesRegex(AmbiguousIdentity, "heuristic"):
            resolve_self_identity(self.project, state_dir=self.state, environ={})

    def test_only_recent_corroborated_session_never_binds(self) -> None:
        repo = repository(self.root / "repo")
        git("worktree", "add", "-q", str(self.root / "wt"), "-b", "wt", cwd=repo)
        self.claude_log("wt-only", self.root / "wt", folder=self.root / "wt")
        with self.assertRaises(AmbiguousIdentity) as refusal:
            resolve_self_identity(repo, state_dir=self.state, environ={})
        self.assertEqual([c.session_id for c in refusal.exception.candidates], ["wt-only"])

    def test_operator_session_beside_a_codex_worker_in_a_worktree_refuses(self) -> None:
        repo = repository(self.root / "repo")
        git("worktree", "add", "-q", str(self.root / "wt"), "-b", "wt", cwd=repo)
        self.claude_log("operator", repo, folder=repo)
        self.codex_log(self.home / ".codex", "w", self.root / "wt", session_id="worker")
        with self.assertRaises(AmbiguousIdentity) as refusal:
            resolve_self_identity(repo, state_dir=self.state, environ={})
        self.assertEqual(
            {c.session_id for c in refusal.exception.candidates}, {"operator", "worker"}
        )

    def test_codex_session_below_the_project_root_never_binds(self) -> None:
        (self.project / "sub").mkdir()
        self.codex_log(self.home / ".codex", "sub", self.project / "sub", session_id="cx-sub")
        with self.assertRaises(AmbiguousIdentity):
            resolve_self_identity(self.project, state_dir=self.state, environ={})

    def test_codex_session_at_the_project_root_binds(self) -> None:
        self.codex_log(self.home / ".codex", "root", self.project, session_id="cx-root")
        identity = resolve_self_identity(self.project, state_dir=self.state, environ={})
        self.assertEqual((identity.provider, identity.session_id), ("codex", "cx-root"))

    def test_provider_filters_the_candidates(self) -> None:
        self.claude_log("cl", self.project)
        self.codex_log(self.home / ".codex", "x", self.project, session_id="cx")
        codex = resolve_self_identity(
            self.project, state_dir=self.state, environ={}, provider="codex"
        )
        claude = resolve_self_identity(
            self.project, state_dir=self.state, environ={}, provider="claude"
        )
        self.assertEqual((codex.provider, codex.session_id), ("codex", "cx"))
        self.assertEqual((claude.provider, claude.session_id), ("claude", "cl"))
        with self.assertRaises(AmbiguousIdentity):
            resolve_self_identity(self.project, state_dir=self.state, environ={})

    def test_environment_id_with_a_heuristic_log_refuses_naming_the_confidence(self) -> None:
        self.claude_log("env-h", None)
        with self.assertRaisesRegex(AmbiguousIdentity, "heuristic") as refusal:
            resolve_self_identity(
                self.project, state_dir=self.state, environ={"CLAUDE_CODE_SESSION_ID": "env-h"}
            )
        self.assertEqual([c.session_id for c in refusal.exception.candidates], ["env-h"])

    def test_environment_id_whose_log_belongs_elsewhere_refuses(self) -> None:
        other = self.root / "elsewhere"
        other.mkdir()
        self.claude_log("env-u", other, folder=other)
        with self.assertRaisesRegex(AmbiguousIdentity, "unresolved"):
            resolve_self_identity(
                self.project, state_dir=self.state, environ={"CLAUDE_CODE_SESSION_ID": "env-u"}
            )

    def test_environment_id_contradicting_a_codex_provider_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "contradict"):
            resolve_self_identity(
                self.project,
                state_dir=self.state,
                environ={"CLAUDE_CODE_SESSION_ID": "x"},
                provider="codex",
            )

    def test_two_recent_sessions_refuse_with_candidates(self) -> None:
        self.claude_log("one", self.project)
        self.codex_log(self.home / ".codex", "two", self.project, session_id="two")
        with self.assertRaises(AmbiguousIdentity) as refusal:
            resolve_self_identity(self.project, state_dir=self.state, environ={})
        self.assertEqual({c.session_id for c in refusal.exception.candidates}, {"one", "two"})

    def test_no_recent_session_refuses(self) -> None:
        self.claude_log("stale", self.project, mtime=time.time() - 3600)
        with self.assertRaisesRegex(AmbiguousIdentity, "no authoritative session"):
            resolve_self_identity(self.project, state_dir=self.state, environ={})


class ParseSinceTests(unittest.TestCase):
    def test_units(self) -> None:
        now = datetime(2026, 9, 29, 12, tzinfo=UTC)
        self.assertEqual(parse_since("7d", now=now), now - timedelta(days=7))
        self.assertEqual(parse_since("12h", now=now), now - timedelta(hours=12))
        self.assertEqual(parse_since("30m", now=now), now - timedelta(minutes=30))
        for bad in ("", "7", "d", "-1d", "7w"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_since(bad, now=now)
