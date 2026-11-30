"""Installed Counterfoil session shell: enter first, select a provider afterwards."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import io
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Mapping
from pathlib import Path

from . import __version__
from .launch import EXTERNAL_VEHICLES, launch
from .providers import provider_names
from .session_binding import (
    BindingRequest,
    Intent,
    SessionBindingRefusal,
    environment_session_id,
    require_bound,
)
from .store import Store, state_root

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def base_command(store: Store) -> list[str]:
    return [
        sys.executable,
        str(Path(__file__).with_name("run.py")),
        "--state-dir",
        str(store.root),
    ]


def server_info(store: Store, session_id: str) -> dict | None:
    try:
        info = json.loads((store.directory(session_id) / "server.json").read_text())
        port = info["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            return None
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/health",
            headers={"X-Counterfoil-Token": info["token"]},
        )
        # No proxy environment may forward local session credentials elsewhere.
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request, timeout=1
        ) as response:
            health = json.load(response)
        if not isinstance(health, dict):
            return None
        return (
            {**info, "app_version": health.get("app_version")}
            if health.get("session") == session_id
            else None
        )
    except urllib.error.HTTPError as exc:
        exc.close()
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def ensure_server(store: Store, session_id: str) -> dict:
    store.read(session_id)
    folder = store.directory(session_id)
    fd = os.open(folder / ".server-start.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if info := server_info(store, session_id):
            if info.get("app_version") == __version__:
                return info
            # Only replace a positively identified older inspector, never a PID
            # or a native worker. Missing version is the original health schema.
            version = info.get("app_version")
            try:
                outdated = version is None or (
                    len(version.split(".")) == 3
                    and tuple(int(v) for v in version.split("."))
                    < tuple(int(v) for v in __version__.split("."))
                )
            except (AttributeError, ValueError, TypeError):
                outdated = False
            if not outdated:
                raise RuntimeError(
                    "Inspector version is newer or unknown; "
                    "use the matching installed Counterfoil version"
                )
            _stop_server(store, session_id, info)
        with (folder / "server.log").open("ab") as output:
            process = subprocess.Popen(
                base_command(store) + ["serve", session_id],
                cwd=PACKAGE_ROOT,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                start_new_session=True,
            )
        for _ in range(80):
            if (info := server_info(store, session_id)) and info.get(
                "app_version"
            ) == __version__:
                return info
            if process.poll() is not None:
                raise RuntimeError(f"Inspector did not start; see {folder / 'server.log'}")
            time.sleep(0.1)
        raise RuntimeError(f"Inspector did not become ready; see {folder / 'server.log'}")


def inspect_session(store: Store, session_id: str, browser: bool = True) -> str:
    info = ensure_server(store, session_id)
    url = f"http://127.0.0.1:{info['port']}/#token={info['token']}"
    if browser:
        webbrowser.open(url)
    return url


def stop_inspector(store: Store, session_id: str) -> None:
    info = server_info(store, session_id)
    if not info:
        print("Inspector is not running. Session state is preserved.")
        return
    _stop_server(store, session_id, info)
    print("Inspector stopped. Native workers and session state are preserved.")


def _stop_server(store: Store, session_id: str, info: dict) -> None:
    """Use the original authenticated stop contract, including old servers."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}/api/stop",
        data=b"{}",
        headers={"X-Counterfoil-Token": info["token"], "Content-Type": "application/json"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        request, timeout=3
    ) as response:
        json.load(response)
    for _ in range(40):
        current = server_info(store, session_id)
        if current is None or current["token"] != info["token"]:
            return
        time.sleep(0.1)
    raise RuntimeError("Inspector acknowledged stop but shutdown is not yet confirmed")


def addressed_session(store: Store, explicit: str | None, attached: str | None = None) -> str:
    """The Saved session a session-addressed command acts on (Session binding, no Project).

    Attached shell, then the explicit ID, then COUNTERFOIL_SESSION_ID (exported into every
    Counterfoil-launched worker: a binding made at launch, not an ambient choice made now), then
    the only saved session. A refusal is a ``ValueError`` the CLI edge prints as usual.
    """
    request = BindingRequest(
        store=store,
        intent=Intent.EXISTING_ONLY,
        environment=os.environ,
        attached=attached,
        explicit=explicit,
    )
    return require_bound(request).session_id


def print_status(store: Store, session_id: str, view: str = "status") -> None:
    from .app import Inspector

    data = Inspector(store, session_id).state()
    session = data["session"]
    print(
        f"Counterfoil {session_id} · revision {session['method_revision']}\n"
        f"{session['project']}"
    )
    if view in ("status", "lanes"):
        for lane in data.get("lanes", []):
            print(
                f"  {lane['id']:<14} {lane.get('status', 'unknown'):<22} "
                f"worker: {lane.get('worker_status', 'unobserved')}"
            )
    if view in ("status", "ws"):
        for workstream in data.get("workstreams", []):
            print(
                f"  {workstream['id']} {workstream['name']}: "
                f"{len(workstream.get('items', []))} evidence items; "
                f"{len(workstream.get('gaps', []))} gaps"
            )
    if view == "events":
        for event in data.get("events", [])[-25:]:
            print(
                f"  {event.get('time', '?')} [{event.get('lane', '?')}] "
                f"{event.get('label', event.get('kind', '?'))}"
            )
    errors = data.get("errors", [])
    for error in errors[:8]:
        print(f"  observation issue: {error}")
    if len(errors) > 8:
        print(f"  observation issue: … and {len(errors) - 8} more; see 'inspect'")
    for limit in data.get("limits", []):
        if limit.startswith("Record observation "):
            print(f"  observation limit: {limit}")
    print("Inspect with 'inspect'; evidence counts do not establish acceptance.")


def worker_dispatch(args: argparse.Namespace, store: Store, session_id: str) -> int:
    """Bind or list the workers of one named session; never of a guessed one."""
    from .launch import register_external_worker, worker_rows

    session_id = addressed_session(store, getattr(args, "session", None), attached=session_id)
    if args.worker_action == "register":
        identity = None
        if args.self_identity:
            from .native_sessions import AmbiguousIdentity, printable, resolve_self_identity
            from .repo_fingerprint import user_state_dir

            try:
                identity = resolve_self_identity(
                    Path(store.read(session_id)["project"]),
                    state_dir=user_state_dir(),
                    provider=args.provider,
                )
            except AmbiguousIdentity as refusal:
                print(f"Counterfoil: {printable(str(refusal))}", file=sys.stderr)
                for candidate in refusal.candidates:
                    print(
                        f"  {candidate.provider}  "
                        f"{printable(candidate.session_id or 'unknown')}  "
                        f"{candidate.updated_at}  {candidate.confidence}",
                        file=sys.stderr,
                    )
                print(
                    f"Bind one explicitly: counterfoil worker register --session {session_id} "
                    f"--provider PROVIDER --provider-session-id ID --vehicle {args.vehicle}",
                    file=sys.stderr,
                )
                return 2
            if args.provider and args.provider != identity.provider:
                raise ValueError(
                    f"--provider {args.provider} contradicts the {identity.provider} "
                    "session --self found"
                )
        provider = identity.provider if identity else (args.provider or "claude")
        workspace = (
            {
                "fingerprint": identity.workspace.fingerprint,
                "relative_cwd": identity.workspace.relative_cwd,
            }
            if identity and identity.workspace
            else None
        )
        result = register_external_worker(
            store,
            session_id,
            provider,
            identity.session_id if identity else args.provider_session_id,
            vehicle=args.vehicle,
            work_ref=args.work,
            lane=args.lane,
            role=args.role,
            pane=args.pane,
            log=args.log
            or (str(identity.log_path) if identity and identity.log_path else None),
            identity_source=identity.identity_source if identity else "operator-declared",
            match_confidence=identity.match_confidence if identity else None,
            workspace=workspace,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    rows = worker_rows(store, session_id)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for row in rows:
        print(
            f"{row['id']}  {row['provider']}  {row['vehicle'] or 'counterfoil-launched'}  "
            f"{row['provider_session_id'] or 'unlinked'}  lane: {row['lane_ref']}  "
            f"worker: {row['worker_ref']}  {row['process_observation']['state']}"
        )
    return 0


def terminal_command(store: Store, session_id: str, terminal: str) -> list[str]:
    session = store.read(session_id)
    command = base_command(store) + ["resume", session_id]
    if terminal == "tmux":
        executable = shutil.which("tmux")
        if not executable:
            raise ValueError("tmux is not installed")
        return [
            executable,
            "new-session",
            "-A",
            "-s",
            f"counterfoil-{session_id}",
            "-c",
            session["project"],
            *command,
        ]
    if terminal == "cmux":
        executable = shutil.which("cmux")
        if not executable:
            raise ValueError("cmux is not installed")
        return [
            executable,
            "new-workspace",
            "--name",
            f"Counterfoil {session_id}",
            "--cwd",
            session["project"],
            "--command",
            shlex.join(command),
        ]
    return command


HELP = """Counterfoil owns this session. Choose a model only when you are ready.
  claude [native options]    Start interactive Claude with this method revision
  codex [native options]     Start interactive Codex with this method revision
  gemini [native options]    Start interactive Gemini with this project's method
  work list|select REF|clear Select work for subsequent launches (--lane/--worker)
  worker register|list      Bind or list workers, including ones started outside Counterfoil
  check [--work REF]         Assess evidence; --read-only or --input-template available
  review [--work REF]        Inspect; explicit verdict/reviewer/rationale/digest saves
  handoff preview|pack|verify Exact review-bound envelopes; pack requires --output
  method show|upgrade        Inspect or preview upgrade; --apply requires version pins
  inspect                   Open the live workstream/process inspector
  status | lanes | ws        Read current evidence coverage
  events                    Read recent observable process events
  sources                   Show explicitly connected provider logs
  source PROVIDER PATH      Connect a Claude/Codex log to this session
  discover                  List matching project logs; choose one with source
  sessions                  List durable Counterfoil sessions
  detach | exit             Leave the shell; keep observation/session state
  help                      Show commands
In tmux, Ctrl-B D detaches the terminal while a provider continues running.
"""


def shell(store: Store, session_id: str) -> int:
    session = store.for_launch(session_id)
    info = ensure_server(store, session_id)
    print(f"\nCOUNTERFOIL {__version__}  /  session {session_id}")
    print(
        f"Project: {session['project']}\nInspector: http://127.0.0.1:{info['port']} "
        "(use inspect to authorize a tab)"
    )
    print(HELP)
    try:
        import readline  # noqa: F401 -- enables native line editing, no disk history
    except ImportError:
        pass
    while True:
        try:
            try:
                current = store.for_launch(session_id)
            except ValueError as exc:
                # Keep a recovery prompt available after a failed policy upgrade.
                # Provider launch still independently requires fresh project context.
                print(f"Counterfoil policy unavailable: {exc}", file=sys.stderr)
                current = store.read(session_id)
            revision = current["method_revision"]
            parts = shlex.split(input(f"counterfoil:{session_id[-10:]} r{revision}> "))
            if not parts:
                continue
            command, *rest = parts
            if command in ("exit", "detach", "quit"):
                return 0
            selected_ref = store.project_ref_for_session(session_id)
            if command in provider_names(current):
                code = launch(store, session_id, command, rest)
                print(f"{command} exited with code {code}. Returned to Counterfoil.")
            elif command in {"work", "check", "review", "handoff", "method", "worker"}:
                try:
                    args = parser().parse_args(parts)
                except SystemExit:
                    continue  # argparse help/errors must not terminate a resumed shell.
                if command == "worker":
                    worker_dispatch(args, store, session_id)
                elif command == "method":
                    from .project_cli import dispatch

                    if selected_ref is not None:
                        raise ValueError(
                            "Internal method commands require a scoped project command"
                        )
                    dispatch(
                        args,
                        store,
                        project=Path(current["project"]),
                        environment=os.environ,
                    )
                else:
                    from .review_cli import dispatch

                    dispatch(
                        args,
                        store,
                        selected_ref or Path(current["project"]),
                        session_id,
                        environment=os.environ,
                    )
            elif command in ("help", "?"):
                print(HELP)
            elif command == "inspect":
                inspect_session(store, session_id)
            elif command in ("status", "lanes", "ws", "events"):
                print_status(store, session_id, command)
            elif command == "sessions":
                print_sessions(store)
            elif command == "sources":
                for source in store.read(session_id)["sources"]:
                    print(f"  {source['provider']}: {source['path']}")
            elif command == "source" and len(rest) == 2:
                store.add_source(session_id, rest[0], Path(rest[1]))
                print(
                    "Log connected. The next observation will inspect "
                    "available visible evidence."
                )
            elif command == "discover":
                from .observer import discover_sources

                for source in discover_sources(Path(session["project"])):
                    print(f"source {source['provider']} {shlex.quote(source['path'])}")
                print("Discovery is project matching; it does not prove worker identity.")
            else:
                print("Unknown command. Type help.")
        except EOFError:
            print("\nDetached. Resume with counterfoil resume " + session_id)
            return 0
        except KeyboardInterrupt:
            print("\nType detach to leave Counterfoil.")
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            print(f"Counterfoil: {exc}", file=sys.stderr)


def print_sessions(store: Store) -> None:
    for session in store.sessions():
        print(
            f"{session['id']}  r{session['method_revision']}  "
            f"{session['project']}  {session['purpose']}"
        )


def welcome(store: Store, *, environment: Mapping[str, str]) -> int:
    """Start safely even when the terminal opens in the user's home directory.

    A launch environment naming a session (``COUNTERFOIL_SESSION_ID``) skips the prompt and
    opens that session's shell, or refuses; the welcome has no Project, so this is the same
    session-addressed binding as ``counterfoil resume``. ``environment`` comes from the CLI
    edge.
    """
    if environment_session_id(environment) is not None:
        request = BindingRequest(store, Intent.EXISTING_ONLY, environment)
        return shell(store, require_bound(request).session_id)
    sessions = store.sessions()
    print(f"\nCOUNTERFOIL {__version__} — choose a session before opening a model")
    for index, session in enumerate(sessions, 1):
        print(f"  {index}. {session['id']}  {session['project']}")
    print("Enter a number, session ID, or project directory. Type exit to leave.")
    while True:
        try:
            choice = input("counterfoil> ").strip()
            if choice in ("exit", "quit"):
                return 0
            if choice.isdigit() and 1 <= int(choice) <= len(sessions):
                return shell(store, sessions[int(choice) - 1]["id"])
            if choice in {session["id"] for session in sessions}:
                return shell(store, choice)
            if choice:
                project = Path(choice).expanduser()
                if project.is_dir():
                    from .project_cli import enter

                    return enter(store, project.resolve(), environment=environment)
            print("Choose a listed session or enter an existing project directory.")
        except (EOFError, KeyboardInterrupt):
            print("\nCounterfoil closed. Saved sessions are preserved.")
            return 0
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f"Counterfoil: {exc}", file=sys.stderr)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="counterfoil",
        description=(
            "Durable projects, disposable model sessions, "
            "and a receipt for everything in between."
        ),
    )
    root.add_argument("--version", action="version", version=f"Counterfoil {__version__}")
    root.add_argument(
        "--state-dir",
        help="External private state directory (default ~/.local/state/counterfoil)",
    )
    root.add_argument(
        "--plain", action="store_true", help="Use the line-oriented shell instead of the TUI"
    )
    commands = root.add_subparsers(dest="command")
    tui = commands.add_parser("tui", help="Open the terminal Workspace or exact runtime view")
    tui.add_argument("--project", type=Path, help="Explicit project for terminal entry")
    tui.add_argument("--invocation", help="Exact saved runtime invocation; no implicit launch")
    create = commands.add_parser(
        "open", help="Create a Counterfoil session before opening any model"
    )
    create.add_argument("project", nargs="?", default=".")
    create.add_argument("--purpose", default="")
    create.add_argument("--terminal", choices=("current", "tmux", "cmux"), default="current")
    create.add_argument("--source", help="Explicit provider log to observe")
    create.add_argument("--provider", choices=("claude", "codex"))
    create.add_argument("--no-shell", action="store_true", help="Create only, print session ID")
    create.add_argument(
        "--web", action="store_true", help="Open the inspector as the shell starts"
    )
    resume = commands.add_parser("resume", help="Return to a Counterfoil session")
    resume.add_argument("session", nargs="?")
    resume.add_argument("--terminal", choices=("current", "tmux", "cmux"), default="current")
    commands.add_parser("sessions", help="List saved sessions")
    for name in ("status", "inspect", "serve", "stop-inspector"):
        cmd = commands.add_parser(name)
        cmd.add_argument("session", nargs="?")
        if name == "inspect":
            cmd.add_argument(
                "--url",
                action="store_true",
                help="Print authorized local URL instead of opening browser",
            )
        if name == "serve":
            cmd.add_argument("--port", type=int, default=0)
    attach = commands.add_parser(
        "attach", help="Start a native model in an existing Counterfoil session"
    )
    attach.add_argument("session")
    attach.add_argument("provider", help="claude, codex, gemini or a project adapter name")
    attach.add_argument("provider_args", nargs=argparse.REMAINDER)
    observe = commands.add_parser("observe", help="Connect an explicit provider log")
    observe.add_argument("session")
    observe.add_argument("provider", choices=("claude", "codex"))
    observe.add_argument("path")
    observe.add_argument(
        "--launch",
        help="Bind the log to this saved launch receipt ID instead of leaving it unassigned",
    )
    worker = commands.add_parser(
        "worker", help="Bind and list workers, including ones started outside Counterfoil"
    )
    worker_actions = worker.add_subparsers(dest="worker_action", required=True)
    register = worker_actions.add_parser(
        "register",
        help="Bind a worker started outside Counterfoil by its own provider session ID",
    )
    register.add_argument("--session")
    register.add_argument(
        "--provider",
        choices=("claude", "codex"),
        help="Default: claude, or the one --self finds",
    )
    identity = register.add_mutually_exclusive_group(required=True)
    identity.add_argument("--provider-session-id")
    identity.add_argument(
        "--self",
        dest="self_identity",
        action="store_true",
        help="Bind the calling worker: CLAUDE_CODE_SESSION_ID, else the one recent exact match",
    )
    register.add_argument("--vehicle", choices=EXTERNAL_VEHICLES, required=True)
    register.add_argument("--work", help="Work reference (default: the session's selection)")
    register.add_argument("--lane")
    register.add_argument("--role")
    register.add_argument("--pane", help="Launcher pane identity, for a multiplexer worker")
    register.add_argument("--log", help="Native log path; required for codex")
    worker_list = worker_actions.add_parser("list", help="List this session's launch receipts")
    worker_list.add_argument("--session")
    worker_list.add_argument("--json", action="store_true")
    discover = commands.add_parser(
        "discover", help="List matching logs, without silently associating them"
    )
    discover.add_argument("project", nargs="?", default=".")
    discover.add_argument("--json", action="store_true")
    discover.add_argument(
        "--all", action="store_true", help="Also list sessions with unresolved confidence"
    )
    discover.add_argument("--provider", choices=("claude", "codex"))
    discover.add_argument("--since", help="Only sessions updated within 30m, 12h, 7d …")
    doctor_parser = commands.add_parser(
        "doctor",
        help="Check what Counterfoil owns; repair it only with the reviewed plan digest",
    )
    doctor_parser.add_argument("--json", action="store_true")
    doctor_parser.add_argument(
        "--probe", action="store_true", help="Also run each found provider's --version (5 s)"
    )
    doctor_parser.add_argument(
        "--repair", action="store_true", help="Apply the repair plan whose digest you reviewed"
    )
    doctor_parser.add_argument(
        "--expected-digest", help="The plan_digest counterfoil doctor printed"
    )
    from .project_cli import configure

    configure(commands)
    from .workspace_cli import configure as configure_workspace
    from .workspace_cli import configure_learn

    configure_workspace(commands)
    configure_learn(commands)
    from .review_cli import configure as configure_review

    configure_review(commands)
    return root


def _print_text(text: str) -> None:
    """Print doctor text without ever failing on a path the terminal cannot encode."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        safe = text.encode(encoding, "backslashreplace").decode(encoding)
    except LookupError:
        safe = text.encode("ascii", "backslashreplace").decode("ascii")
    print(safe)


def doctor_command(args: argparse.Namespace) -> int:
    """counterfoil doctor: read-only checks; --repair only with the reviewed plan digest."""
    from . import doctor

    if args.expected_digest is not None and not args.repair:
        print("Counterfoil: --expected-digest is only valid with --repair", file=sys.stderr)
        return 2
    report = doctor.run_checks(
        cwd=Path.cwd(),
        probe=args.probe,
        project_state=Path(args.state_dir) if args.state_dir else None,
    )
    if not args.repair:
        if args.json:
            print(json.dumps(doctor.to_json(report), ensure_ascii=True, indent=2))
        else:
            _print_text(doctor.render_text(report))
        return doctor.report_exit_code(report)
    if args.expected_digest:
        result = doctor.apply_repairs(report, args.expected_digest)
    else:
        result = doctor.RepairResult(
            report=report, refused="--repair needs --expected-digest from the plan below"
        )
    if args.json:
        print(json.dumps(doctor.repair_to_json(result), ensure_ascii=True, indent=2))
    else:
        _print_text(doctor.render_repair_text(result))
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    requested = list(sys.argv[1:] if argv is None else argv)
    from .workspace_cli import error_object, requested_json

    if requested_json(requested):
        with contextlib.redirect_stderr(io.StringIO()):
            try:
                args = parser().parse_args(requested)
            except SystemExit as exc:
                if exc.code == 0:
                    raise
                print(error_object("invalid-arguments"))
                return 2
    else:
        args = parser().parse_args(requested)
    store = Store(state_root(args.state_dir))
    try:
        if args.command is None:
            from .project import discover_project
            from .project_cli import enter

            project = discover_project(Path.cwd())
            if not args.plain and sys.stdin.isatty() and sys.stdout.isatty():
                try:
                    from .tui import run_tui
                except ImportError:
                    print(
                        "Counterfoil TUI requires Textual; "
                        "install the optional tui dependency. "
                        "Using the plain shell.",
                        file=sys.stderr,
                    )
                else:
                    return run_tui(store, project, environment=os.environ)
            if project:
                return enter(store, project, environment=os.environ)
            return welcome(store, environment=os.environ)
        if args.command == "tui":
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                raise ValueError("Counterfoil TUI needs an interactive terminal")
            try:
                from .tui import run_tui
            except ImportError as exc:
                raise ValueError(
                    "Counterfoil TUI requires the optional Textual dependency"
                ) from exc
            from .project import discover_project

            return run_tui(
                store,
                args.project or discover_project(Path.cwd()),
                invocation_id=args.invocation,
                environment=os.environ,
            )
        from .workspace_cli import dispatch as dispatch_workspace
        from .workspace_cli import handles as handles_workspace

        if handles_workspace(args):
            return dispatch_workspace(args, store)
        from .review_cli import COMMANDS as REVIEW_COMMANDS
        from .review_cli import dispatch as dispatch_review

        if args.command in REVIEW_COMMANDS:
            from .project_cli import current_project

            return dispatch_review(args, store, current_project(), environment=os.environ)
        from .project_cli import COMMANDS, dispatch

        if args.command in COMMANDS:
            return dispatch(args, store, environment=os.environ)
        if args.command == "doctor":
            return doctor_command(args)
        if args.command == "sessions":
            print_sessions(store)
            return 0
        if args.command == "discover":
            from .native_sessions import find_sessions, parse_since, printable
            from .repo_fingerprint import user_state_dir

            result = find_sessions(
                Path(args.project).expanduser().resolve(),
                providers=(args.provider,) if args.provider else None,
                since=parse_since(args.since) if args.since else None,
                include_unresolved=args.all,
                state_dir=user_state_dir(),
            )
            if args.json:
                print(json.dumps(result.to_json(), ensure_ascii=False, indent=2))
                return 0
            for session in result.sessions:
                print(
                    f"{session.provider:<6}  "
                    f"{printable(session.session_id or '?')[:8]:<8}  "
                    f"{session.updated_at}  {session.confidence:<13}  "
                    f"{printable(session.title or '-')}"
                )
            omitted = result.omissions
            print(
                f"omitted: {omitted.capped} capped, {omitted.unsafe} unsafe, "
                f"{omitted.unreadable} unreadable, {omitted.unresolved} unresolved"
                + ("" if args.all else " (--all lists unresolved)")
            )
            for warning in result.warnings:
                print(f"warning: {printable(warning)}")
            print("Discovery is project matching; it does not prove worker identity.")
            return 0
        if args.command == "open":
            if bool(args.source) != bool(args.provider):
                raise ValueError("Use --source and --provider together")
            sources = []
            if args.source:
                path = Path(args.source).expanduser().resolve()
                if path.suffix not in (".jsonl", ".output"):
                    raise ValueError("Source must be .jsonl or .output")
                sources = [{"provider": args.provider, "path": str(path)}]
            if args.source:
                # Observing a provider log is not a binding decision: always a fresh,
                # unbound session, whatever the launch environment names.
                session_id = store.create(Path(args.project), args.purpose, sources)["id"]
            else:
                from .project import discover_project, initialize

                project = discover_project(Path(args.project))
                if project is None:
                    raise ValueError("Select a project directory")
                initialize(project)
                request = BindingRequest(
                    store,
                    Intent.REUSE_STANDING,
                    os.environ,
                    project=project,
                    purpose=args.purpose,
                )
                session_id = require_bound(request).session_id
            if args.no_shell:
                print(session_id)
                return 0
            if args.web:
                inspect_session(store, session_id)
            if args.terminal != "current":
                return subprocess.call(terminal_command(store, session_id, args.terminal))
            return shell(store, session_id)
        session_id = addressed_session(store, getattr(args, "session", None))
        if args.command == "resume":
            if args.terminal != "current":
                return subprocess.call(terminal_command(store, session_id, args.terminal))
            return shell(store, session_id)
        if args.command == "inspect":
            url = inspect_session(store, session_id, not args.url)
            if args.url:
                print(url)
        elif args.command == "serve":
            from .app import serve

            serve(store, session_id, args.port)
        elif args.command == "status":
            print_status(store, session_id)
        elif args.command == "stop-inspector":
            stop_inspector(store, session_id)
        elif args.command == "observe":
            store.add_source(session_id, args.provider, Path(args.path), launch_id=args.launch)
            print(
                "Source connected and bound to its launch receipt"
                if args.launch
                else "Source connected; it carries no work or worker identity"
            )
        elif args.command == "worker":
            return worker_dispatch(args, store, session_id)
        elif args.command == "attach":
            extra = args.provider_args
            if extra[:1] == ["--"]:
                extra = extra[1:]
            ensure_server(store, session_id)
            return launch(store, session_id, args.provider, extra)
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        if isinstance(exc, SessionBindingRefusal) and getattr(args, "json", False):
            # A JSON entry names the refusal for scripts; the operator message stays on stderr.
            print(error_object(exc.kind.value))
        print(f"Counterfoil: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
