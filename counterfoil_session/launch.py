"""Native interactive providers inherit the user's terminal and project setup."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .context_budget import measure_launch_context
from .lifecycle import context_inventory
from .project import SETUP_PENDING, project_lock, safe_path
from .projection import ProjectionBuilder
from .providers import NATIVE_PROVIDERS, build_native_command
from .runtime_contracts import (
    BuiltProjection,
    InvocationPrincipal,
    ProjectionRequest,
    ProjectionSourceKind,
    RuntimeAddress,
)
from .store import LaunchCorrelation, Store, codex_session_id, now


def prompt_for(session: dict, attachment_id: str = "") -> str:
    clauses = "\n\n".join(f"{key}: {value}" for key, value in session["method"].items())
    digest = session.get("method_digest")
    digest_line = f", digest {digest}" if digest else ""
    context = session.get("context")
    context_block = ""
    if isinstance(context, str) and context:
        context_block = (
            "\n\nProject context supplied by Counterfoil (exact snapshot):\n"
            "<<<COUNTERFOIL_PROJECT_CONTEXT>>>\n"
            + context
            + "\n<<<END_COUNTERFOIL_PROJECT_CONTEXT>>>"
        )
    return (
        f"Counterfoil attachment {attachment_id}. "
        f"This terminal is attached to Counterfoil session {session['id']}, method revision "
        f"{session['method_revision']}{digest_line}.\n"
        "Use the following operator-selected work method alongside the "
        "project's existing instructions. "
        "Read applicable AGENTS.md/CLAUDE.md and the project's adopted method before work. "
        "These are concurrent responsibilities, not six mandatory stages or six agents. "
        "Respect existing domain owners, lane contracts, connector "
        "configuration and approval gates. "
        "This launch is not authorization to perform any task or external "
        "action. Wait for the user's task. "
        "Record concise decisions, evidence references, worker handoffs and "
        "unresolved gaps; do not expose private reasoning. "
        "Counterfoil observes visible provider logs and project records; prose does "
        "not enforce tool permissions.\n\n"
        + clauses
        + context_block
        + "\n\nExplicit association: "
        + json.dumps(
            {key: session.get(key) for key in ("work_ref", "lane_ref", "worker_ref")},
            ensure_ascii=False,
        )
        + " (null means unassigned; never infer work from another session)."
        + "\n\nSession purpose: "
        + (session.get("purpose") or "Awaiting user task")
    )


def _prompt_for_launch(session: dict, attachment_id: str) -> tuple[str, BuiltProjection | None]:
    """Use a pinned runtime projection only for an explicitly attributed v2 launch."""
    contract = session.get("runtime_contract")
    if not isinstance(contract, dict) or contract.get("schema") != "counterfoil-runtime-v2":
        return prompt_for(session, attachment_id), None
    from .project import load_runtime_registry

    authority = session.get("runtime_invocation")
    expected = {
        "agent_id",
        "invocation_id",
        "permitted_scopes",
        "owner_refs",
        "input_byte_budget",
    }
    if not isinstance(authority, dict) or set(authority) != expected:
        raise ValueError(
            "Migrated launch requires an explicit runtime_invocation authority declaration"
        )
    principal = InvocationPrincipal.from_dict(
        {key: authority[key] for key in expected - {"input_byte_budget"}}
    )
    address = RuntimeAddress(
        session["project_id"], contract["replica_id"], contract["runtime_id"]
    )
    registry = load_runtime_registry(Path(session["project"]))
    if (
        registry.store.project_id != address.project_id
        or registry.store.replica_id != address.replica_id
    ):
        raise ValueError("Runtime launch contract does not match the loaded project replica")
    view = registry.store.for_invocation(address, principal)
    if view.principal != principal:
        raise ValueError("Migrated launch declaration does not match saved authority")
    registry.store.save_projection_contract_source(
        address,
        ProjectionSourceKind.METHOD,
        "project-method",
        json.dumps(
            {
                "method_revision": session["method_revision"],
                "method_digest": session.get("method_digest"),
                "method": session["method"],
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
    )
    registry.store.save_projection_contract_source(
        address,
        ProjectionSourceKind.MANIFEST,
        "project-manifest",
        json.dumps(
            {
                "project_id": session["project_id"],
                "project_manifest": session.get("project_manifest"),
                "runtime_contract": contract,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
    )
    purpose = session.get("purpose") or "Awaiting user task"
    built = ProjectionBuilder().build(
        view,
        ProjectionRequest(
            runtime=address,
            agent_id=principal.agent_id,
            work_ref=session.get("work_ref"),
            purpose=f"Counterfoil attachment {attachment_id}. {purpose}",
            input_byte_budget=authority["input_byte_budget"],
        ),
    )
    return built.prompt, built


def _assert_runtime_projection_fresh(session: dict, projection: BuiltProjection | None) -> None:
    """Recheck exact persisted pins immediately before launch preparation continues."""
    with _runtime_projection_launch_guard(session, projection):
        return


@contextmanager
def _runtime_projection_launch_guard(
    session: dict,
    projection: BuiltProjection | None,
) -> Iterator[BuiltProjection | None]:
    """Hold project then runtime-state shared locks through native process creation."""
    if projection is None:
        yield None
        return
    from .project import load_runtime_registry

    authority = session.get("runtime_invocation")
    if not isinstance(authority, dict):
        raise ValueError("Migrated launch authority is unavailable")
    principal = InvocationPrincipal.from_dict(
        {
            key: authority[key]
            for key in ("agent_id", "invocation_id", "permitted_scopes", "owner_refs")
        }
    )
    selected = Path(session["project"])
    with project_lock(selected, write=False):
        registry = load_runtime_registry(selected)
        view = registry.store.for_invocation(projection.receipt.runtime, principal)
        if view.principal != principal:
            raise ValueError("Migrated launch declaration does not match saved authority")
        with view.guard_projection_launch(projection) as persisted:
            yield persisted


def provider_command(
    provider: str, session: dict, provider_id: str, extra: list[str]
) -> list[str]:
    prompt = prompt_for(session, provider_id)
    return _resolved_provider_command(provider, session, provider_id, extra, prompt)


def _resolved_provider_command(
    provider: str,
    session: dict,
    provider_id: str,
    extra: list[str],
    prompt: str,
) -> list[str]:
    command = build_native_command(provider, session, provider_id, extra, prompt)
    executable = shutil.which(command[0])
    if not executable:
        kind = "provider" if provider in NATIVE_PROVIDERS else "adapter executable"
        raise ValueError(f"{provider} {kind} is not installed on PATH")
    command[0] = executable
    return command


def _validate_managed_checkout(store: Store, saved: dict) -> None:
    """Keep pinned v2 input on its original checkout and selected replica."""
    managed = saved.get("managed_launch")
    if (
        not isinstance(managed, dict)
        or managed.get("schema") != "counterfoil-managed-session-snapshot-v2"
    ):
        return
    from .git_workspace import git_command
    from .project import directory_identity, load_project
    from .project_scope import _read_internal
    from .replica import _read_identity
    from .session_orchestration import ManagedSessionPlan, _read_intent_payload
    from .work_session import valid_work_session_id

    work_session_id = managed.get("work_session_id")
    if not valid_work_session_id(work_session_id):
        raise ValueError("Managed checkout has an invalid work-session identity")
    intent_path = store.root / "managed-launch" / f"{work_session_id}.json"
    try:
        plan = ManagedSessionPlan.from_dict(json.loads(_read_intent_payload(intent_path)))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValueError("Managed checkout launch intent is unavailable") from exc
    checkout = Path(saved["project"])
    if (
        plan.digest != managed.get("managed_plan_digest")
        or plan.start.digest != managed.get("start_plan_digest")
        or plan.start.worktree_path != str(checkout)
        or saved.get("work_session_id") != work_session_id
        or saved.get("project_id") != managed.get("project_id")
        or saved.get("work_ref") != managed.get("work_ref")
        or str(checkout) != managed.get("checkout")
        or plan.start.project_id != managed.get("project_id")
        or plan.start.project_kind != managed.get("project_kind")
        or plan.start.work_ref != managed.get("work_ref")
    ):
        raise ValueError("Managed checkout or project binding changed")
    try:
        if checkout.resolve(strict=True) != checkout or directory_identity(checkout) != (
            managed["checkout_device"],
            managed["checkout_inode"],
        ):
            raise ValueError("Managed checkout directory identity changed")
        if (
            git_command(checkout, "rev-parse", "--show-toplevel") != str(checkout)
            or git_command(checkout, "symbolic-ref", "-q", "HEAD") != plan.start.branch_ref
        ):
            raise ValueError("Managed checkout Git branch changed")
        common_text = git_command(checkout, "rev-parse", "--git-common-dir")
        common = Path(common_text)
        if not common.is_absolute():
            common = checkout / common
        common = common.resolve(strict=True)
        if common != Path(plan.start.repository.common_dir) or directory_identity(common) != (
            plan.start.repository.common_device,
            plan.start.repository.common_inode,
        ):
            raise ValueError("Managed checkout repository identity changed")
        if load_project(checkout)["project_id"] != (
            plan.start.root_project_id or plan.start.project_id
        ):
            raise ValueError("Managed checkout root project identity changed")
        if plan.start.project_kind == "internal":
            route = managed.get("project_route")
            if not isinstance(route, str) or not route.startswith(".counterfoil/projects/"):
                raise ValueError("Managed checkout internal project route changed")
            if (
                _read_internal(safe_path(checkout, route))["project_id"]
                != plan.start.project_id
            ):
                raise ValueError("Managed checkout internal project identity changed")
            identity_path = safe_path(
                checkout, f".counterfoil/state/projects/{plan.start.project_id}/replica.json"
            )
        else:
            if managed.get("project_route") != ".counterfoil/project.json":
                raise ValueError("Managed checkout main project route changed")
            identity_path = safe_path(checkout, ".counterfoil/state/replica.json")
        replica = _read_identity(identity_path, plan.start.project_id)
        if replica.replica_id != managed.get("replica_id") or (
            replica.device,
            replica.inode,
        ) != (managed["checkout_device"], managed["checkout_inode"]):
            raise ValueError("Managed checkout replica identity changed")
    except (OSError, KeyError) as exc:
        raise ValueError("Managed checkout or replica identity changed") from exc


def _launch_snapshot(store: Store, session_id: str) -> dict:
    saved = store.read(session_id)
    managed = saved.get("managed_launch")
    if (
        isinstance(managed, dict)
        and managed.get("schema") == "counterfoil-managed-session-snapshot-v2"
    ):
        if managed.get("work_session_id") != saved.get("work_session_id"):
            raise ValueError("Managed launch identity changed")
        _validate_managed_checkout(store, saved)
        return {**saved, **managed["session_context"]}
    refresh = getattr(store, "for_launch", None)
    if callable(refresh):
        selected_ref = (
            store.project_ref_for_session(session_id) if isinstance(store, Store) else None
        )
        snapshot = (
            refresh(session_id, project_ref=selected_ref)
            if selected_ref is not None
            else refresh(session_id)
        )
    else:
        snapshot = store.read(session_id)
    if not isinstance(snapshot, dict):
        raise ValueError(f"Session {session_id} did not read back as a record")
    return snapshot


def _method_digest(session: dict) -> str:
    supplied = session.get("method_digest")
    if isinstance(supplied, str) and supplied:
        return supplied
    encoded = json.dumps(
        session["method"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _text_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json_digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _refuse_pending_setup(session: dict) -> None:
    project = Path(session["project"])
    if safe_path(project, SETUP_PENDING).exists():
        raise ValueError(
            "Interrupted setup apply; run counterfoil setup apply with its original "
            "plan and expected plan digest to recover"
        )


def _session_budget_inventory(session: dict) -> dict:
    """Return the exact launch metadata retained by a legacy session."""
    return {
        "project": session["project"],
        "project_id": session.get("project_id"),
        "method_revision": session["method_revision"],
        "method_digest": session.get("method_digest"),
        "manifest": {},
        "sources": [],
    }


def _context_budget(session: dict, prompt: str) -> dict:
    """Measure inventory when retained session binding has live project metadata."""
    _refuse_pending_setup(session)
    project = Path(session["project"])
    managed = session.get("managed_launch")
    if (
        isinstance(managed, dict)
        and managed.get("schema") == "counterfoil-managed-session-snapshot-v2"
    ):
        inventory = _session_budget_inventory(session)
        report = measure_launch_context(session, prompt, inventory)
        report["sources"] = [
            {
                "source_id": row["source_id"],
                "path": row["path"],
                "sha256": row["sha256"],
                "utf8_bytes": row["utf8_bytes"],
                "transport": row["transport"],
                "omission_reason": row["omission_reason"],
            }
            for row in managed["resolution"]["sources"]
        ]
        return report
    if (
        session.get("method_source") == "project"
        and session.get("project_manifest") in (None, ".counterfoil/project.json")
        and (project / ".counterfoil/project.json").is_file()
    ):
        inventory = context_inventory(project)
    else:
        inventory = _session_budget_inventory(session)
    return measure_launch_context(session, prompt, inventory)


def _persist_instruction_snapshot(
    store: Store,
    session_id: str,
    launch_id: str,
    provider: str,
    started_at: str,
    session: dict,
    prompt: str,
    context_budget: dict,
    projection: BuiltProjection | None = None,
    command: list[str] | None = None,
) -> tuple[Path, str, str]:
    """Create the private, never-rewritten instruction record for one launch."""
    prompt_digest = _text_digest(prompt)
    supplied_context = None if projection is not None else session.get("context")
    context = supplied_context if isinstance(supplied_context, str) else ""
    context_digest = _text_digest(context)
    context_budget_digest = _json_digest(context_budget)
    folder = store.directory(session_id) / "launch-snapshots"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Launch snapshot directory must be a private directory")
    folder.chmod(0o700)
    path = folder / f"{launch_id}.json"
    payload = {
        "schema": "counterfoil-launch-instructions-v1",
        "launch_id": launch_id,
        "provider": provider,
        "prepared_at": started_at,
        "project": session["project"],
        "project_id": session.get("project_id"),
        **{key: session.get(key) for key in ("work_ref", "lane_ref", "worker_ref")},
        "method_source": session.get("method_source", "session"),
        "method_revision": session["method_revision"],
        "method_digest": _method_digest(session),
        "method": session["method"],
        "context": context,
        "context_digest": context_digest,
        "prompt": prompt,
        "prompt_digest": prompt_digest,
        "context_budget": context_budget,
        "context_budget_digest": context_budget_digest,
        "runtime_projection": (
            None
            if projection is None
            else {
                "projection_id": projection.receipt.projection_id,
                "digest": projection.receipt.digest,
                "receipt": projection.receipt.as_dict(),
                "unknown_provider_surfaces": list(projection.receipt.unknown_surfaces),
            }
        ),
        "status": "prepared",
    }
    managed = session.get("managed_launch")
    if (
        isinstance(managed, dict)
        and managed.get("schema") == "counterfoil-managed-session-snapshot-v2"
    ):
        payload.update(
            schema="counterfoil-launch-instructions-v2",
            managed_work_session_id=managed["work_session_id"],
            project_kind=managed["project_kind"],
            project_route=managed["project_route"],
            replica_id=managed["replica_id"],
            loadout_id=managed["loadout_id"],
            loadout_revision=managed["loadout_revision"],
            loadout_digest=managed["loadout_digest"],
            source_pins=managed["resolution"]["sources"],
            omissions=managed["resolution"]["omissions"],
            skill_states=managed["resolution"]["requested_skills"],
            provider_command=command,
            provider_cwd=session["project"],
            context_fully_supplied=managed["context_fully_supplied"],
        )
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        path.chmod(0o400)
    except BaseException:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        raise
    return path, prompt_digest, context_digest


def matching_codex_log(
    project: Path,
    marker: str,
    started: float,
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    """Link a new native log only through this launch's unique visible prompt."""
    inherited = os.environ if environment is None else environment
    home = Path(inherited.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    # Relative provider state is resolved from the child's actual working directory.
    root = (home if home.is_absolute() else project / home) / "sessions"
    today = datetime.now(UTC)
    for day in (today, today - timedelta(days=1)):
        for path in (root / day.strftime("%Y/%m/%d")).glob("*.jsonl"):
            try:
                if path.is_symlink() or path.stat().st_mtime < started:
                    continue
                with path.open("r", encoding="utf-8") as handle:
                    meta = json.loads(handle.readline(2_000_000))
                    if meta.get("type") != "session_meta":
                        continue
                    if Path(meta.get("payload", {}).get("cwd", "")) != project:
                        continue
                    for _ in range(40):
                        line = handle.readline(500_000)
                        if not line:
                            break
                        item = json.loads(line)
                        payload = item.get("payload", {})
                        if item.get("type") != "response_item" or payload.get("role") != "user":
                            continue
                        content = payload.get("content", [])
                        if any(
                            isinstance(block, dict) and marker in str(block.get("text", ""))
                            for block in content
                        ):
                            return path
            except (OSError, ValueError, TypeError):
                continue
    return None


@dataclass(frozen=True)
class ProcessProbe:
    state: str
    fingerprint: str | None = None
    reason: str = ""


def process_probe(pid: object) -> ProcessProbe:
    """Inspect only the requested PID's kernel identity, never arguments/environment."""
    if type(pid) is not int or not 0 < pid <= 2_147_483_647:
        return ProcessProbe("unknown", reason="No valid process ID was recorded.")
    try:
        if sys.platform == "darwin":
            return _darwin_process(pid)
        if sys.platform.startswith("linux"):
            # Field 22 is start ticks since boot; comm may contain spaces/parentheses.
            raw = (Path("/proc") / str(pid) / "stat").read_text()
            fields = raw[raw.rindex(")") + 2 :].split()
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            fingerprint = f"linux:{boot}:{fields[19]}"
            return ProcessProbe(
                "not-running" if fields[0] in {"Z", "X"} else "present", fingerprint
            )
    except FileNotFoundError:
        return ProcessProbe("not-running", reason="Process ID is absent.")
    except (OSError, ValueError, IndexError):
        return ProcessProbe("unknown", reason="Kernel process identity could not be read.")
    return ProcessProbe("unknown", reason="Process identity is unavailable on this platform.")


def _darwin_process(pid: int) -> ProcessProbe:
    import ctypes
    import errno

    class BSDInfo(ctypes.Structure):
        # Darwin proc_bsdinfo, from sys/proc_info.h. Names are never returned.
        _fields_ = [
            ("flags", ctypes.c_uint32),
            ("status", ctypes.c_uint32),
            ("xstatus", ctypes.c_uint32),
            ("pid", ctypes.c_uint32),
            ("ids", ctypes.c_uint32 * 8),
            ("names", ctypes.c_char * 48),
            ("scheduling", ctypes.c_uint32 * 6),
            ("start_seconds", ctypes.c_uint64),
            ("start_microseconds", ctypes.c_uint64),
        ]

    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    read_info = library.proc_pidinfo
    read_info.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    read_info.restype = ctypes.c_int
    info = BSDInfo()
    count = read_info(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
    if count == 0 and ctypes.get_errno() == errno.ESRCH:
        return ProcessProbe("not-running", reason="Process ID is absent.")
    if count != ctypes.sizeof(info) or info.pid != pid:
        return ProcessProbe("unknown", reason="Kernel process identity could not be read.")
    fingerprint = f"darwin:{info.start_seconds}:{info.start_microseconds}"
    return ProcessProbe("not-running" if info.status == 5 else "present", fingerprint)


def _identity_observation(pid: object, expected: object) -> dict:
    probe = process_probe(pid)
    state, reason = probe.state, probe.reason
    if state == "present":
        if not expected or not probe.fingerprint:
            state = "unknown"
            reason = "Start identity was not captured; PID existence cannot verify this worker."
        elif expected != probe.fingerprint:
            state = "not-running"
            reason = "Process ID belongs to a different start identity (PID reuse)."
        else:
            state = "running"
            reason = "Process ID and kernel start identity match."
    elif state == "not-running" and not reason:
        reason = "Process has exited and awaits collection; exit code is unavailable."
    return {"state": state, "reason": reason, "observed_at": now()}


def observed_launch(entry: dict) -> dict:
    """Derive current liveness without rewriting the launcher's historical receipt."""
    result = dict(entry, recorded_status=entry.get("status"), recorded=dict(entry))
    if entry.get("launcher") == "external":
        # Counterfoil never held this process; a PID probe would only invent an answer.
        result["process_observation"] = {
            "state": "unobservable",
            "reason": "Worker was started outside Counterfoil; its own launcher owns liveness.",
            "observed_at": now(),
        }
        return result
    if entry.get("status") in {"exited", "failed", "launch-failed"}:
        result["process_observation"] = {
            "state": "not-running",
            "reason": "Launcher recorded the outcome; this is a historical receipt.",
            "observed_at": now(),
        }
        return result
    observation = _identity_observation(entry.get("pid"), entry.get("process_fingerprint"))
    result["process_observation"] = observation
    result["status"] = observation["state"]
    result["launcher_observation"] = _identity_observation(
        entry.get("launcher_pid"), entry.get("launcher_fingerprint")
    )
    # No process probe can reconstruct wait()'s missing exit code or exit timestamp.
    result["exit_code"] = entry.get("exit_code")
    result["ended_at"] = entry.get("ended_at")
    return result


EXTERNAL_VEHICLES = ("cmux-lane", "headless", "subagent", "external")
WORKER_VIEW = (
    "id",
    "provider",
    "provider_session_id",
    "vehicle",
    "pane_id",
    "work_ref",
    "lane_ref",
    "worker_ref",
    "launcher",
    "started_at",
    "ended_at",
    "log_path",
)
_WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")


def claude_log_path(project: Path | str, provider_session_id: str) -> Path:
    """The native log Claude writes when the caller assigns the session id itself."""
    encoded = re.sub(r"[^a-zA-Z0-9]", "-", str(project))
    return Path.home() / ".claude" / "projects" / encoded / f"{provider_session_id}.jsonl"


def _bounded(value: object, label: str, limit: int = 500) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{label} needs 1–{limit} characters")
    return value.strip()


def register_external_worker(
    store: Store,
    session_id: str,
    provider: str,
    provider_session_id: str,
    *,
    vehicle: str,
    work_ref: str | None = None,
    lane: str | None = None,
    role: str | None = None,
    pane: str | None = None,
    log: str | None = None,
    identity_source: str = "operator-declared",
    match_confidence: str | None = None,
    workspace: dict | None = None,
) -> dict:
    """Bind a worker started outside Counterfoil to this session by its own session ID.

    Counterfoil did not compose this worker's instructions and the receipt says so.
    What the receipt does own is the identity binding — work, lane, role, vehicle,
    pane and native session ID — and the native log association that follows from
    it, so observation never has to guess which log belongs to which worker.
    `identity_source` records how the session ID was learned. `--self` never passes a
    heuristic or corroborated match: `resolve_self_identity` returns an environment-declared
    ID only when its log is an exact project match or is not written yet, and otherwise
    the single authoritative session active in the last minutes when no other session for
    the project was (a Codex session must also have started at the project root).
    """
    if provider not in ("claude", "codex"):
        raise ValueError("External worker observation supports claude or codex logs")
    if vehicle not in EXTERNAL_VEHICLES:
        raise ValueError(f"Vehicle must be one of {', '.join(EXTERNAL_VEHICLES)}")
    if not isinstance(provider_session_id, str) or not _WORKER_ID.fullmatch(
        provider_session_id
    ):
        raise ValueError("Provider session ID must be 1–200 identifier characters")
    if identity_source not in (
        "operator-declared",
        "provider-environment",
        "unique-recent-session",
    ):
        raise ValueError("Unknown worker identity source")
    if match_confidence not in (None, "authoritative", "corroborated", "heuristic"):
        raise ValueError("Unknown session match confidence")
    if workspace is not None and set(workspace) != {"fingerprint", "relative_cwd"}:
        raise ValueError("Workspace identity needs exactly fingerprint and relative_cwd")
    session = _launch_snapshot(store, session_id)
    if session.get("work_session_id") is not None:
        from .work_session_store import assert_work_session_writes_enabled

        assert_work_session_writes_enabled()
    project = Path(session["project"])
    work_ref = _bounded(work_ref, "Work reference", 1000) or session.get("work_ref")
    lane_ref = _bounded(lane, "Lane reference") or session.get("lane_ref")
    worker_ref = _bounded(role, "Worker role") or session.get("worker_ref")
    pane_id = _bounded(pane, "Pane ID", 200)
    if log is not None:
        path = Path(_bounded(log, "Log path", 4000) or "").expanduser().resolve()
    elif provider == "claude":
        path = claude_log_path(project, provider_session_id)
    else:
        raise ValueError("A codex worker needs --log naming its rollout .jsonl")
    if path.suffix != ".jsonl":
        raise ValueError("Native log must be a provider .jsonl log")
    if provider == "claude" and path.stem != provider_session_id:
        raise ValueError("A Claude log is named by its own session ID; these disagree")
    if provider == "codex" and codex_session_id(path, project) != provider_session_id:
        raise ValueError(
            "Codex log header does not carry this session ID for this project; "
            "an unproven log is never bound"
        )
    launch_id = uuid.uuid4().hex[:12]
    registered_at = now()
    entry = {
        "id": launch_id,
        "provider": provider,
        "provider_session_id": provider_session_id,
        "started_at": registered_at,
        "ended_at": None,
        "status": "external",
        "exit_code": None,
        "method_revision": session["method_revision"],
        "method_digest": _method_digest(session),
        "method_source": session.get("method_source", "session"),
        "project_id": session.get("project_id"),
        "work_ref": work_ref,
        "lane_ref": lane_ref,
        "worker_ref": worker_ref,
        "vehicle": vehicle,
        "pane_id": pane_id,
        "launcher": "external",
        "instructions_supplied": False,
        "instruction_status": "supplied-by-external-launcher",
        "instruction_snapshot": None,
        "prompt_digest": None,
        "context_digest": None,
        "pid": None,
        "process_fingerprint": None,
        "launcher_pid": None,
        "launcher_fingerprint": None,
        "log_path": str(path),
        "observation": "native-log-bound-by-declared-session-id",
        "log_support": (
            "assigned-by-session-id" if provider == "claude" else "declared-by-log-header"
        ),
        "identity_source": identity_source,
        "match_confidence": match_confidence,
        "workspace": workspace,
    }

    managed_id = session.get("work_session_id")
    lifecycle = None
    lifecycle_lock = nullcontext()
    if managed_id is not None:
        from .git_workspace import git_lifecycle_lock
        from .work_session import StartPlan
        from .work_session_store import WorkSessionStore

        lifecycle = WorkSessionStore(store.root)
        view = lifecycle.read(managed_id)
        intent = next(
            (event for event in view.events if event.kind == "provision-intent"), None
        )
        if intent is None:
            raise ValueError("Managed external worker lacks source-bound start intent")
        start_plan = StartPlan.from_dict(dict(intent.payload["plan"]))
        lifecycle_lock = git_lifecycle_lock(start_plan.repository)

    def change(value: dict) -> None:
        for item in value["launches"]:
            if item.get("provider_session_id") == provider_session_id:
                if managed_id is not None and all(
                    item.get(key) == entry.get(key)
                    for key in (
                        "provider",
                        "provider_session_id",
                        "vehicle",
                        "pane_id",
                        "work_ref",
                        "lane_ref",
                        "worker_ref",
                        "log_path",
                    )
                ):
                    entry["id"] = item["id"]
                    return
                raise ValueError(
                    f"Worker session {provider_session_id} is already bound to launch "
                    f"{item['id']}; an existing binding is never silently rebound"
                )
        value["launches"].append(entry)

    with lifecycle_lock:
        _validate_managed_checkout(store, session)
        if lifecycle is not None:
            from .work_session import WorkSessionState

            view = lifecycle.read(managed_id)
            if view.state is not WorkSessionState.ACTIVE or view.identity.work_ref != work_ref:
                raise ValueError("Managed external worker requires active selected Work")
            if view.identity.project_id != session.get("project_id"):
                raise ValueError("Managed external worker selected another project")
        store.update(session_id, change)
        store.add_source(session_id, provider, path, launch_id=entry["id"])
        if lifecycle is not None:
            payload = {
                "launch_id": entry["id"],
                "saved_session_id": session_id,
                "provider": provider,
                "provider_session_id": provider_session_id,
                "work_ref": work_ref,
                "launcher": "external",
            }
            digest = _json_digest(payload)
            retry = (
                "external-"
                + hashlib.sha256(f"{managed_id}:{provider_session_id}".encode()).hexdigest()[
                    :32
                ]
            )
            view = lifecycle.read(managed_id)
            prior = next((event for event in view.events if event.retry_key == retry), None)
            lifecycle.append(
                managed_id,
                expected_revision=view.revision if prior is None else prior.revision - 1,
                kind="launch-association",
                request_digest=digest,
                retry_key=retry,
                payload=payload,
            )
    return {**entry, "log_present": path.is_file()}


def worker_rows(store: Store, session_id: str) -> list[dict]:
    """Every launch receipt of this session with its current, non-rewriting view."""
    result = []
    for entry in store.read(session_id).get("launches", []):
        observed = observed_launch(entry)
        path = entry.get("log_path")
        result.append(
            {
                **{key: entry.get(key) for key in WORKER_VIEW},
                "recorded_status": observed.get("recorded_status"),
                "process_observation": observed["process_observation"],
                "log_present": bool(path) and Path(path).is_file(),
            }
        )
    return result


def launch(store: Store, session_id: str, provider: str, extra: list[str] | None = None) -> int:
    session = _launch_snapshot(store, session_id)
    managed_id = session.get("work_session_id")
    lifecycle = None
    lifecycle_lock = nullcontext()
    if managed_id is not None:
        from .git_workspace import git_lifecycle_lock
        from .work_session import StartPlan, WorkSessionState
        from .work_session_store import WorkSessionStore, assert_work_session_writes_enabled

        assert_work_session_writes_enabled()
        lifecycle = WorkSessionStore(store.root)
        view = lifecycle.read(managed_id)
        if view.state is not WorkSessionState.ACTIVE:
            raise ValueError("Managed legacy launch requires active selected Work")
        intent = next(
            (event for event in view.events if event.kind == "provision-intent"), None
        )
        if intent is None:
            raise ValueError("Managed legacy launch lacks source-bound start intent")
        start_plan = StartPlan.from_dict(dict(intent.payload["plan"]))
        lifecycle_lock = git_lifecycle_lock(start_plan.repository)
    _refuse_pending_setup(session)
    provider_id = str(uuid.uuid4())
    prompt, projection = _prompt_for_launch(session, provider_id)
    command = (
        provider_command(provider, session, provider_id, extra or [])
        if projection is None
        else _resolved_provider_command(provider, session, provider_id, extra or [], prompt)
    )
    launch_id = uuid.uuid4().hex[:12]
    started_at = now()
    entry: dict[str, object] = {}
    snapshot_path: Path | None = None
    starting_recorded = False

    def mark(**fields: object) -> None:
        def change(value: dict) -> None:
            for item in value["launches"]:
                if item["id"] == launch_id:
                    item.update(fields)

        store.update(session_id, change)

    process = None
    finished = threading.Event()
    watcher = None
    try:
        with _runtime_projection_launch_guard(session, projection):
            context_budget = _context_budget(session, prompt)
            snapshot_path, prompt_digest, context_digest = _persist_instruction_snapshot(
                store,
                session_id,
                launch_id,
                provider,
                started_at,
                session,
                prompt,
                context_budget,
                projection,
                command,
            )
            entry = {
                "id": launch_id,
                "provider": provider,
                "provider_session_id": provider_id if provider == "claude" else None,
                "started_at": started_at,
                "ended_at": None,
                "status": "starting",
                "exit_code": None,
                "method_revision": session["method_revision"],
                "method_digest": _method_digest(session),
                "method_source": session.get("method_source", "session"),
                "project_id": session.get("project_id"),
                **{key: session.get(key) for key in ("work_ref", "lane_ref", "worker_ref")},
                "instructions_supplied": False,
                "instruction_status": "prepared-in-native-argv",
                "instruction_snapshot": str(snapshot_path),
                "prompt_digest": prompt_digest,
                "context_digest": context_digest,
                "context_budget_digest": _json_digest(context_budget),
                "context_budget_status": context_budget["prompt"]["allocation_status"],
                "runtime_projection_id": (
                    None if projection is None else projection.receipt.projection_id
                ),
                "runtime_projection_digest": (
                    None if projection is None else projection.receipt.digest
                ),
                "pid": None,
                "process_fingerprint": None,
                "launcher_pid": os.getpid(),
                "launcher_fingerprint": process_probe(os.getpid()).fingerprint,
                "observation": (
                    "native-log-unlinked"
                    if provider in {"claude", "codex"}
                    else "native-log-unsupported"
                ),
                "log_support": (
                    "assigned-by-session-id"
                    if provider == "claude"
                    else "discoverable-by-unique-prompt"
                    if provider == "codex"
                    else "unsupported"
                ),
            }
            # The saved starting row is the durable reservation. Finish takes
            # this same lock and rereads workers; Popen runs only after release.
            with lifecycle_lock:
                if lifecycle is not None:
                    from .work_session import WorkSessionState

                    current = lifecycle.read(managed_id)
                    saved = store.read(session_id)
                    if (
                        current.state is not WorkSessionState.ACTIVE
                        or current.identity.project_id != session.get("project_id")
                        or current.identity.project_path != session.get("project")
                        or current.identity.work_ref != session.get("work_ref")
                        or saved.get("work_session_id") != managed_id
                        or saved.get("project_id") != session.get("project_id")
                        or saved.get("project") != session.get("project")
                        or saved.get("work_ref") != session.get("work_ref")
                    ):
                        raise ValueError("Managed legacy launch requires active selected Work")
                _validate_managed_checkout(store, session)
                store.update(session_id, lambda value: value["launches"].append(entry))
                starting_recorded = True
                if lifecycle is not None:
                    association = {
                        "launch_id": launch_id,
                        "saved_session_id": session_id,
                        "provider": provider,
                        "provider_session_id": entry["provider_session_id"],
                        "work_ref": session.get("work_ref"),
                        "launcher": "legacy-managed",
                    }
                    lifecycle.append(
                        managed_id,
                        expected_revision=current.revision,
                        kind="launch-association",
                        request_digest=_json_digest(association),
                        retry_key=f"legacy-launch-{launch_id}",
                        payload=association,
                    )
            project_label = session.get("project_id") or Path(session["project"]).name
            print(
                f"Counterfoil project {project_label}; method revision "
                f"{session['method_revision']} digest {_method_digest(session)[:12]}; "
                "instructions prepared.",
                file=sys.stderr,
                flush=True,
            )
            if provider == "claude":
                log = claude_log_path(session["project"], provider_id)
                store.add_source(session_id, provider, log, launch_id=launch_id)
                entry["observation"] = "native-log-path-assigned-by-session-id"
            environment = LaunchCorrelation(
                session_id,
                launch_id,
                session.get("project_id"),
                session.get("work_ref"),
                session["method_revision"],
            ).environment(dict(os.environ))
            process = subprocess.Popen(
                command,
                cwd=session["project"],
                env=environment,
                close_fds=True,
            )
        mark(
            status="running",
            pid=process.pid,
            process_fingerprint=process_probe(process.pid).fingerprint,
            instructions_supplied=True,
            instruction_status="supplied-via-native-argv",
            observation=entry["observation"],
        )
        if provider == "codex":
            started = datetime.fromisoformat(entry["started_at"]).timestamp()

            def follow_native_log() -> None:
                while not finished.is_set():
                    path = matching_codex_log(
                        Path(session["project"]),
                        f"Counterfoil attachment {provider_id}.",
                        started,
                        environment,
                    )
                    if path:
                        native_id = codex_session_id(path, Path(session["project"]))
                        if native_id is None:
                            finished.wait(1)
                            continue
                        mark(
                            observation="native-log-linked-by-unique-prompt",
                            log_path=str(path),
                            provider_session_id=native_id,
                        )
                        store.add_source(session_id, "codex", path, launch_id=launch_id)
                        return
                    finished.wait(1)

            watcher = threading.Thread(target=follow_native_log, daemon=True)
            watcher.start()
        while True:
            try:
                code = process.wait()
                break
            except KeyboardInterrupt:
                # Native child shares this terminal/process group and receives Ctrl-C.
                # Let it handle cancellation and cleanup, then wait for its actual exit.
                continue
        mark(status="exited" if code == 0 else "failed", exit_code=code, ended_at=now())
        return code if code >= 0 else 128 - code
    except BaseException as exc:
        if starting_recorded:
            try:
                mark(
                    status="launch-failed" if process is None else "interrupted",
                    ended_at=now() if process is None else None,
                    launcher_error_at=now(),
                    error=type(exc).__name__,
                )
            except BaseException:
                # Preserve the causal provider/preparation failure. A durable
                # starting row remains available for local reconciliation.
                pass
        elif snapshot_path is not None:
            snapshot_path.unlink(missing_ok=True)
        raise
    finally:
        finished.set()
        if watcher:
            watcher.join(timeout=2)
