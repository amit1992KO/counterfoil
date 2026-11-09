"""Private, external session state. Project status remains in its existing home."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .work_session import valid_work_session_id

if TYPE_CHECKING:
    from .project_scope import ProjectRef

_SESSION_LOCK_GUARD = threading.Lock()
_SESSION_LOCKS: dict[str, threading.RLock] = {}
_SESSION_LOCK_DEPTH = threading.local()
_SESSION_GENERATION = ".sessions-generation"
_DEFAULT_RUNTIME_INPUT_BYTE_BUDGET = 256_000

ASTRA_CORRELATION_ENVIRONMENT_NAMES = frozenset(
    {
        "ASTRA_SESSION_ID",
        "ASTRA_LAUNCH_ID",
        "ASTRA_PROJECT_ID",
        "ASTRA_WORK_REF",
        "ASTRA_METHOD_REVISION",
        "ASTRA_REPLICA_ID",
        "ASTRA_RUNTIME_ID",
        "ASTRA_INVOCATION_ID",
        "ASTRA_PROJECTION_PATH",
        "ASTRA_PROJECTION_DIGEST",
    }
)


@dataclass(frozen=True)
class LaunchCorrelation:
    """Explicit identity of this launch, never inferred from the parent process."""

    session_id: str
    launch_id: str
    project_id: str | None
    work_ref: str | None
    method_revision: int

    def environment(self, parent: dict[str, str]) -> dict[str, str]:
        values = {
            "ASTRA_SESSION_ID": self.session_id,
            "ASTRA_LAUNCH_ID": self.launch_id,
            "ASTRA_PROJECT_ID": self.project_id,
            "ASTRA_WORK_REF": self.work_ref,
            "ASTRA_METHOD_REVISION": str(self.method_revision),
        }
        if (
            not self.session_id
            or not self.launch_id
            or type(self.method_revision) is not int
            or self.method_revision < 1
            or any(
                value is not None and (type(value) is not str or not value)
                for value in values.values()
            )
        ):
            raise ValueError("Invalid explicit launch correlation")
        environment = {
            key: value
            for key, value in parent.items()
            if key not in ASTRA_CORRELATION_ENVIRONMENT_NAMES
        }
        environment.update({key: value for key, value in values.items() if value is not None})
        return environment


def codex_session_id(path: Path, project: Path) -> str | None:
    """Read the native identity only from an already launch-linked log header."""
    if (
        not path.is_absolute()
        or ".." in path.parts
        or path.suffix != ".jsonl"
        or any(p.is_symlink() for p in (path, *path.parents) if str(p) not in {"/tmp", "/var"})
    ):
        return None
    try:
        with path.open("rb") as handle:
            row = json.loads(handle.readline(2_000_000))
        payload = row.get("payload", {})
        if (
            row.get("type") == "session_meta"
            and isinstance(payload, dict)
            and isinstance(payload.get("cwd"), str)
            and Path(payload["cwd"]).resolve() == project.resolve()
            and isinstance(payload.get("id"), str)
            and 0 < len(payload["id"]) <= 500
        ):
            return payload["id"]
    except (OSError, ValueError, AttributeError):
        pass
    return None


def launch_source_binding(source: dict, receipt: dict, project: Path) -> dict:
    """Copy a historical launch association without consulting current selection."""
    native_id = receipt.get("provider_session_id")
    if (
        not native_id
        and source["provider"] == "codex"
        and receipt.get("log_path") == source["path"]
        and receipt.get("observation") == "native-log-linked-by-unique-prompt"
    ):
        native_id = codex_session_id(Path(source["path"]), project)
    return {
        **source,
        "work_ref": receipt.get("work_ref"),
        "run_id": receipt["id"],  # Historical saved-source alias, not a native ID.
        "launch_id": receipt["id"],
        "provider_session_id": native_id,
    }


BASE_METHOD_2_0 = {
    "WS00": (
        "Preserve information identity, source versions and exclusions. "
        "Distinguish direct observation, reported assertions, computation and "
        "inference. Bind material claims to inspectable evidence and its "
        "permitted use."
    ),
    "WS01": (
        "State the intended outcome, beneficiary, interpretation, alternatives, "
        "scope and acceptance. Respect the project's existing owners, lane "
        "contracts and approval boundaries; keep readiness, approval and "
        "execution separate."
    ),
    "WS02": (
        "Investigate consequential uncertainty. Record what alternatives an "
        "inquiry distinguishes, necessary support and the stopping condition. "
        "Assess independence, counterevidence, causal limits and unresolved "
        "questions."
    ),
    "WS03": (
        "Compare dated evidence and measurement definitions. Separate observation "
        "time from world time. Classify world, visibility, measurement or "
        "interpretation change only when supported; preserve the previous claim "
        "and its grounds."
    ),
    "WS04": (
        "Resume through authoritative project pointers and handoffs. Recheck "
        "material source versions and freshness, reopen affected conclusions, "
        "preserve failed reads and omissions, and trace actual worker identities."
    ),
    "WS05": (
        "Record learning as a scoped candidate with mechanism, supporting "
        "incidents and counterexamples. Use the project's existing review and "
        "promotion workflow. Assess structural fit before consequential reuse; "
        "narrow or retire failed learning."
    ),
}


METHOD_ADDITIONS = {
    "WS00": (
        " Use astra check for explicit structural findings; retain exact "
        "deciding evidence and source pins. Required evidence cannot be "
        "silently removed to fit a transport budget: use a lossless "
        "representation, an explicitly revised contract or budget, or "
        "stop."
    ),
    "WS01": (
        " Select explicit work, lane and worker references. Run astra "
        "check, correct findings at their named owners, then request an "
        "explicit digest-bound astra review; a clean structural check is "
        "not semantic acceptance."
    ),
    "WS02": (
        " Reconcile required capabilities against actual loads. Compare "
        "distinct control and treatment inputs, and require the baseline "
        "to precede the event. Missing or partial observations remain "
        "review questions."
    ),
    "WS03": (
        " Partition connector accounting by connector, account, billing "
        "period and lane; distinguish free calls, billed calls and unknown"
        " coverage before making quota claims."
    ),
    "WS04": (
        " Preview an exact astra handoff envelope, including metadata and "
        "omissions, before packing. Use only a fresh assessment with an "
        "explicit accepted or qualified review and preserve its limits. "
        "Checks run on explicit requests, not automatically on every "
        "native tool use."
    ),
    "WS05": (
        " Preserve correction, owner update, review, application and "
        "outcome as separate evidence. Citing or discussing an unpromoted "
        "candidate is neither proven reuse nor a promotion violation; "
        "applying it requires the existing owner's promotion and "
        "structural-fit rules."
    ),
}
DEFAULT_METHOD = {key: value + METHOD_ADDITIONS[key] for key, value in BASE_METHOD_2_0.items()}


def now() -> str:
    return datetime.now(UTC).isoformat()


def state_root(value: str | Path | None = None) -> Path:
    return (
        Path(value or os.environ.get("ASTRA_STATE_DIR", "~/.local/state/astra"))
        .expanduser()
        .resolve()
    )


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def session_root_lock(root: Path, *, write: bool = True) -> Iterator[None]:
    """Cooperatively serialize saved-session publication for one state root."""
    root = root.expanduser().absolute()
    key = str(root)
    with _SESSION_LOCK_GUARD:
        local = _SESSION_LOCKS.setdefault(key, threading.RLock())
    with local:
        active = getattr(_SESSION_LOCK_DEPTH, "active", set())
        if key in active:
            yield
            return
        parent = root.parent
        if write:
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            raise ValueError("Astra session state parent must be an exact directory") from exc
        try:
            fcntl.flock(parent_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            _SESSION_LOCK_DEPTH.active = active | {key}
            try:
                yield
            finally:
                _SESSION_LOCK_DEPTH.active = active
        finally:
            os.close(parent_fd)


def session_root_generation(root: Path) -> int:
    """Read the generation advanced after each cooperative session mutation."""
    path = root.expanduser().absolute() / _SESSION_GENERATION
    if not path.exists() and not path.is_symlink():
        return 0
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128:
        raise ValueError("Saved-session generation is unavailable or unsafe")
    try:
        value = json.loads(path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Saved-session generation is malformed") from exc
    if type(value) is not int or value < 0:
        raise ValueError("Saved-session generation is malformed")
    return value


def _advance_session_generation(root: Path) -> int:
    generation = session_root_generation(root) + 1
    atomic_json(root / _SESSION_GENERATION, generation)
    return generation


class ProjectMismatch(StrEnum):
    """Why a saved session does not belong to a Project target."""

    LEGACY = "legacy"  # saved without any project binding
    FOREIGN = "foreign"  # another path, method source, declaration route or private state
    IDENTITY_CHANGED = "identity-changed"  # same place, but the Project ID or replica changed


@dataclass(frozen=True)
class ProjectIdentity:
    """What a Project target presents to saved sessions right now."""

    path: str
    project_id: str
    manifest: str
    private_state_root: str | None = None  # internal projects only
    replica_id: str | None = None  # internal projects only

    @property
    def internal(self) -> bool:
        return self.private_state_root is not None


def current_project_identity(project: Path | ProjectRef) -> ProjectIdentity:
    """Read the target's identity without building context or writing anything."""
    from .project import MANIFEST, project_identity
    from .project_scope import ProjectRef, load_project_ref

    if isinstance(project, ProjectRef):
        load_project_ref(project)  # A stale reference is a caller error, not a mismatch.
        internal = project.kind == "internal"
        return ProjectIdentity(
            path=str(project.repository),
            project_id=project.project_id,
            manifest=str(project.declaration_path.relative_to(project.repository)),
            private_state_root=str(project.private_state_root) if internal else None,
            replica_id=project.replica_id if internal else None,
        )
    path = project.expanduser().resolve(strict=True)
    try:
        project_id = project_identity(path)
    except FileNotFoundError as exc:
        raise ValueError(f"Project {path} is not adopted; run astra init {path}") from exc
    return ProjectIdentity(path=str(path), project_id=project_id, manifest=MANIFEST)


@dataclass(frozen=True)
class StandingSession:
    """A Standing session's stored record and whether this call created it."""

    session: dict
    created: bool


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def directory(self, session_id: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", session_id):
            raise ValueError("Invalid session ID")
        return self.root / "sessions" / session_id

    def read(self, session_id: str) -> dict:
        return json.loads((self.directory(session_id) / "session.json").read_text())

    @staticmethod
    def belongs_to(session: dict, identity: ProjectIdentity) -> ProjectMismatch | None:
        """Read-only identity check: None when the saved session belongs to the Project.

        Path, Project ID, method source and declaration route must match; an internal
        Project also needs its private state root and Replica ID. This is the identity half
        of launch-time resolution, without the context load or the Invocation write.
        """
        from .project import MANIFEST

        if session.get("method_source") != "project" or "project_id" not in session:
            return ProjectMismatch.LEGACY
        route = session.get("project_manifest")
        if identity.internal:
            same_place = (
                route == identity.manifest
                and session.get("private_state_root") == identity.private_state_root
            )
        else:
            same_place = route in (None, MANIFEST)  # Older main sessions carry no route.
        if session.get("project") != identity.path or not same_place:
            return ProjectMismatch.FOREIGN
        if session["project_id"] != identity.project_id or (
            identity.internal and session.get("replica_id") != identity.replica_id
        ):
            return ProjectMismatch.IDENTITY_CHANGED
        return None

    def pin_managed_launch(self, session_id: str, snapshot: dict) -> dict:
        """Publish one exact v2 resolution; a retry cannot replace pinned bytes."""
        if snapshot.get("schema") != "astra-managed-session-snapshot-v2":
            raise ValueError("Invalid managed launch snapshot")

        def change(value: dict) -> dict:
            if value.get("work_session_id") != snapshot.get("work_session_id"):
                raise ValueError("Managed launch belongs to another work session")
            if value.get("project_id") != snapshot.get("project_id"):
                raise ValueError("Managed launch belongs to another project")
            previous = value.get("managed_launch")
            if previous is not None:
                if json.dumps(previous, sort_keys=True) != json.dumps(snapshot, sort_keys=True):
                    raise ValueError("Managed launch pin differs from saved session")
                return previous
            value["managed_launch"] = snapshot
            return snapshot

        return self.update(session_id, change)

    def create(
        self,
        project: Path | ProjectRef,
        purpose: str = "",
        sources: list[dict] | None = None,
        *,
        project_bound: bool = False,
        work_session_id: str | None = None,
    ) -> dict:
        from .project_scope import ProjectRef

        if work_session_id is not None and not valid_work_session_id(work_session_id):
            raise ValueError("Invalid work-session ID")
        if work_session_id is not None and not project_bound:
            raise ValueError("Managed saved sessions must be project-bound")
        project_ref = project if isinstance(project, ProjectRef) else None
        if project_ref is not None:
            from .project_scope import load_project_ref

            load_project_ref(project_ref)
            if project_ref.kind == "internal" and not project_bound:
                raise ValueError("Internal saved sessions must be project-bound")
            replica_id = (
                project_ref.require_replica() if project_ref.kind == "internal" else None
            )
            project = project_ref.repository
        else:
            project = project.expanduser().resolve(strict=True)
        if not project.is_dir():
            raise ValueError("Project must be a directory")
        if self.root.is_relative_to(project):
            raise ValueError("Astra state must be outside the project; select --state-dir")
        created_at = now()
        bound_context = None
        if project_bound:
            from .project import project_context, project_context_for

            bound_context = (
                project_context_for(project_ref)
                if project_ref is not None
                else project_context(project)
            )
        if work_session_id is not None:
            from .work_session import WorkSessionState
            from .work_session_store import WorkSessionStore

            # Journal read precedes the saved-session root lock in the global order.
            try:
                lifecycle = WorkSessionStore(self.root).read(work_session_id)
            except FileNotFoundError as exc:
                raise ValueError(
                    "Managed saved-session binding requires an existing work session"
                ) from exc
            if (
                lifecycle.identity.project_id != bound_context["project_id"]
                or lifecycle.identity.project_path != str(project)
                or lifecycle.state in {WorkSessionState.FINISHED, WorkSessionState.ABANDONED}
            ):
                raise ValueError("Managed saved-session binding does not match active work")
            if (
                project_ref is not None
                and project_ref.kind == "internal"
                and (
                    lifecycle.identity.project_kind != "internal"
                    or lifecycle.identity.replica_id != project_ref.require_replica()
                )
            ):
                raise ValueError("Managed saved-session replica binding differs")
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with session_root_lock(self.root):
            if work_session_id is not None and any(
                self.read(item["id"]).get("work_session_id") == work_session_id
                for item in self.sessions()
            ):
                raise ValueError("Managed work session already has a saved session")
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            root_fd = os.open(self.root, directory_flags)
            try:
                try:
                    os.mkdir("sessions", 0o700, dir_fd=root_fd)
                except FileExistsError:
                    pass
                try:
                    sessions_fd = os.open("sessions", directory_flags, dir_fd=root_fd)
                except OSError as exc:
                    raise ValueError(
                        "Astra state sessions directory is unavailable or unsafe"
                    ) from exc
                try:
                    for _ in range(32):
                        session_id = (
                            datetime.now(UTC).strftime("%Y%m%d-") + uuid.uuid4().hex[:10]
                        )
                        try:
                            os.mkdir(session_id, 0o700, dir_fd=sessions_fd)
                        except FileExistsError:
                            continue
                        folder_fd = os.open(session_id, directory_flags, dir_fd=sessions_fd)
                        try:
                            value = {
                                "id": session_id,
                                "project": str(project),
                                "purpose": purpose[:4000],
                                "work_ref": None,
                                "lane_ref": None,
                                "worker_ref": None,
                                "created_at": created_at,
                                "method_revision": 1,
                                "method": dict(DEFAULT_METHOD),
                                "sources": sources or [],
                                "revisions": [
                                    {
                                        "revision": 1,
                                        "at": created_at,
                                        "reason": "Session created",
                                        "method": dict(DEFAULT_METHOD),
                                    }
                                ],
                                "launches": [],
                                "source_versions": {},
                                "source_changes": [],
                            }
                            if bound_context is not None:
                                value.update(bound_context)
                                value["revisions"] = []
                            if project_ref is not None and project_ref.kind == "internal":
                                value["replica_id"] = replica_id
                                value["private_state_root"] = str(
                                    project_ref.private_state_root
                                )
                            if work_session_id is not None:
                                value["work_session_id"] = work_session_id
                            fd = os.open(
                                "session.json",
                                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                0o600,
                                dir_fd=folder_fd,
                            )
                            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                                json.dump(value, handle, ensure_ascii=False, indent=2)
                                handle.write("\n")
                                handle.flush()
                                os.fsync(handle.fileno())
                            _advance_session_generation(self.root)
                            return value
                        finally:
                            os.close(folder_fd)
                finally:
                    os.close(sessions_fd)
            finally:
                os.close(root_fd)
        raise RuntimeError(
            "Unable to allocate a unique session ID; existing sessions preserved"
        )

    def project_ref_for_session(self, session_id: str) -> ProjectRef | None:
        """Recover the selected internal project from one saved session identity."""
        from .project_scope import resolve_project

        value = self.read(session_id)
        if value.get("method_source") != "project":
            return None
        manifest = value.get("project_manifest")
        if manifest in (None, ".astra/project.json"):
            return None
        if not isinstance(manifest, str):
            raise ValueError("Saved-session project route is invalid")
        private_root = value.get("private_state_root")
        if not isinstance(private_root, str):
            raise ValueError("Saved-session private state root is missing")
        private_path = Path(private_root)
        if (
            not private_path.is_absolute()
            or private_path.parent.name != "projects"
            or private_path.name != value.get("project_id")
        ):
            raise ValueError("Saved-session private state root is invalid")
        ref = resolve_project(
            Path(value["project"]),
            value.get("project_id"),
            state_root=private_path.parent.parent,
        )
        if (
            ref.kind != "internal"
            or manifest != str(ref.declaration_path.relative_to(ref.repository))
            or ref.private_state_root != private_path
        ):
            raise ValueError("Saved-session project route changed")
        return ref

    def for_launch(self, session_id: str, *, project_ref: ProjectRef | None = None) -> dict:
        """Resolve project policy at launch; a session draft never overrides it."""
        value = self.read(session_id)
        if project_ref is None:
            project_ref = self.project_ref_for_session(session_id)
        if project_ref is not None:
            from .project_scope import load_project_ref

            load_project_ref(project_ref)
            if (
                value.get("project") != str(project_ref.repository)
                or value.get("project_id") != project_ref.project_id
                or value.get("method_source") != "project"
                or value.get("project_manifest")
                != str(project_ref.declaration_path.relative_to(project_ref.repository))
                or (
                    project_ref.kind == "internal"
                    and value.get("private_state_root") != str(project_ref.private_state_root)
                )
            ):
                raise ValueError("Session belongs to a different project")
            if project_ref.kind == "internal" and (
                value.get("replica_id") != project_ref.require_replica()
            ):
                raise ValueError("Saved-session replica identity changed")
        if value.get("method_source") == "project":
            from .project import load_runtime_registry, project_context, project_context_for
            from .runtime_contracts import InvocationPrincipal, RecordScope

            context = (
                project_context_for(project_ref)
                if project_ref is not None
                else project_context(Path(value["project"]))
            )
            if context["project_id"] != value["project_id"]:
                raise ValueError("Project identity changed; select the intended project again")
            value.update(context)
            if "runtime_contract" in context:
                registry = load_runtime_registry(Path(value["project"]))
                root = registry.project_runtime()
                contract = context["runtime_contract"]
                if root.address.runtime_id != contract["runtime_id"]:
                    raise ValueError("Runtime launch authority does not match the project root")
                owner_refs = () if root.owner_ref is None else (root.owner_ref,)
                principal = InvocationPrincipal(
                    agent_id=None,
                    invocation_id=f"launch:{session_id}",
                    permitted_scopes=frozenset(
                        {
                            RecordScope.PROJECT_COMMON,
                            RecordScope.ENTITY_SPECIFIC,
                            RecordScope.INVOCATION_SPECIFIC,
                        }
                    ),
                    owner_refs=owner_refs,
                )
                with registry.store.transaction(write=True) as database:
                    registry.store.save_invocation_in_transaction(
                        database,
                        root.address,
                        principal,
                    )
                value["runtime_invocation"] = principal.as_dict() | {
                    "input_byte_budget": _DEFAULT_RUNTIME_INPUT_BYTE_BUDGET
                }
        return value

    def project_session(self, project: Path, purpose: str = "") -> dict:
        """Reuse only this checkout's session with the same work purpose."""
        from .project import project_context

        project = project.expanduser().resolve(strict=True)
        purpose = purpose[:4000]
        context = project_context(project)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(
            self.root / ".project-sessions.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for entry in self.sessions():
                if entry["project"] != str(project) or entry.get("purpose", "") != purpose:
                    continue
                value = self.read(entry["id"])
                if (
                    value.get("project_id") == context["project_id"]
                    and value.get("method_source") == "project"
                ):
                    return self.for_launch(value["id"])
            return self.create(project, purpose, project_bound=True)

    def standing_session(
        self, project: Path | ProjectRef, purpose: str = ""
    ) -> StandingSession:
        """Reuse or create the main Project's Standing session for this purpose.

        Runs under the store-wide project-sessions lock, so concurrent callers share one
        session. Unlike ``project_session`` it returns the stored record as saved: no
        launch-time policy resolution and no runtime Invocation write.
        """
        from .project_scope import ProjectRef

        if isinstance(project, ProjectRef) and project.kind == "internal":
            raise ValueError("Internal projects have no standing session")
        identity = current_project_identity(project)
        purpose = purpose[:4000]
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(
            self.root / ".project-sessions.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for entry in self.sessions():
                if entry["project"] != identity.path or entry.get("purpose", "") != purpose:
                    continue
                try:
                    value = self.read(entry["id"])
                except (OSError, ValueError):
                    continue
                if self.belongs_to(value, identity) is None:
                    return StandingSession(value, created=False)
            return StandingSession(
                self.create(Path(identity.path), purpose, project_bound=True), created=True
            )

    def update(self, session_id: str, change: Callable[[dict], Any]) -> Any:
        folder = self.directory(session_id)
        if not (folder / "session.json").is_file():
            raise FileNotFoundError("Session does not exist")
        fd = os.open(folder / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = self.read(session_id)
            immutable = {
                key: (key in value, value.get(key))
                for key in (
                    "id",
                    "project",
                    "project_id",
                    "project_manifest",
                    "private_state_root",
                    "replica_id",
                    "work_session_id",
                )
            }
            result = change(value)
            if any(
                (key in value, value.get(key)) != original
                for key, original in immutable.items()
            ):
                raise ValueError("Saved-session project or work-session identity is immutable")
            with session_root_lock(self.root):
                atomic_json(folder / "session.json", value)
                _advance_session_generation(self.root)
            return result

    def sessions(self) -> list[dict]:
        result = []
        for path in (self.root / "sessions").glob("*/session.json"):
            try:
                value = self.read(path.parent.name)
                result.append(
                    {
                        key: value[key]
                        for key in ("id", "project", "purpose", "created_at", "method_revision")
                    }
                )
            except (OSError, ValueError, KeyError):
                continue
        return sorted(result, key=lambda item: item["created_at"], reverse=True)

    def revise(self, session_id: str, expected: int, method: dict, reason: str) -> dict:
        if type(expected) is not int:
            raise ValueError("expected_revision must be an integer")
        if not isinstance(method, dict) or set(method) != set(DEFAULT_METHOD):
            raise ValueError("Provide all six WS00–WS05 instructions")
        if any(
            not isinstance(v, str) or not v.strip() or len(v) > 8000 for v in method.values()
        ):
            raise ValueError("Each workstream needs 1–8000 characters")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000:
            raise ValueError("Provide a change reason of 1–2000 characters")

        if self.read(session_id).get("method_source") == "project":
            # Refresh project/runtime policy before taking the session-record lock.
            # Launches use project -> runtime-state -> session-record ordering.
            current = self.for_launch(session_id)

            def draft(value: dict) -> dict:
                if current["method_revision"] != expected or value.get("method_draft"):
                    raise RevisionConflict(
                        "Project changed or a draft exists. "
                        "Apply or discard the saved draft first."
                    )
                value["method_draft"] = {
                    "expected_revision": expected,
                    "expected_digest": current["method_digest"],
                    "method": dict(method),
                    "reason": reason.strip(),
                    "at": now(),
                }
                return {
                    "draft": True,
                    "revision": expected,
                    "method": dict(method),
                    "apply_command": f"astra --state-dir {shlex.quote(str(self.root))} "
                    f"method apply --session {session_id} "
                    f"--expected-revision {expected}",
                }

            return self.update(session_id, draft)

        def change(value: dict) -> dict:
            if value["method_revision"] != expected:
                raise RevisionConflict(
                    "Method changed since you opened it. Reload before saving."
                )
            revision = expected + 1
            value["method_revision"] = revision
            value["method"] = dict(method)
            value["revisions"].append(
                {
                    "revision": revision,
                    "at": now(),
                    "reason": reason.strip(),
                    "method": dict(method),
                }
            )
            return {"revision": revision, "method": dict(method)}

        return self.update(session_id, change)

    def select_work(
        self,
        session_id: str,
        work_ref: str | None,
        *,
        lane: str | None = None,
        worker: str | None = None,
        project_ref: ProjectRef | None = None,
    ) -> dict:
        from .assessment import inspect_work

        selected_ref = project_ref or self.project_ref_for_session(session_id)
        session = self.for_launch(session_id, project_ref=selected_ref)
        if session.get("method_source") != "project":
            raise ValueError("Work selection requires a project-bound session")
        for value in (lane, worker):
            if value is not None and (
                not isinstance(value, str) or not value.strip() or len(value) > 500
            ):
                raise ValueError("Lane and worker references need 1–500 characters")
        if work_ref is not None:
            inspect_work(selected_ref or Path(session["project"]), work_ref, sources=[])
        association = {
            "work_ref": work_ref,
            "lane_ref": lane if work_ref else None,
            "worker_ref": worker if work_ref else None,
        }

        def change(value: dict) -> dict:
            if selected_ref is not None:
                from .project_scope import load_project_ref

                load_project_ref(selected_ref)
            if value.get("project_id") != session["project_id"]:
                raise ValueError("Session project identity changed")
            value.update(association)
            return {
                "session_id": session_id,
                "project_id": session["project_id"],
                **association,
            }

        return self.update(session_id, change)

    def add_source(
        self, session_id: str, provider: str, path: Path, *, launch_id: str | None = None
    ) -> None:
        if provider not in ("claude", "codex"):
            raise ValueError("Provider must be claude or codex")
        source = {"provider": provider, "path": str(path.expanduser().resolve())}
        if path.suffix not in (".jsonl", ".output"):
            raise ValueError("Source must be a provider .jsonl or .output log")

        def change(value: dict) -> None:
            # Existing source associations never change when work selection changes.
            if any(
                item["provider"] == provider and item["path"] == source["path"]
                for item in value["sources"]
            ):
                return
            associated = dict(source)
            if launch_id is not None:
                receipt = next(
                    (
                        item
                        for item in value["launches"]
                        if item["id"] == launch_id and item["provider"] == provider
                    ),
                    None,
                )
                if receipt is None:
                    raise ValueError("Native source requires a matching saved launch receipt")
                associated = launch_source_binding(source, receipt, Path(value["project"]))
            else:
                associated.update(work_ref=None, run_id=None)
            value["sources"].append(associated)

        self.update(session_id, change)


class RevisionConflict(ValueError):
    pass
