"""Seam 1: the Session binding interface over the real saved-session store.

Every row names a binding request (intent, binding source, saved-session state) and asserts
the observable outcome: which Saved session is bound and by which source, or which refusal
kind is returned, what the store holds afterwards, and that no runtime Invocation was
recorded. Nothing here patches the store or inspects how the answer is computed.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

from counterfoil_session.project import initialize, project_context
from counterfoil_session.project_scope import ProjectRef, resolve_project
from counterfoil_session.replica import initialize_project_replica, load_or_create_replica
from counterfoil_session.runtime_migration import (
    apply_runtime_migration,
    preview_runtime_migration,
)
from counterfoil_session.session_binding import (
    BindingRequest,
    BindingSource,
    Bound,
    Intent,
    RefusalKind,
    SessionBindingRefusal,
    Unbound,
    bind_session,
    environment_session_id,
    names_session,
    require_bound,
)
from counterfoil_session.store import Store, current_project_identity
from counterfoil_session.work_session import WorkSessionIdentity
from counterfoil_session.work_session_store import WorkSessionStore


@dataclass(frozen=True)
class Outcome:
    result: str  # "bound" | "unbound" | "refused"
    session: str | None = None  # session kind the row created; None means a new session
    source: BindingSource | None = None
    refusal: RefusalKind | None = None


def bound(session: str, source: BindingSource) -> Outcome:
    return Outcome("bound", session, source)


def created() -> Outcome:
    return Outcome("bound", None, BindingSource.CREATED)


def refused(kind: RefusalKind) -> Outcome:
    return Outcome("refused", refusal=kind)


UNBOUND = Outcome("unbound")

S = BindingSource
K = RefusalKind
I = Intent  # noqa: E741


@dataclass(frozen=True)
class Row:
    name: str
    intent: Intent
    target: str | None  # plain | main | main-path | alpha | beta | churn | None
    outcome: Outcome
    sessions: tuple[str, ...] = ()
    attached: str | None = None  # a session kind, or "!literal" for a literal ID
    explicit: str | None = None
    env: str | None = None
    purpose: str = ""


class SessionBindingTests(unittest.TestCase):
    """Fixtures: runtime-v2 plain, other and repository Projects; internal Projects inside."""

    @classmethod
    def setUpClass(cls) -> None:
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.plain = cls.root / "plain"
        cls.plain.mkdir()
        initialize(cls.plain)
        cls._migrate_to_runtime_v2(cls.plain)
        cls.other = cls.root / "other"
        cls.other.mkdir()
        initialize(cls.other)
        cls._migrate_to_runtime_v2(cls.other)
        cls.repository = cls.root / "repository"
        cls.repository.mkdir()
        subprocess.run(["git", "init", "-q", str(cls.repository)], check=True)
        initialize(cls.repository)
        cls.ref_main = initialize_project_replica(
            resolve_project(cls.repository), "00000000-0000-4000-8000-000000000000"
        )
        cls._migrate_to_runtime_v2(cls.repository)
        for slug in ("alpha", "beta"):
            cls._internal(slug)
        cls.ref_alpha = initialize_project_replica(
            resolve_project(cls.repository, "project-alpha"),
            "00000000-0000-4000-8000-000000000001",
        )
        cls.ref_beta = initialize_project_replica(
            resolve_project(cls.repository, "project-beta"),
            "00000000-0000-4000-8000-000000000002",
        )
        cls.elsewhere = cls.root / "elsewhere"
        cls.elsewhere.mkdir()

    @classmethod
    def _migrate_to_runtime_v2(cls, project: Path) -> None:
        """A runtime-v2 Project records an Invocation when its session is launch-resolved."""
        load_or_create_replica(project)
        preview = preview_runtime_migration(project, session_root=cls.root / "migration")
        apply_runtime_migration(
            project, preview["expected_digest"], session_root=cls.root / "migration"
        )
        assert cls.runtime_database(project).is_file()

    @staticmethod
    def runtime_database(project: Path) -> Path:
        return project / ".counterfoil/state/runtime-v2.db"

    @classmethod
    def _internal(cls, slug: str) -> None:
        directory = cls.repository / ".counterfoil/projects" / slug
        directory.mkdir(parents=True)
        (directory / "METHOD.md").write_text(f"{slug.upper()[0]}_SENTINEL\n")
        (directory / "method.json").write_bytes(
            (cls.repository / ".counterfoil/method.json").read_bytes()
        )
        (cls.repository / "content" / slug).mkdir(parents=True)
        (directory / "project.json").write_text(
            json.dumps(
                {
                    "schema": "counterfoil-internal-project-v1",
                    "project_id": f"project-{slug}",
                    "slug": slug,
                    "display_name": slug.title(),
                    "content_scope": [f"content/{slug}"],
                    "method_file": f".counterfoil/projects/{slug}/method.json",
                    "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                    "bindings": {
                        "work": {
                            "kind": "sqlite",
                            "path": f".counterfoil/state/projects/project-{slug}/work.db",
                        },
                        "evidence": {"kind": "files", "path": f"content/{slug}"},
                    },
                    "context_packages": {},
                    "loadouts": {},
                    "default_loadout_id": None,
                }
            )
        )

    def setUp(self) -> None:
        self.churn: Path | None = None
        self.store = Store(self.root / f"state-{uuid.uuid4().hex[:8]}")

    # ---- fixtures --------------------------------------------------------------------

    def make_session(self, store: Store, kind: str) -> str:
        """Create one saved session of a named state and return its ID."""
        match kind:
            case "plain":
                value = store.create(self.plain, "", project_bound=True)
            case "plain-b":
                value = store.create(self.plain, "b", project_bound=True)
            case "plain-court":
                value = store.create(self.plain, "Court seat", project_bound=True)
            case "other":
                value = store.create(self.other, "", project_bound=True)
            case "main":
                value = store.create(self.repository, "", project_bound=True)
            case "alpha":
                value = store.create(self.ref_alpha, "Alpha", project_bound=True)
            case "beta":
                value = store.create(self.ref_beta, "Beta", project_bound=True)
            case "legacy":
                value = store.create(self.plain, "legacy")
            case "legacy-elsewhere":
                value = store.create(self.elsewhere, "legacy")
            case "plain-corrupt":
                value = store.create(self.plain, "", project_bound=True)
                (store.directory(value["id"]) / "session.json").write_text("{not json")
            case "managed":
                value = self.managed_session(store)
            case "churn-stale":
                value = self.stale_session(store)
            case _:
                raise AssertionError(f"unknown fixture {kind}")
        return value["id"]

    def managed_session(self, store: Store) -> dict:
        identity = WorkSessionIdentity(
            work_session_id="work-123",
            project_id=project_context(self.plain)["project_id"],
            project_path=str(self.plain),
            work_ref="file:work/example.json",
            integration_ref="refs/heads/main",
            publication="local-only",
        )
        WorkSessionStore(store.root).create(
            identity, request_digest="a" * 64, retry_key="create-1"
        )
        return store.create(self.plain, project_bound=True, work_session_id="work-123")

    def stale_session(self, store: Store) -> dict:
        """A session saved before its project was re-adopted under a new Project ID."""
        self.churn = self.root / f"churn-{uuid.uuid4().hex[:8]}"
        self.churn.mkdir()
        initialize(self.churn)
        value = store.create(self.churn, "", project_bound=True)
        shutil.rmtree(self.churn)
        self.churn.mkdir()
        initialize(self.churn)
        return value

    def target(self, key: str | None) -> Path | ProjectRef | None:
        return {
            None: None,
            "plain": self.plain,
            "main": self.ref_main,
            "main-path": self.repository,
            "alpha": self.ref_alpha,
            "beta": self.ref_beta,
            "churn": self.churn,
        }[key]

    def invocations(self, key: str | None) -> dict[str, int]:
        """Recorded Invocations in the row's own target's runtime database.

        Every runtime-v2 fixture Project is counted too (a binding that launch-resolved some
        other Project's session would write there), and a row with no Project target
        watches them all. Internal Projects share their repository's runtime database.
        """
        own = {
            "plain": self.plain,
            "other": self.other,
            "main": self.repository,
            "main-path": self.repository,
            "alpha": self.repository,
            "beta": self.repository,
        }.get(key or "")
        counts = {}
        for project in dict.fromkeys((own, self.plain, self.other, self.repository)):
            if project is None:
                continue
            database = self.runtime_database(project)
            with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as connection:
                row = connection.execute("SELECT COUNT(*) FROM runtime_invocations").fetchone()
            counts[project.name] = row[0]
        return counts

    # ---- the table -------------------------------------------------------------------

    def run_row(self, row: Row) -> Bound | Unbound | SessionBindingRefusal:
        store = Store(self.root / f"state-{uuid.uuid4().hex[:8]}")
        ids = {kind: self.make_session(store, kind) for kind in row.sessions}

        def resolve(reference: str | None) -> str | None:
            if reference is None:
                return None
            return reference[1:] if reference.startswith("!") else ids[reference]

        environment = (
            {} if row.env is None else {"COUNTERFOIL_SESSION_ID": resolve(row.env) or ""}
        )
        before_sessions = len(store.sessions())
        before_invocations = self.invocations(row.target)
        request = BindingRequest(
            store=store,
            intent=row.intent,
            environment=environment,
            project=self.target(row.target),
            attached=resolve(row.attached),
            explicit=resolve(row.explicit),
            purpose=row.purpose,
        )
        try:
            result: Bound | Unbound | SessionBindingRefusal = bind_session(request)
        except SessionBindingRefusal as refusal:
            result = refusal
        expected = row.outcome
        grew = before_sessions + (
            1 if expected.result == "bound" and expected.session is None else 0
        )
        self.assertEqual(len(store.sessions()), grew)
        self.assertEqual(self.invocations(row.target), before_invocations)
        if expected.result == "refused":
            self.assertIsInstance(result, SessionBindingRefusal)
            assert isinstance(result, SessionBindingRefusal)
            self.assertEqual(result.kind, expected.refusal)
        elif expected.result == "unbound":
            self.assertIsInstance(result, Unbound)
        else:
            self.assertIsInstance(result, Bound)
            assert isinstance(result, Bound)
            self.assertEqual(result.source, expected.source)
            # The stored record as saved: never launch-resolved, never an Invocation.
            self.assertEqual(store.read(result.session_id), result.session)
            self.assertNotIn("runtime_invocation", result.session)
            if expected.session is None:
                self.assertNotIn(result.session_id, ids.values())
            else:
                self.assertEqual(result.session_id, ids[expected.session])
        return result

    def assert_rows(self, rows: tuple[Row, ...]) -> None:
        for row in rows:
            with self.subTest(row=row.name):
                self.run_row(row)

    # ---- existing only, Project target, implicit fallback -----------------------------

    def test_existing_only_with_a_project_binds_the_sole_session_or_reports_none(self) -> None:
        self.assert_rows(
            (
                Row("no sessions is unbound", I.EXISTING_ONLY, "plain", UNBOUND),
                Row(
                    "one bound session is the sole",
                    I.EXISTING_ONLY,
                    "plain",
                    bound("plain", S.SOLE),
                    sessions=("plain",),
                ),
                Row(
                    "two bound sessions are ambiguous",
                    I.EXISTING_ONLY,
                    "plain",
                    refused(K.AMBIGUOUS),
                    sessions=("plain", "plain-b"),
                ),
            )
        )

    # ---- named sources with a Project target ------------------------------------------

    def test_a_named_session_binds_by_attached_explicit_then_environment(self) -> None:
        rows = []
        for intent in (I.EXISTING_ONLY, I.REUSE_STANDING, I.REQUIRE_EXPLICIT):
            rows += [
                Row(
                    f"{intent}: attached",
                    intent,
                    "plain",
                    bound("plain", S.ATTACHED),
                    sessions=("plain",),
                    attached="plain",
                ),
                Row(
                    f"{intent}: explicit",
                    intent,
                    "plain",
                    bound("plain", S.EXPLICIT),
                    sessions=("plain",),
                    explicit="plain",
                ),
                Row(
                    f"{intent}: environment",
                    intent,
                    "plain",
                    bound("plain", S.ENVIRONMENT),
                    sessions=("plain",),
                    env="plain",
                ),
                Row(
                    f"{intent}: attached equals explicit",
                    intent,
                    "plain",
                    bound("plain", S.ATTACHED),
                    sessions=("plain",),
                    attached="plain",
                    explicit="plain",
                ),
                Row(
                    f"{intent}: attached beats environment",
                    intent,
                    "plain",
                    bound("plain", S.ATTACHED),
                    sessions=("plain", "plain-b"),
                    attached="plain",
                    env="plain-b",
                ),
                Row(
                    f"{intent}: explicit beats environment without conflict",
                    intent,
                    "plain",
                    bound("plain", S.EXPLICIT),
                    sessions=("plain", "plain-b"),
                    explicit="plain",
                    env="plain-b",
                ),
                Row(
                    f"{intent}: a named session wins over several candidates",
                    intent,
                    "plain",
                    bound("plain-b", S.EXPLICIT),
                    sessions=("plain", "plain-b"),
                    explicit="plain-b",
                ),
                Row(
                    f"{intent}: attached and explicit that differ conflict",
                    intent,
                    "plain",
                    refused(K.ATTACHED_CONFLICT),
                    sessions=("plain", "plain-b"),
                    attached="plain",
                    explicit="plain-b",
                ),
            ]
        self.assert_rows(tuple(rows))

    def test_a_named_session_that_is_not_usable_is_refused_by_kind(self) -> None:
        rows = []
        for field in ("attached", "explicit", "env"):
            for label, session, kind, state in (
                ("unknown ID", "!20990101-0000000000", K.UNKNOWN_SESSION, ()),
                ("malformed ID", "!../../escape", K.UNKNOWN_SESSION, ()),
                ("unreadable file", "plain-corrupt", K.UNREADABLE_SESSION, ("plain-corrupt",)),
                ("another project", "other", K.FOREIGN_PROJECT, ("other",)),
                ("legacy unbound", "legacy", K.FOREIGN_PROJECT, ("legacy",)),
                (
                    "stale project identity",
                    "churn-stale",
                    K.PROJECT_IDENTITY_CHANGED,
                    ("churn-stale",),
                ),
            ):
                target = "churn" if session == "churn-stale" else "plain"
                rows.append(
                    Row(
                        f"{field}: {label}",
                        I.EXISTING_ONLY,
                        target,
                        refused(kind),
                        sessions=state,
                        **{field: session},
                    )
                )
        self.assert_rows(tuple(rows))

    def test_a_session_belongs_to_one_project_and_route_only(self) -> None:
        self.assert_rows(
            (
                Row(
                    "implicit reads skip another project, legacy and stale sessions",
                    I.EXISTING_ONLY,
                    "plain",
                    bound("plain", S.SOLE),
                    sessions=("other", "legacy", "legacy-elsewhere", "plain"),
                ),
                Row(
                    "only foreign sessions leave the Project unbound",
                    I.EXISTING_ONLY,
                    "plain",
                    UNBOUND,
                    sessions=("other", "legacy"),
                ),
                Row(
                    "an implicit read skips a session whose Project was re-adopted",
                    I.EXISTING_ONLY,
                    "churn",
                    UNBOUND,
                    sessions=("churn-stale",),
                ),
                Row(
                    "an internal session at the repository root is foreign to the main path",
                    I.EXISTING_ONLY,
                    "main-path",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("alpha",),
                    explicit="alpha",
                ),
                Row(
                    "an internal session at the repository root is foreign to the main ref",
                    I.EXISTING_ONLY,
                    "main",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("alpha",),
                    env="alpha",
                ),
                Row(
                    "an implicit main-path read does not pick the internal session",
                    I.EXISTING_ONLY,
                    "main-path",
                    UNBOUND,
                    sessions=("alpha", "beta"),
                ),
                Row(
                    "a main session is foreign to an internal ref",
                    I.EXISTING_ONLY,
                    "alpha",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("main",),
                    attached="main",
                ),
                Row(
                    "another internal project's session is foreign",
                    I.EXISTING_ONLY,
                    "beta",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("alpha",),
                    explicit="alpha",
                ),
                Row(
                    "an internal session binds to its own ref by name",
                    I.REQUIRE_EXPLICIT,
                    "alpha",
                    bound("alpha", S.EXPLICIT),
                    sessions=("alpha", "beta"),
                    explicit="alpha",
                ),
                Row(
                    "an internal ref's sole session binds implicitly",
                    I.EXISTING_ONLY,
                    "alpha",
                    bound("alpha", S.SOLE),
                    sessions=("alpha", "beta", "main"),
                ),
                Row(
                    "a main session at the repository root binds to the main path",
                    I.EXISTING_ONLY,
                    "main-path",
                    bound("main", S.SOLE),
                    sessions=("main", "alpha"),
                ),
                Row(
                    "a main session binds to the main ref",
                    I.REQUIRE_EXPLICIT,
                    "main",
                    bound("main", S.ENVIRONMENT),
                    sessions=("main",),
                    env="main",
                ),
            )
        )

    def test_session_addressed_commands_check_only_existence_and_readability(self) -> None:
        self.assert_rows(
            (
                Row("no sessions", I.EXISTING_ONLY, None, refused(K.NO_SESSIONS)),
                Row(
                    "the only session binds whatever its project",
                    I.EXISTING_ONLY,
                    None,
                    bound("other", S.SOLE),
                    sessions=("other",),
                ),
                Row(
                    "a legacy session stays usable",
                    I.EXISTING_ONLY,
                    None,
                    bound("legacy", S.SOLE),
                    sessions=("legacy",),
                ),
                Row(
                    "an unreadable session is not counted",
                    I.EXISTING_ONLY,
                    None,
                    bound("plain", S.SOLE),
                    sessions=("plain", "plain-corrupt"),
                ),
                Row(
                    "several sessions are ambiguous",
                    I.EXISTING_ONLY,
                    None,
                    refused(K.AMBIGUOUS),
                    sessions=("plain", "other"),
                ),
                Row(
                    "explicit legacy",
                    I.EXISTING_ONLY,
                    None,
                    bound("legacy", S.EXPLICIT),
                    sessions=("legacy", "other"),
                    explicit="legacy",
                ),
                Row(
                    "environment names a session of any project",
                    I.EXISTING_ONLY,
                    None,
                    bound("other", S.ENVIRONMENT),
                    sessions=("legacy", "other"),
                    env="other",
                ),
                Row(
                    "attached shell session",
                    I.EXISTING_ONLY,
                    None,
                    bound("alpha", S.ATTACHED),
                    sessions=("alpha", "other"),
                    attached="alpha",
                ),
                Row(
                    "unknown ID",
                    I.EXISTING_ONLY,
                    None,
                    refused(K.UNKNOWN_SESSION),
                    sessions=("other",),
                    explicit="!20990101-0000000000",
                ),
                Row(
                    "malformed ID",
                    I.EXISTING_ONLY,
                    None,
                    refused(K.UNKNOWN_SESSION),
                    explicit="!a/b",
                ),
                Row(
                    "unreadable file",
                    I.EXISTING_ONLY,
                    None,
                    refused(K.UNREADABLE_SESSION),
                    sessions=("plain-corrupt",),
                    env="plain-corrupt",
                ),
                Row(
                    "attached and explicit differ",
                    I.EXISTING_ONLY,
                    None,
                    refused(K.ATTACHED_CONFLICT),
                    sessions=("plain", "other"),
                    attached="plain",
                    explicit="other",
                ),
            )
        )

    def test_require_explicit_has_no_fallback(self) -> None:
        self.assert_rows(
            (
                Row(
                    "nothing named, nothing saved",
                    I.REQUIRE_EXPLICIT,
                    "plain",
                    refused(K.EXPLICIT_SESSION_REQUIRED),
                ),
                Row(
                    "the sole session is not chosen for the caller",
                    I.REQUIRE_EXPLICIT,
                    "plain",
                    refused(K.EXPLICIT_SESSION_REQUIRED),
                    sessions=("plain",),
                ),
                Row(
                    "an empty environment value is absent",
                    I.REQUIRE_EXPLICIT,
                    "plain",
                    refused(K.EXPLICIT_SESSION_REQUIRED),
                    sessions=("plain",),
                    env="!",
                ),
                Row(
                    "no Project target",
                    I.REQUIRE_EXPLICIT,
                    None,
                    refused(K.EXPLICIT_SESSION_REQUIRED),
                    sessions=("plain",),
                ),
                Row(
                    "a legacy session is refused by a Project-addressed entry",
                    I.REQUIRE_EXPLICIT,
                    "plain",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("legacy",),
                    env="legacy",
                ),
            )
        )

    def test_reuse_standing_reuses_the_standing_session_or_creates_it(self) -> None:
        self.assert_rows(
            (
                Row("nothing saved creates", I.REUSE_STANDING, "plain", created()),
                Row(
                    "the standing session is reused",
                    I.REUSE_STANDING,
                    "plain",
                    bound("plain", S.STANDING_REUSED),
                    sessions=("plain",),
                ),
                Row(
                    "reuse is by purpose: the empty purpose",
                    I.REUSE_STANDING,
                    "plain",
                    bound("plain", S.STANDING_REUSED),
                    sessions=("plain-court", "plain"),
                ),
                Row(
                    "reuse is by purpose: a named purpose",
                    I.REUSE_STANDING,
                    "plain",
                    bound("plain-court", S.STANDING_REUSED),
                    sessions=("plain", "plain-court"),
                    purpose="Court seat",
                ),
                Row(
                    "another purpose creates",
                    I.REUSE_STANDING,
                    "plain",
                    created(),
                    sessions=("plain",),
                    purpose="Court seat",
                ),
                Row(
                    "another project, a legacy session and a stale one are not reused",
                    I.REUSE_STANDING,
                    "plain",
                    created(),
                    sessions=("other", "legacy"),
                ),
                Row(
                    "a re-adopted Project gets a new standing session",
                    I.REUSE_STANDING,
                    "churn",
                    created(),
                    sessions=("churn-stale",),
                ),
                Row(
                    "a managed session is the standing session of its Work checkout",
                    I.REUSE_STANDING,
                    "plain",
                    bound("managed", S.STANDING_REUSED),
                    sessions=("managed",),
                ),
                Row(
                    "the main project at a repository root creates its own",
                    I.REUSE_STANDING,
                    "main",
                    created(),
                    sessions=("alpha",),
                ),
                Row(
                    "the main path at a repository root reuses its own",
                    I.REUSE_STANDING,
                    "main-path",
                    bound("main", S.STANDING_REUSED),
                    sessions=("alpha", "main"),
                ),
            )
        )

    def test_reuse_standing_never_falls_back_from_a_named_session(self) -> None:
        self.assert_rows(
            (
                Row(
                    "the environment binds a session of another purpose",
                    I.REUSE_STANDING,
                    "plain",
                    bound("plain-court", S.ENVIRONMENT),
                    sessions=("plain", "plain-court"),
                    env="plain-court",
                ),
                Row(
                    "an unknown environment session is refused, not replaced",
                    I.REUSE_STANDING,
                    "plain",
                    refused(K.UNKNOWN_SESSION),
                    sessions=("plain",),
                    env="!20990101-0000000000",
                ),
                Row(
                    "another project's environment session is refused, not replaced",
                    I.REUSE_STANDING,
                    "plain",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("plain", "other"),
                    env="other",
                ),
                Row(
                    "an internal session at the repository root is refused for the main path",
                    I.REUSE_STANDING,
                    "main-path",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("main", "alpha"),
                    env="alpha",
                ),
                Row(
                    "a purpose is an explicit selector the environment cannot override",
                    I.REUSE_STANDING,
                    "plain",
                    bound("plain-court", S.STANDING_REUSED),
                    sessions=("plain", "plain-court"),
                    env="plain",
                    purpose="Court seat",
                ),
                Row(
                    "a purpose creates its standing session despite the environment",
                    I.REUSE_STANDING,
                    "plain",
                    created(),
                    sessions=("plain",),
                    env="plain",
                    purpose="Court seat",
                ),
                Row(
                    "an explicit ID still beats a purpose",
                    I.REUSE_STANDING,
                    "plain",
                    bound("plain", S.EXPLICIT),
                    sessions=("plain", "plain-court"),
                    explicit="plain",
                    purpose="Court seat",
                ),
            )
        )

    def test_an_internal_project_never_gets_a_standing_session(self) -> None:
        self.assert_rows(
            (
                Row(
                    "nothing named",
                    I.REUSE_STANDING,
                    "alpha",
                    refused(K.INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION),
                ),
                Row(
                    "nothing named, its own session exists",
                    I.REUSE_STANDING,
                    "alpha",
                    refused(K.INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION),
                    sessions=("alpha",),
                ),
                Row(
                    "named by the environment",
                    I.REUSE_STANDING,
                    "alpha",
                    bound("alpha", S.ENVIRONMENT),
                    sessions=("alpha",),
                    env="alpha",
                ),
                Row(
                    "named, but it is the other internal project's",
                    I.REUSE_STANDING,
                    "alpha",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("beta",),
                    explicit="beta",
                ),
            )
        )

    def test_create_fresh_always_creates_and_ignores_named_sources(self) -> None:
        self.assert_rows(
            (
                Row("nothing saved", I.CREATE_FRESH, "plain", created()),
                Row(
                    "a matching session exists",
                    I.CREATE_FRESH,
                    "plain",
                    created(),
                    sessions=("plain",),
                ),
                Row(
                    "the environment is ignored",
                    I.CREATE_FRESH,
                    "plain",
                    created(),
                    sessions=("plain",),
                    env="plain",
                ),
                Row(
                    "an unknown environment session is ignored",
                    I.CREATE_FRESH,
                    "plain",
                    created(),
                    env="!20990101-0000000000",
                ),
                Row(
                    "an attached shell is ignored",
                    I.CREATE_FRESH,
                    "plain",
                    created(),
                    sessions=("plain",),
                    attached="plain",
                ),
                Row("an internal project", I.CREATE_FRESH, "alpha", created()),
                Row("the main ref of a repository", I.CREATE_FRESH, "main", created()),
                Row(
                    "a purpose is recorded, not matched",
                    I.CREATE_FRESH,
                    "plain",
                    created(),
                    sessions=("plain-court",),
                    purpose="Court seat",
                ),
            )
        )

    def test_a_fresh_session_is_bound_to_the_target_project(self) -> None:
        for key, route in (
            ("plain", ".counterfoil/project.json"),
            ("alpha", ".counterfoil/projects/alpha/project.json"),
        ):
            with self.subTest(target=key):
                target = self.target(key)
                assert target is not None
                result = bind_session(
                    BindingRequest(
                        store=self.store,
                        intent=I.CREATE_FRESH,
                        environment={},
                        project=target,
                        purpose="Court seat",
                    )
                )
                assert isinstance(result, Bound)
                self.assertEqual(result.session["purpose"], "Court seat")
                self.assertEqual(result.session["project_manifest"], route)
                self.assertEqual(result.session["method_source"], "project")
                self.assertEqual(
                    self.store.belongs_to(result.session, current_project_identity(target)),
                    None,
                )

    def test_a_request_the_intent_cannot_serve_is_a_caller_error(self) -> None:
        unadopted = self.root / "unadopted"
        unadopted.mkdir(exist_ok=True)
        for label, intent, project, explicit in (
            ("create fresh takes no explicit ID", I.CREATE_FRESH, self.plain, "any"),
            ("create fresh needs a Project", I.CREATE_FRESH, None, None),
            ("reuse standing needs a Project", I.REUSE_STANDING, None, None),
            ("an unadopted Project is refused, not adopted", I.REUSE_STANDING, unadopted, None),
            ("an unadopted Project is never created for", I.CREATE_FRESH, unadopted, None),
            ("an unadopted Project reads nothing", I.EXISTING_ONLY, unadopted, None),
        ):
            with self.subTest(label), self.assertRaises(ValueError) as caught:
                bind_session(
                    BindingRequest(
                        store=self.store,
                        intent=intent,
                        environment={},
                        project=project,
                        explicit=explicit,
                    )
                )
            self.assertNotIsInstance(caught.exception, SessionBindingRefusal)
        self.assertEqual(self.store.sessions(), [])
        self.assertFalse((unadopted / ".counterfoil").exists())

    def test_require_bound_binds_or_refuses_and_leaves_unbound_to_bind_session(self) -> None:
        session = self.make_session(self.store, "plain")
        solo = Store(self.root / f"state-{uuid.uuid4().hex[:8]}")
        self.make_session(solo, "plain")
        for label, request in (
            ("reuse standing", BindingRequest(self.store, I.REUSE_STANDING, {}, self.plain)),
            ("create fresh", BindingRequest(self.store, I.CREATE_FRESH, {}, self.plain)),
            (
                "require explicit",
                BindingRequest(
                    self.store, I.REQUIRE_EXPLICIT, {}, self.plain, explicit=session
                ),
            ),
            ("existing only, no Project", BindingRequest(solo, I.EXISTING_ONLY, {})),
        ):
            with self.subTest(label):
                self.assertIsInstance(require_bound(request), Bound)
        with self.assertRaises(SessionBindingRefusal) as refused:
            require_bound(BindingRequest(self.store, I.REQUIRE_EXPLICIT, {}, self.plain))
        self.assertIs(refused.exception.kind, K.EXPLICIT_SESSION_REQUIRED)
        # The one request that can be Unbound is a caller error here, and writes nothing.
        before = len(self.store.sessions())
        with self.assertRaises(ValueError) as caught:
            require_bound(BindingRequest(self.store, I.EXISTING_ONLY, {}, self.other))
        self.assertNotIsInstance(caught.exception, SessionBindingRefusal)
        self.assertEqual(len(self.store.sessions()), before)

    def test_names_session_follows_the_binding_precedence_sources(self) -> None:
        def request(intent: Intent = I.EXISTING_ONLY, **named: str) -> BindingRequest:
            environment = {"COUNTERFOIL_SESSION_ID": named.pop("env")} if "env" in named else {}
            return BindingRequest(self.store, intent, environment, project=self.plain, **named)

        for label, value, expected in (
            ("nothing", request(), False),
            ("attached", request(attached="a"), True),
            ("explicit", request(explicit="a"), True),
            ("environment", request(env="a"), True),
            ("empty environment", request(env=""), False),
            ("empty attached and explicit", request(attached="", explicit=""), False),
            (
                "purpose beats the environment",
                request(I.REUSE_STANDING, env="a", purpose="x"),
                False,
            ),
            (
                "purpose keeps an explicit ID",
                request(I.REUSE_STANDING, explicit="a", purpose="x"),
                True,
            ),
        ):
            with self.subTest(label):
                self.assertIs(names_session(value), expected)

    # ---- refusal wording and kinds ----------------------------------------------------

    def test_refusal_kinds_are_the_nine_stable_values(self) -> None:
        self.assertEqual(
            {kind.value for kind in RefusalKind},
            {
                "unknown-session",
                "unreadable-session",
                "foreign-project",
                "project-identity-changed",
                "ambiguous",
                "attached-conflict",
                "explicit-session-required",
                "no-sessions",
                "internal-project-needs-explicit-session",
            },
        )

    def refusal(self, row: Row) -> SessionBindingRefusal:
        result = self.run_row(row)
        assert isinstance(result, SessionBindingRefusal)
        return result

    def test_refusals_keep_the_wording_docs_and_tests_rely_on(self) -> None:
        unknown = "!20990101-0000000000"
        cases: tuple[tuple[Row, tuple[str, ...]], ...] = (
            (
                Row("", I.EXISTING_ONLY, "plain", refused(K.UNKNOWN_SESSION), explicit=unknown),
                ("is not saved in", "run counterfoil sessions"),
            ),
            (
                Row("", I.EXISTING_ONLY, "plain", refused(K.UNKNOWN_SESSION), explicit="!a/b"),
                ("Invalid session ID", "run counterfoil sessions"),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    "plain",
                    refused(K.UNREADABLE_SESSION),
                    sessions=("plain-corrupt",),
                    explicit="plain-corrupt",
                ),
                ("cannot be read", "run counterfoil sessions"),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    "plain",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("other",),
                    explicit="other",
                ),
                ("Session belongs to a different project", "--session"),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    "plain",
                    refused(K.FOREIGN_PROJECT),
                    sessions=("legacy",),
                    explicit="legacy",
                ),
                ("Session belongs to a different project", "not bound to any Project"),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    "churn",
                    refused(K.PROJECT_IDENTITY_CHANGED),
                    sessions=("churn-stale",),
                    explicit="churn-stale",
                ),
                ("Project identity changed", "select the intended project again"),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    "plain",
                    refused(K.AMBIGUOUS),
                    sessions=("plain", "plain-b"),
                ),
                (
                    "2 Counterfoil sessions are bound to this project",
                    "Counterfoil does not choose for you",
                    "no purpose recorded",
                ),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    None,
                    refused(K.AMBIGUOUS),
                    sessions=("plain", "other"),
                ),
                ("2 saved sessions; name one", "Counterfoil does not choose for you"),
            ),
            (
                Row(
                    "",
                    I.EXISTING_ONLY,
                    "plain",
                    refused(K.ATTACHED_CONFLICT),
                    sessions=("plain", "plain-b"),
                    attached="plain",
                    explicit="plain-b",
                ),
                ("This shell is attached to session", "would act on a different session"),
            ),
            (
                Row("", I.EXISTING_ONLY, None, refused(K.NO_SESSIONS)),
                ("No sessions yet", "counterfoil open"),
            ),
            (
                Row("", I.REQUIRE_EXPLICIT, "plain", refused(K.EXPLICIT_SESSION_REQUIRED)),
                ("--session", "COUNTERFOIL_SESSION_ID"),
            ),
            (
                Row(
                    "",
                    I.REUSE_STANDING,
                    "alpha",
                    refused(K.INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION),
                ),
                ("internal Project", "--session"),
            ),
        )
        for row, phrases in cases:
            refusal = self.refusal(row)
            with self.subTest(kind=refusal.kind, phrases=phrases):
                self.assertIsInstance(refusal, ValueError)
                for phrase in phrases:
                    self.assertIn(phrase, str(refusal))

    def test_an_ambiguity_refusal_lists_every_candidate_session(self) -> None:
        first = self.make_session(self.store, "plain")
        second = self.make_session(self.store, "plain-b")
        with self.assertRaises(SessionBindingRefusal) as refusal:
            bind_session(
                BindingRequest(
                    store=self.store,
                    intent=I.EXISTING_ONLY,
                    environment={},
                    project=self.plain,
                )
            )
        for session_id in (first, second):
            self.assertIn(session_id, str(refusal.exception))

    def test_every_refusal_names_the_source_and_its_recovery_step(self) -> None:
        for field, source, recovery in (
            ("explicit", BindingSource.EXPLICIT, "counterfoil sessions"),
            ("attached", BindingSource.ATTACHED, "counterfoil sessions"),
            ("env", BindingSource.ENVIRONMENT, "env -u COUNTERFOIL_SESSION_ID counterfoil"),
        ):
            for label, session, kind, state in (
                ("unknown", "!20990101-0000000000", K.UNKNOWN_SESSION, ()),
                ("malformed", "!a/b", K.UNKNOWN_SESSION, ()),
                ("unreadable", "plain-corrupt", K.UNREADABLE_SESSION, ("plain-corrupt",)),
                ("foreign", "other", K.FOREIGN_PROJECT, ("other",)),
                ("legacy", "legacy", K.FOREIGN_PROJECT, ("legacy",)),
                ("stale", "churn-stale", K.PROJECT_IDENTITY_CHANGED, ("churn-stale",)),
            ):
                target = "churn" if session == "churn-stale" else "plain"
                refusal = self.refusal(
                    Row(
                        "",
                        I.EXISTING_ONLY,
                        target,
                        refused(kind),
                        sessions=state,
                        **{field: session},
                    )
                )
                with self.subTest(source=source, case=label):
                    self.assertEqual(refusal.source, source)
                    self.assertIn(recovery, str(refusal))
                    if source is BindingSource.ENVIRONMENT:
                        self.assertIn("COUNTERFOIL_SESSION_ID", str(refusal))
                    else:
                        self.assertNotIn("env -u", str(refusal))

    def test_a_foreign_environment_refusal_says_to_launch_from_the_owning_project(self) -> None:
        refusal = self.refusal(
            Row(
                "",
                I.REUSE_STANDING,
                "main-path",
                refused(K.FOREIGN_PROJECT),
                sessions=("alpha",),
                env="alpha",
            )
        )
        self.assertIn(str(self.repository), str(refusal))
        self.assertIn("project-alpha", str(refusal))
        self.assertIn("env -u COUNTERFOIL_SESSION_ID counterfoil", str(refusal))
        self.assertIn("launch from", str(refusal))

    def test_a_legacy_environment_refusal_names_a_project_session_to_set_instead(self) -> None:
        refusal = self.refusal(
            Row(
                "",
                I.REUSE_STANDING,
                "plain",
                refused(K.FOREIGN_PROJECT),
                sessions=("legacy",),
                env="legacy",
            )
        )
        self.assertIn("not bound to any Project", str(refusal))
        self.assertIn("env -u COUNTERFOIL_SESSION_ID counterfoil", str(refusal))
        self.assertIn(f"set COUNTERFOIL_SESSION_ID to a session of {self.plain}", str(refusal))
        self.assertNotIn("None", str(refusal))

    # ---- no hidden reads or writes ----------------------------------------------------

    def test_the_process_environment_is_ignored_and_the_mapping_is_not_modified(self) -> None:
        first = self.make_session(self.store, "plain")
        second = self.make_session(self.store, "plain-b")
        values = {"COUNTERFOIL_SESSION_ID": second, "CLAUDE_CODE_SESSION_ID": first}
        with patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": "garbage/id"}):
            before = dict(os.environ)
            result = bind_session(
                BindingRequest(
                    store=self.store,
                    intent=I.EXISTING_ONLY,
                    environment=MappingProxyType(values),
                    project=self.plain,
                )
            )
            self.assertEqual(dict(os.environ), before)
        assert isinstance(result, Bound)
        self.assertEqual((result.session_id, result.source), (second, S.ENVIRONMENT))
        self.assertEqual(
            values, {"COUNTERFOIL_SESSION_ID": second, "CLAUDE_CODE_SESSION_ID": first}
        )

    def test_an_empty_mapping_ignores_a_session_in_the_process_environment(self) -> None:
        self.make_session(self.store, "plain")
        second = self.make_session(self.store, "plain-b")
        with (
            patch.dict(os.environ, {"COUNTERFOIL_SESSION_ID": second}),
            self.assertRaises(SessionBindingRefusal) as caught,
        ):
            bind_session(
                BindingRequest(
                    store=self.store,
                    intent=I.EXISTING_ONLY,
                    environment={},
                    project=self.plain,
                )
            )
        self.assertEqual(caught.exception.kind, K.AMBIGUOUS)

    def test_binding_leaves_the_project_untouched(self) -> None:
        def tree(root: Path) -> dict[str, bytes]:
            return {
                str(path.relative_to(root)): path.read_bytes()
                for path in sorted(root.rglob("*"))
                if path.is_file()
            }

        before = tree(self.other)
        for intent in I:
            with self.subTest(intent=intent):
                for environment in (
                    {},
                    {"COUNTERFOIL_SESSION_ID": self.make_session(self.store, "other")},
                ):
                    try:
                        bind_session(
                            BindingRequest(
                                store=self.store,
                                intent=intent,
                                environment=environment,
                                project=self.other,
                            )
                        )
                    except SessionBindingRefusal:
                        pass
                self.assertEqual(tree(self.other), before)

    def test_concurrent_processes_reuse_one_standing_session(self) -> None:
        gate = self.root / f"gate-{uuid.uuid4().hex[:8]}"
        script = (
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "from counterfoil_session.session_binding import "
            "BindingRequest, Intent, bind_session\n"
            "from counterfoil_session.store import Store\n"
            "store, project, gate, ready = (Path(argument) for argument in sys.argv[1:5])\n"
            "ready.touch()\n"
            "while not gate.exists():\n"
            "    time.sleep(0.001)\n"
            "result = bind_session(BindingRequest(store=Store(store), "
            "intent=Intent.REUSE_STANDING, environment={}, project=project))\n"
            "print(json.dumps({'id': result.session_id, 'source': result.source.value}))\n"
        )
        repository_root = Path(__file__).resolve().parents[1]
        processes = []
        for index in range(4):
            ready = self.root / f"ready-{gate.name}-{index}"
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    script,
                    str(self.store.root),
                    str(self.plain),
                    str(gate),
                    str(ready),
                ],
                cwd=repository_root,
                env={**os.environ, "PYTHONPATH": str(repository_root)},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            processes.append((ready, process))
        deadline = time.monotonic() + 60
        while not all(ready.exists() for ready, _ in processes):
            self.assertLess(time.monotonic(), deadline, "processes never became ready")
            time.sleep(0.01)
        gate.touch()
        results = []
        for _, process in processes:
            output, error = process.communicate(timeout=120)
            self.assertEqual(process.returncode, 0, error)
            results.append(json.loads(output))
        self.assertEqual(len({item["id"] for item in results}), 1)
        self.assertEqual(
            sorted(item["source"] for item in results),
            ["created", "standing-reused", "standing-reused", "standing-reused"],
        )
        self.assertEqual(len(self.store.sessions()), 1)

    def test_entries_can_ask_whether_the_environment_names_a_session(self) -> None:
        for environment, expected in (
            ({}, None),
            ({"COUNTERFOIL_SESSION_ID": ""}, None),
            ({"CLAUDE_CODE_SESSION_ID": "x"}, None),
            ({"COUNTERFOIL_SESSION_ID": "20260101-aaaaaaaaaa"}, "20260101-aaaaaaaaaa"),
        ):
            with self.subTest(environment=environment):
                self.assertEqual(environment_session_id(environment), expected)

    def test_an_empty_environment_value_counts_as_absent(self) -> None:
        self.assert_rows(
            (
                Row(
                    "empty environment falls through to the sole session",
                    I.EXISTING_ONLY,
                    "plain",
                    bound("plain", S.SOLE),
                    sessions=("plain",),
                    env="!",
                ),
            )
        )


if __name__ == "__main__":
    unittest.main()
