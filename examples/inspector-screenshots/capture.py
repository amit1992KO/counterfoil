"""Capture a Git-backed, synthetic work-scoped inspector without a provider."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import signal
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = ROOT / "docs/images/inspector/01-work-scoped-inspector.png"
WORK_REF = "record:bounded-handoff"

sys.path.insert(0, str(ROOT))

from counterfoil_session.app import make_server  # noqa: E402
from counterfoil_session.project import initialize, primitive_store  # noqa: E402
from counterfoil_session.project_scope import resolve_project  # noqa: E402
from counterfoil_session.replica import initialize_project_replica  # noqa: E402
from counterfoil_session.store import Store  # noqa: E402


def _git(project: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=project,
        check=True,
        capture_output=True,
        timeout=20,
    )


def _fixture(root: Path) -> tuple[Store, str]:
    project = root / "synthetic-project"
    project.mkdir()
    _git(project, "init", "-b", "main")
    _git(project, "config", "user.name", "Synthetic Capture")
    _git(project, "config", "user.email", "capture@example.invalid")
    (project / "docs").mkdir()
    source = project / "docs/source.md"
    source.write_text("# Synthetic source\n\nA bounded observation for a fictional handoff.\n")
    initialize(project)
    _git(project, "add", ".")
    _git(project, "commit", "-m", "Synthetic inspector fixture")
    initialize_project_replica(resolve_project(project), "00000000-0000-4000-8000-000000000001")

    records = primitive_store(project)
    records.put(
        {
            "id": "bounded-handoff",
            "kind": "work",
            "expected_revision": 0,
            "write_key": "capture-work",
            "body": {
                "title": "Carry a bounded handoff",
                "outcome": "Keep the source and limits attached to the next action",
                "acceptance": ["Name the source version and the next owner"],
                "lane": "program",
                "owner": "Synthetic reviewer",
                "evidence": [{"path": "docs/source.md", "mandatory": True}],
                "checks": {
                    name: {
                        "not_applicable": True,
                        "reason": "The synthetic capture makes no " + name + " claim",
                    }
                    for name in ("capabilities", "comparisons", "accounting", "learning")
                },
            },
            "links": [],
        }
    )
    records.put(
        {
            "id": "source-observation",
            "kind": "evidence",
            "expected_revision": 0,
            "write_key": "capture-evidence",
            "body": {
                "work_id": "bounded-handoff",
                "source": "docs/source.md",
                "observed_at": "2026-09-24T09:00:00Z",
                "version": hashlib.sha256(source.read_bytes()).hexdigest(),
            },
            "links": [{"relation": "supports", "target": "bounded-handoff"}],
        }
    )
    store = Store(root / "private-state")
    session = store.project_session(project)
    store.select_work(session["id"], WORK_REF, lane="program", worker="capture")
    return store, session["id"]


def _stop_chrome(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


def capture(chrome: Path, output: Path) -> None:
    if not chrome.is_file() or not os.access(chrome, os.X_OK):
        raise ValueError("--chrome must name an executable Chrome binary")
    output = output.expanduser().absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="counterfoil-inspector-capture-") as directory:
        root = Path(directory).resolve()
        staged = root / "inspector.png"
        store, session_id = _fixture(root)
        server = make_server(store, session_id)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                conn.request("GET", "/")
                response = conn.getresponse()
                response.read()
                if response.status != 200:
                    raise RuntimeError("Synthetic inspector did not become ready")
            selected = store.read(session_id)
            replica_id = selected.get("replica_id")
            if replica_id is None:
                replica_id = resolve_project(
                    Path(selected["project"]), selected["project_id"]
                ).replica_id
            query = urlencode(
                {
                    "project_id": selected["project_id"],
                    "replica_id": replica_id,
                    "scope": "work",
                    "work_ref": WORK_REF,
                }
            )
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
                conn.request(
                    "GET",
                    f"/api/workstreams?{query}",
                    headers={"X-Counterfoil-Token": server.counterfoil_token},
                )
                response = conn.getresponse()
                response.read()
                if response.status != 200:
                    raise RuntimeError("Synthetic scoped inspector read is unavailable")
            url = f"http://127.0.0.1:{port}/#token={server.counterfoil_token}"
            process = subprocess.Popen(
                [
                    str(chrome),
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    f"--user-data-dir={root / 'chrome-profile'}",
                    "--window-size=1440,1000",
                    "--virtual-time-budget=6000",
                    f"--screenshot={staged}",
                    url,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                # Some Chrome builds keep a background process alive after writing the PNG.
                pass
            finally:
                _stop_chrome(process)
            if not staged.is_file():
                raise RuntimeError("Chrome could not capture the synthetic inspector")
            if not staged.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Inspector capture is not a PNG")
            os.replace(staged, output)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    capture(args.chrome, args.output)
    print(f"Synthetic inspector rendering captured: {args.output.expanduser().absolute()}")
    print("No provider, remote publication, or model compliance was exercised.")


if __name__ == "__main__":
    main()
