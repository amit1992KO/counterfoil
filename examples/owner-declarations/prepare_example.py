"""Executable neutral owner-configuration example; only a new temporary project."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from counterfoil_session.observer import snapshot  # noqa: E402
from counterfoil_session.project import project_context  # noqa: E402


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="counterfoil-owners-example-")).resolve()
    project = root / "project"
    (project / "documents/nested").mkdir(parents=True)
    (project / "documents/nested/work.json").write_text(
        json.dumps(
            {
                "title": "Review a supplied object",
                "lane": "alpha",
                "evidence": [{"path": "proof.txt"}],
                "checks": {"applicable": ["comparisons"]},
            }
        )
    )
    (project / "proof.txt").write_text("Synthetic object observation\n")
    (project / "context.txt").write_text("This example uses only supplied objects.\n")
    (project / "relationships.txt").write_text("Graph remains with this file owner.\n")
    config = root / "owners.json"
    config.write_text(
        json.dumps(
            {
                "schema": "counterfoil-owners-v1",
                "bindings": {
                    "work": {"kind": "files", "path": "documents/nested"},
                    "graph": {"kind": "files", "path": "relationships.txt"},
                },
                "context": ["context.txt"],
            }
        )
    )
    command = [
        sys.executable,
        str(ROOT / "counterfoil_session/run.py"),
        "--state-dir",
        str(root / "state"),
    ]
    subprocess.run(
        command + ["init", str(project), "--owners", str(config)],
        check=True,
        capture_output=True,
    )
    listing = subprocess.run(
        command + ["work", "list"], cwd=project, check=True, capture_output=True, text=True
    )
    assert "file:documents/nested/work.json" in listing.stdout
    assert "alpha" in [lane["id"] for lane in snapshot(project, [])["lanes"]]
    assert "only supplied objects" in project_context(project)["context"]
    print(
        json.dumps(
            {
                "project": str(project),
                "configuration": str(config),
                "verified": ["CLI listing", "observer", "context"],
            },
            indent=2,
        )
    )
    print("cd " + shlex.quote(str(project)))
    print(shlex.join(command + ["work", "list"]))


if __name__ == "__main__":
    main()
