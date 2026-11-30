"""Session binding: the one rule that selects the Saved session an entry path acts on.

Callers build a ``BindingRequest``: the attached-shell session ID, an explicitly requested
ID, the environment as an explicit mapping (the process environment is never read), the
Project target, an optional purpose and an intent. ``bind_session`` returns a ``Bound``
Saved session (its stored record as saved, never launch-resolved) or an ``Unbound`` result
where the intent allows none, and raises a ``SessionBindingRefusal`` otherwise. The refusal
is a ``ValueError`` carrying a stable ``.kind`` and, when a named ID was refused, the
``.source`` that supplied it, so the CLI edge keeps printing ``Counterfoil: <message>`` and
exiting 1 while JSON entries and the TUI can branch on the kind. Only existing-only with a
Project target can answer ``Unbound``; every other request binds or refuses, and an entry
that never wants ``Unbound`` calls ``require_bound`` to get a ``Bound`` without narrowing
the union by hand. ``names_session`` says whether a request names a session at all.

Project target: an exact ``ProjectRef`` (main or internal), an adopted main-project ``Path``
where no ``ProjectRef`` can be resolved, or ``None`` for session-addressed commands. With no
target only existence and readability are checked. With a target a session is bound only
when the Store says it belongs to that Project (path, Project ID, method source, declaration
route; for an internal Project also private state root and Replica ID). An unadopted target
is a caller error (plain ``ValueError``): binding never adopts. So is an intent that needs
a Project (reuse standing, create fresh) given none, or create fresh given an explicit ID.

Precedence: attached shell, then explicit ID, then the environment's ``COUNTERFOIL_SESSION_ID``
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

SESSION_ENVIRONMENT_NAME = "COUNTERFOIL_SESSION_ID"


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
        # A caller error, not a refusal: no operator input can make this request valid.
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
    """Select the one Saved session this entry acts on, or refuse with a typed reason.

    Only existing-only with a Project target can answer ``Unbound``. An entry whose intent
    never does should call ``require_bound``, which returns a ``Bound`` the type checker
    can see.
    """
    if request.intent is Intent.EXISTING_ONLY and request.project is not None:
        return _existing_only_in_project(request, request.project)
    return require_bound(request)


def require_bound(request: BindingRequest) -> Bound:
    """Bind a request that cannot answer ``Unbound``, or refuse.

    Every intent but existing-only with a Project target binds or raises, so callers of
    those intents get a ``Bound`` without narrowing the union themselves. Asking for the
    one case that can be unbound is a caller error: use ``bind_session`` and handle it.
    """
    match request.intent:
        case Intent.CREATE_FRESH:
            return _create_fresh(request)
        case Intent.REUSE_STANDING:
            return _reuse_standing(request)
        case Intent.REQUIRE_EXPLICIT:
            return _require_explicit(request)
        case Intent.EXISTING_ONLY:
            if request.project is not None:
                raise ValueError(
                    "Existing-only with a Project target can be unbound; use bind_session"
                )
            return _existing_only_anywhere(request)


def names_session(request: BindingRequest) -> bool:
    """Whether the attached shell, an explicit ID or the environment names a session."""
    return bool(request.attached or request.explicit or _environment_named(request))


def _project_for(request: BindingRequest) -> Path | ProjectRef:
    """The Project target an intent needs; a missing one is a caller error."""
    if request.project is None:
        raise ValueError(f"Intent {request.intent.value} needs a Project target")
    return request.project


def _create_fresh(request: BindingRequest) -> Bound:
    # Fresh means fresh: attached, explicit and environment sources are all ignored.
    project = _project_for(request)
    # Reading the identity refuses an unadopted target (or one with an interrupted setup,
    # migration or upgrade) before anything is written.
    current_project_identity(project)
    return Bound(
        request.store.create(project, request.purpose, project_bound=True),
        BindingSource.CREATED,
    )


def _reuse_standing(request: BindingRequest) -> Bound:
    project = _project_for(request)
    identity = current_project_identity(project)
    if named := _named_source(request):
        return _bind_named(request.store, identity, *named)
    if identity.internal:
        raise SessionBindingRefusal(
            RefusalKind.INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION,
            f"Project {identity.project_id} is an internal Project, so Counterfoil does not "
            f"invent its session. Name one with --session ID or {SESSION_ENVIRONMENT_NAME} "
            "(counterfoil sessions lists them)",
        )
    standing = request.store.standing_session(project, request.purpose)
    source = BindingSource.CREATED if standing.created else BindingSource.STANDING_REUSED
    return Bound(standing.session, source)


def _require_explicit(request: BindingRequest) -> Bound:
    identity = None if request.project is None else current_project_identity(request.project)
    if named := _named_source(request):
        return _bind_named(request.store, identity, *named)
    raise SessionBindingRefusal(
        RefusalKind.EXPLICIT_SESSION_REQUIRED,
        "This command requires an explicit session: name one with --session ID or "
        f"{SESSION_ENVIRONMENT_NAME} (counterfoil sessions lists them)",
    )


def _existing_only_in_project(
    request: BindingRequest, project: Path | ProjectRef
) -> Bound | Unbound:
    """Named session, else the Project's sole matching one, else unbound, never a choice."""
    store = request.store
    identity = current_project_identity(project)
    if named := _named_source(request):
        return _bind_named(store, identity, *named)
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
        f"{len(matches)} Counterfoil sessions are bound to this project. Name one with "
        f"--session ID or {SESSION_ENVIRONMENT_NAME}; "
        f"Counterfoil does not choose for you:\n{listing}",
    )


def _existing_only_anywhere(request: BindingRequest) -> Bound:
    """Session-addressed: named session, else the only saved one, else refuse."""
    store = request.store
    if named := _named_source(request):
        return _bind_named(store, None, *named)
    entries = store.sessions()
    if not entries:
        raise SessionBindingRefusal(
            RefusalKind.NO_SESSIONS, "No sessions yet. Run counterfoil open /path/to/project"
        )
    if len(entries) == 1:
        return Bound(
            _read_named(store, entries[0]["id"], BindingSource.SOLE), BindingSource.SOLE
        )
    listing = "\n".join(f"  {entry['id']}  {entry['project']}" for entry in entries)
    raise SessionBindingRefusal(
        RefusalKind.AMBIGUOUS,
        f"{len(entries)} saved sessions; name one (SESSION or {SESSION_ENVIRONMENT_NAME}). "
        f"Counterfoil does not choose for you:\n{listing}",
    )


def _environment_named(request: BindingRequest) -> str | None:
    """The environment's session, unless a purpose already names the Standing session."""
    if request.intent is Intent.REUSE_STANDING and request.purpose:
        return None  # A purpose names the Standing session explicitly.
    return environment_session_id(request.environment)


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
    environment = _environment_named(request)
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
    words = _WORDS[source]
    subject = words.subject.format(id=session_id)
    try:
        store.directory(session_id)
    except ValueError:
        raise SessionBindingRefusal(
            RefusalKind.UNKNOWN_SESSION,
            f"Invalid session ID {session_id!r} from {words.origin}; "
            f"run counterfoil sessions{words.unset_hint}",
            source=source,
        ) from None
    try:
        value = store.read(session_id)
    except (FileNotFoundError, NotADirectoryError):
        raise SessionBindingRefusal(
            RefusalKind.UNKNOWN_SESSION,
            f"{subject} is not saved in {store.root}; "
            f"run counterfoil sessions{words.unset_hint}",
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
        f"{subject} cannot be read ({reason}); run counterfoil sessions to pick another"
        f"{_WORDS[source].unset_hint}",
        source=source,
    )


def _mismatch_refusal(
    mismatch: ProjectMismatch, value: dict, identity: ProjectIdentity, source: BindingSource
) -> SessionBindingRefusal:
    subject = _WORDS[source].subject.format(id=value["id"])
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


@dataclass(frozen=True)
class _Words:
    """How refusals name one binding source and the way out of it (templates, no logic)."""

    origin: str  # where an invalid ID came from
    subject: str  # the session, {id}; leads a refusal sentence
    unset_hint: str  # appended to "run counterfoil sessions" when the source can be unset
    recovery: str  # the next action; {wanted} is the session to name, {launch} the way out


_NAME = SESSION_ENVIRONMENT_NAME
_WORDS = {
    BindingSource.ATTACHED: _Words(
        origin="the attached shell",
        subject="Attached shell session {id}",
        unset_hint="",
        recovery="Resume {wanted} (counterfoil sessions lists them).",
    ),
    BindingSource.EXPLICIT: _Words(
        origin="--session",
        subject="Session {id}",
        unset_hint="",
        recovery="Run counterfoil sessions and name {wanted} with --session.",
    ),
    BindingSource.ENVIRONMENT: _Words(
        origin=_NAME,
        subject=_NAME + " {id}",
        unset_hint=f", or unset it with env -u {_NAME} counterfoil ...",
        recovery=f"Unset it with env -u {_NAME} counterfoil ... or {{launch}}.",
    ),
    # The only saved session is read by ID, so an unreadable one still needs wording.
    BindingSource.SOLE: _Words(
        origin="the saved sessions",
        subject="Session {id}",
        unset_hint="",
        recovery="Run counterfoil sessions and name {wanted} with --session.",
    ),
}


def _recovery(source: BindingSource, wanted: str, *, owner: str | None = None) -> str:
    """The next action, named for the source that supplied the refused ID."""
    launch = f"launch from {owner}" if owner else f"set {_NAME} to {wanted}"
    return _WORDS[source].recovery.format(wanted=wanted, launch=launch)
