"""Session binding: the one rule that selects the Saved session an entry path acts on.

Callers build a ``BindingRequest``: the attached-shell session ID, an explicitly requested
ID, the environment as an explicit mapping (the process environment is never read), the
Project target, an optional purpose and an intent. ``bind_session`` returns a ``Bound``
Saved session (its stored record as saved, never launch-resolved) or an ``Unbound`` result
where the intent allows none, and raises a ``SessionBindingRefusal`` otherwise. The refusal
is a ``ValueError`` carrying a stable ``.kind`` and, when a named ID was refused, the
``.source`` that supplied it, so the CLI edge keeps printing ``Astra: <message>`` and
exiting 1 while JSON entries and the TUI can branch on the kind.

Project target: an exact ``ProjectRef`` (main or internal), an adopted main-project ``Path``
where no ``ProjectRef`` can be resolved, or ``None`` for session-addressed commands. With no
target only existence and readability are checked. With a target a session is bound only
when the Store says it belongs to that Project (path, Project ID, method source, declaration
route; for an internal Project also private state root and Replica ID). An unadopted target
is a caller error (plain ``ValueError``): binding never adopts.

Precedence: attached shell, then explicit ID, then the environment's ``ASTRA_SESSION_ID``
(empty counts as absent), then the intent's fallback. Attached and explicit IDs that differ
are an attached conflict. A named ID is never replaced by a fallback: when it is refused the
entry stops. Intents:

- ``REUSE_STANDING`` (Project required): fall back to the Standing session for the
  Project and purpose, created under the store-wide lock when none exists. A non-empty
  purpose is an explicit standing selector, so the environment is not consulted. An internal
  Project is refused rather than given a session.
- ``CREATE_FRESH`` (Project required, no explicit ID): always create one project-bound
  session; attached and environment sources are ignored.
- ``EXISTING_ONLY``: fall back to the sole matching session (any session when there is no
  Project target), ``Unbound`` for a Project target with none, "no sessions" without a
  Project, and an ambiguity refusal listing the candidates when there are several.
- ``REQUIRE_EXPLICIT``: no fallback.

Binding writes nothing except a Saved session it creates on purpose. It never resolves
launch policy, records a runtime Invocation or creates a Managed work session: an entry that
needs a launch-resolved record calls ``Store.for_launch`` on the bound ID itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from .store import ProjectIdentity, ProjectMismatch, Store, current_project_identity

if TYPE_CHECKING:
    from .project_scope import ProjectRef

SESSION_ENVIRONMENT_NAME = "ASTRA_SESSION_ID"


def environment_session_id(environment: Mapping[str, str]) -> str | None:
    """The session the launch environment names; an empty value counts as absent."""
    return environment.get(SESSION_ENVIRONMENT_NAME) or None


class Intent(StrEnum):
    """What the entry wants when nothing names a session."""

    REUSE_STANDING = "reuse-standing"  # fall back to the Standing session, or create it
    CREATE_FRESH = "create-fresh"  # always create; named sources are ignored
    EXISTING_ONLY = "existing-only"  # fall back to the sole matching session
    REQUIRE_EXPLICIT = "require-explicit"  # no fallback


class BindingSource(StrEnum):
    """How the bound Saved session was chosen."""

    ATTACHED = "attached"
    EXPLICIT = "explicit"
    ENVIRONMENT = "environment"
    SOLE = "sole"
    STANDING_REUSED = "standing-reused"
    CREATED = "created"


class RefusalKind(StrEnum):
    """Stable machine-readable refusal reasons (JSON entries carry these as ``kind``)."""

    UNKNOWN_SESSION = "unknown-session"
    UNREADABLE_SESSION = "unreadable-session"
    FOREIGN_PROJECT = "foreign-project"
    PROJECT_IDENTITY_CHANGED = "project-identity-changed"
    AMBIGUOUS = "ambiguous"
    ATTACHED_CONFLICT = "attached-conflict"
    EXPLICIT_SESSION_REQUIRED = "explicit-session-required"
    NO_SESSIONS = "no-sessions"
    INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION = "internal-project-needs-explicit-session"


class SessionBindingRefusal(ValueError):
    """A binding refusal: ``str(refusal)`` is the operator-facing message with next action."""

    def __init__(
        self, kind: RefusalKind, message: str, *, source: BindingSource | None = None
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.source = source  # the source that supplied the refused ID, when one did


@dataclass(frozen=True)
class BindingRequest:
    store: Store
    intent: Intent
    environment: Mapping[str, str]
    project: Path | ProjectRef | None = None
    attached: str | None = None
    explicit: str | None = None
    purpose: str = ""

    def __post_init__(self) -> None:
        # Caller errors, not refusals: no operator input can make these requests valid.
        if self.intent in (Intent.REUSE_STANDING, Intent.CREATE_FRESH) and self.project is None:
            raise ValueError(f"Intent {self.intent.value} needs a Project target")
        if self.intent is Intent.CREATE_FRESH and self.explicit:
            raise ValueError("Intent create-fresh takes no explicit session ID")


@dataclass(frozen=True)
class Bound:
    """The Saved session's stored record as saved (not launch-resolved) and how it was bound."""

    session: dict
    source: BindingSource

    @property
    def session_id(self) -> str:
        return self.session["id"]


@dataclass(frozen=True)
class Unbound:
    """Existing-only entry with a Project target and no matching Saved session."""


def bind_session(request: BindingRequest) -> Bound | Unbound:
    """Select the one Saved session this entry acts on, or refuse with a typed reason."""
    store = request.store
    identity = None if request.project is None else current_project_identity(request.project)
    if request.intent is Intent.CREATE_FRESH:
        # Fresh means fresh: attached, explicit and environment sources are all ignored.
        value = store.create(request.project, request.purpose, project_bound=True)
        return Bound(value, BindingSource.CREATED)
    named = _named_source(request)
    if named is not None:
        return _bind_named(store, identity, *named)
    if request.intent is Intent.REQUIRE_EXPLICIT:
        raise SessionBindingRefusal(
            RefusalKind.EXPLICIT_SESSION_REQUIRED,
            "This command requires an explicit session: name one with --session ID or "
            f"{SESSION_ENVIRONMENT_NAME} (astra sessions lists them)",
        )
    if request.intent is Intent.REUSE_STANDING:
        return _bind_standing(request, identity)
    return _bind_sole(store, identity)


def _bind_standing(request: BindingRequest, identity: ProjectIdentity) -> Bound:
    if identity.internal:
        raise SessionBindingRefusal(
            RefusalKind.INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION,
            f"Project {identity.project_id} is an internal Project, so Astra does not invent "
            f"its session. Name one with --session ID or {SESSION_ENVIRONMENT_NAME} "
            "(astra sessions lists them)",
        )
    standing = request.store.standing_session(request.project, request.purpose)
    source = BindingSource.CREATED if standing.created else BindingSource.STANDING_REUSED
    return Bound(standing.session, source)


def _bind_sole(store: Store, identity: ProjectIdentity | None) -> Bound | Unbound:
    """Existing-only fallback: the one matching session, never a choice among several."""
    if identity is None:
        entries = store.sessions()
        if not entries:
            raise SessionBindingRefusal(
                RefusalKind.NO_SESSIONS, "No sessions yet. Run astra open /path/to/project"
            )
        if len(entries) == 1:
            return Bound(
                _read_named(store, entries[0]["id"], BindingSource.SOLE), BindingSource.SOLE
            )
        listing = "\n".join(f"  {entry['id']}  {entry['project']}" for entry in entries)
        raise SessionBindingRefusal(
            RefusalKind.AMBIGUOUS,
            f"{len(entries)} saved sessions; name one (SESSION or {SESSION_ENVIRONMENT_NAME}). "
            f"Astra does not choose for you:\n{listing}",
        )
    matches = _matching(store, identity)
    if not matches:
        return Unbound()
    if len(matches) == 1:
        return Bound(matches[0], BindingSource.SOLE)
    listing = "\n".join(
        f"  {value['id']}  {value['created_at']}  "
        f"{value.get('purpose') or 'no purpose recorded'}"
        for value in matches
    )
    raise SessionBindingRefusal(
        RefusalKind.AMBIGUOUS,
        f"{len(matches)} Astra sessions are bound to this project. Name one with "
        f"--session ID or {SESSION_ENVIRONMENT_NAME}; "
        f"Astra does not choose for you:\n{listing}",
    )


def _named_source(request: BindingRequest) -> tuple[str, BindingSource] | None:
    """Precedence: attached shell, then explicit ID, then the environment."""
    attached = request.attached or None
    explicit = request.explicit or None
    if attached is not None and explicit is not None and attached != explicit:
        raise SessionBindingRefusal(
            RefusalKind.ATTACHED_CONFLICT,
            f"This shell is attached to session {attached}; --session {explicit} "
            "would act on a different session",
            source=BindingSource.ATTACHED,
        )
    if attached is not None:
        return attached, BindingSource.ATTACHED
    if explicit is not None:
        return explicit, BindingSource.EXPLICIT
    environment = environment_session_id(request.environment)
    # A purpose names the Standing session explicitly, so the environment cannot override it.
    if request.intent is Intent.REUSE_STANDING and request.purpose:
        environment = None
    if environment is not None:
        return environment, BindingSource.ENVIRONMENT
    return None


def _bind_named(
    store: Store, identity: ProjectIdentity | None, session_id: str, source: BindingSource
) -> Bound:
    value = _read_named(store, session_id, source)
    if identity is not None:
        mismatch = store.belongs_to(value, identity)
        if mismatch is not None:
            raise _mismatch_refusal(mismatch, value, identity, source)
    return Bound(value, source)


def _read_named(store: Store, session_id: str, source: BindingSource) -> dict:
    subject = _subject(source, session_id)
    try:
        store.directory(session_id)
    except ValueError:
        raise SessionBindingRefusal(
            RefusalKind.UNKNOWN_SESSION,
            f"Invalid session ID {session_id!r} from {_origin(source)}; "
            f"run astra sessions{_unset_hint(source)}",
            source=source,
        ) from None
    try:
        value = store.read(session_id)
    except (FileNotFoundError, NotADirectoryError):
        raise SessionBindingRefusal(
            RefusalKind.UNKNOWN_SESSION,
            f"{subject} is not saved in {store.root}; run astra sessions{_unset_hint(source)}",
            source=source,
        ) from None
    except (OSError, ValueError) as exc:
        raise _unreadable(subject, source, str(exc)) from exc
    if not isinstance(value, dict):
        raise _unreadable(subject, source, "not a session record")
    return value


def _unreadable(subject: str, source: BindingSource, reason: str) -> SessionBindingRefusal:
    return SessionBindingRefusal(
        RefusalKind.UNREADABLE_SESSION,
        f"{subject} cannot be read ({reason}); run astra sessions to pick another"
        f"{_unset_hint(source)}",
        source=source,
    )


def _mismatch_refusal(
    mismatch: ProjectMismatch, value: dict, identity: ProjectIdentity, source: BindingSource
) -> SessionBindingRefusal:
    subject = _subject(source, value["id"])
    mine = f"{identity.path} ({identity.project_id})"
    if mismatch is ProjectMismatch.IDENTITY_CHANGED:
        if value["project_id"] != identity.project_id:
            detail = f"Project ID {value['project_id']}, but it is now {identity.project_id}"
        else:
            detail = (
                f"Replica ID {value.get('replica_id')}, but it is now {identity.replica_id}"
            )
        return SessionBindingRefusal(
            RefusalKind.PROJECT_IDENTITY_CHANGED,
            f"Project identity changed; select the intended project again: {subject} was "
            f"saved for {detail}. {_recovery(source, 'a session saved after the change')}",
            source=source,
        )
    legacy = mismatch is ProjectMismatch.LEGACY
    theirs = None if legacy else f"{value.get('project')} ({value.get('project_id')})"
    detail = "is not bound to any Project" if legacy else f"is bound to {theirs}, not {mine}"
    return SessionBindingRefusal(
        RefusalKind.FOREIGN_PROJECT,
        f"Session belongs to a different project: {subject} {detail}. "
        f"{_recovery(source, f'a session of {mine}', owner=theirs)}",
        source=source,
    )


def _matching(store: Store, identity: ProjectIdentity) -> list[dict]:
    result = []
    for entry in store.sessions():
        if entry["project"] != identity.path:
            continue
        try:
            value = store.read(entry["id"])
        except (OSError, ValueError):
            continue
        if store.belongs_to(value, identity) is None:
            result.append(value)
    return result


def _origin(source: BindingSource) -> str:
    return {
        BindingSource.ATTACHED: "the attached shell",
        BindingSource.EXPLICIT: "--session",
        BindingSource.ENVIRONMENT: SESSION_ENVIRONMENT_NAME,
    }[source]


def _subject(source: BindingSource, session_id: str) -> str:
    if source is BindingSource.ENVIRONMENT:
        return f"{SESSION_ENVIRONMENT_NAME} {session_id}"
    if source is BindingSource.ATTACHED:
        return f"Attached shell session {session_id}"
    return f"Session {session_id}"


def _unset_hint(source: BindingSource) -> str:
    if source is BindingSource.ENVIRONMENT:
        return f", or unset it with env -u {SESSION_ENVIRONMENT_NAME} astra ..."
    return ""


def _recovery(source: BindingSource, wanted: str, *, owner: str | None = None) -> str:
    """The next action, named for the source that supplied the refused ID."""
    if source is BindingSource.ENVIRONMENT:
        launch = (
            f"launch from {owner}" if owner else f"set {SESSION_ENVIRONMENT_NAME} to {wanted}"
        )
        return f"Unset it with env -u {SESSION_ENVIRONMENT_NAME} astra ... or {launch}."
    if source is BindingSource.ATTACHED:
        return f"Resume {wanted} (astra sessions lists them)."
    return f"Run astra sessions and name {wanted} with --session."
