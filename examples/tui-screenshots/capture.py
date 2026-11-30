"""Capture current Workspace TUI states using temporary synthetic Git projects."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from counterfoil_session.lifecycle import apply_work_session_start, preview_work_session_start
from counterfoil_session.project import initialize
from counterfoil_session.project_scope import resolve_project
from counterfoil_session.store import Store
from counterfoil_session.tui import CounterfoilTui
from counterfoil_session.work_session_finish import preview_work_session_finish
from counterfoil_session.work_session_store import WorkSessionStore

CAPTURES = (
    "17-work-session-start.svg",
    "18-work-session-finish-blocked.svg",
)


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        timeout=10,
    )


def _normalize(screenshot: Path) -> None:
    """Replace only variable IDs, times, paths, and hashes in a synthetic SVG."""
    clean = "\n".join(line.rstrip() for line in screenshot.read_text().splitlines())
    clean = re.sub(r"terminal-\d+", f"terminal-counterfoil-{screenshot.stem}", clean)
    clean = re.sub(r"\d{8}-[0-9a-f]{10}", "20260923-0123456789", clean)
    clean = re.sub(r"/private/tmp/as-[^/]+", "/private/tmp/as-demo", clean)
    clean = re.sub(
        r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?\+00:00",
        "2026-09-23T12:00:00+00:00",
        clean,
    )
    clean = re.sub(r"[0-9a-f]{64}", "a" * 64, clean)
    screenshot.write_text(clean + "\n")


async def capture(output: Path) -> None:
    """Render a real start preview and an explicitly staged failed-check blocker."""
    output.mkdir(parents=True, exist_ok=True)
    short_temp = Path("/private/tmp")
    with tempfile.TemporaryDirectory(
        prefix="as-", dir=short_temp if short_temp.is_dir() else None
    ) as temporary:
        root = Path(temporary).resolve()
        atlas = root / "atlas"
        atlas.mkdir()
        _git(atlas, "init", "-b", "main")
        _git(atlas, "config", "user.name", "Synthetic Operator")
        _git(atlas, "config", "user.email", "synthetic@example.invalid")
        with (
            patch("counterfoil_session.project.now", return_value="2026-09-23T12:00:00+00:00"),
            patch(
                "counterfoil_session.project.uuid.uuid4",
                return_value=UUID("00000000-0000-4000-8000-000000000001"),
            ),
        ):
            initialize(atlas)
        (atlas / "work").mkdir()
        (atlas / "work/item.json").write_text(
            '{"title":"Exact Work","outcome":"A reviewed result","acceptance":["done"]}\n'
        )
        (atlas / "context").mkdir()
        (atlas / "context/guide.md").write_text("Synthetic, non-secret context.\n")
        declaration = atlas / ".counterfoil/project.json"
        manifest = json.loads(declaration.read_text())
        manifest["bindings"]["work"] = {"kind": "files", "path": "work"}
        manifest["work_session"] = {
            "integration_ref": "refs/heads/main",
            "publication": "local-only",
            "remote": None,
            "required_checks": [
                {
                    "id": "synthetic-failing-check",
                    "argv": ["git", "rev-parse", "refs/heads/absent-check"],
                    "timeout_seconds": 10,
                }
            ],
        }
        manifest["context_packages"] = {
            "core": {
                "display_name": "Core context",
                "purpose": "Synthetic launch",
                "revision": 1,
                "sources": [
                    {
                        "source_id": "guide",
                        "path": "context/guide.md",
                        "required": True,
                        "transport": "supplied",
                    }
                ],
            }
        }
        manifest["loadouts"] = {
            "default": {
                "display_name": "Default",
                "purpose": "Synthetic launch",
                "revision": 1,
                "package_ids": ["core"],
                "requested_skill_ids": [],
            }
        }
        manifest["default_loadout_id"] = "default"
        declaration.write_text(json.dumps(manifest, sort_keys=True) + "\n")
        _git(atlas, "add", ".")
        _git(atlas, "commit", "-m", "synthetic managed project")

        store = Store(root / "private-state")
        app = CounterfoilTui(store, atlas)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("n", "enter")
            picker = app.query_one("#workspace-picker-list")
            picker.highlighted = 1  # Codex is selected for preview, never spawned.
            await pilot.press("enter")
            if app.workspace_plan is None or not app.workspace_plan.ready:
                raise AssertionError("Synthetic managed start preview is not ready")
            app.save_screenshot(CAPTURES[0], str(output))

        start = preview_work_session_start(
            atlas,
            "file:work/item.json",
            state_root=store.root,
            retry_key="capture-start",
        )
        if not start.ready:
            raise AssertionError(f"Synthetic provider-free start blocked: {start.findings}")
        receipt = apply_work_session_start(
            atlas,
            "file:work/item.json",
            state_root=store.root,
            expected_digest=start.digest,
            retry_key="capture-start",
        )
        checkout = Path(receipt.worktree_path)
        (checkout / "work/item.json").write_text(
            '{"title":"Exact Work","outcome":"Completed synthetic result",'
            '"acceptance":["done"]}\n'
        )
        _git(checkout, "add", "work/item.json")
        _git(checkout, "commit", "-m", "synthetic work")
        finish = preview_work_session_finish(
            resolve_project(atlas, receipt.project_id),
            receipt.work_session_id,
            state_root=store.root,
        )
        if (
            finish.ready
            or "required-check-failed:synthetic-failing-check" not in finish.findings
        ):
            raise AssertionError(f"Synthetic finish check did not block: {finish.findings}")
        journal = WorkSessionStore(store.root)
        current = journal.read(receipt.work_session_id)
        # Stage a valid blocked-checks lifecycle event to exercise Workspace's status
        # rendering. A failed finish preview alone does not persist this blocker.
        journal.append(
            receipt.work_session_id,
            expected_revision=current.revision,
            kind="blocked-checks",
            request_digest=finish.digest,
            retry_key="capture-blocked-finish-check",
            payload={"check_id": "synthetic-failing-check"},
        )
        blocked_app = CounterfoilTui(store, atlas)
        async with blocked_app.run_test(size=(60, 20)) as pilot:
            await blocked_app.workers.wait_for_complete()
            await pilot.pause()
            if "blocked 1" not in str(blocked_app.query_one("#workspace-detail").render()):
                raise AssertionError("Synthetic blocked lifecycle is not visible")
            blocked_app.save_screenshot(CAPTURES[1], str(output))
    for name in CAPTURES:
        _normalize(output / name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "docs/images/tui",
    )
    args = parser.parse_args()
    asyncio.run(capture(args.output))
    for name in CAPTURES:
        print(args.output / name)


if __name__ == "__main__":
    main()
