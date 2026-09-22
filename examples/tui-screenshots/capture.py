"""Capture Astra 0.7.0 Textual flows using only temporary synthetic projects."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from astra_session.project import initialize
from astra_session.store import Store
from astra_session.tui import AstraTui
from astra_session.tui_runtime import build_capture_state
from astra_session.tui_state import new_single_session

CURRENT_CAPTURES = (
    "08-bonded-launcher.svg",
    "09-fresh-session-home.svg",
    "10-project-context.svg",
    "11-bootstrap-project.svg",
    "12-context-budget.svg",
    "13-headless-setup.svg",
    "14-entity-runtime.svg",
    "15-runtime-messages.svg",
    "16-staged-context.svg",
)


async def capture(output: Path, size: tuple[int, int] = (112, 28)) -> None:
    output.mkdir(parents=True, exist_ok=True)
    short_temp = Path("/private/tmp")
    with tempfile.TemporaryDirectory(
        prefix="as-", dir=short_temp if short_temp.is_dir() else None
    ) as temporary:
        root = Path(temporary).resolve()
        atlas = root / "atlas"
        atlas.mkdir()
        with (
            patch(
                "astra_session.project.now",
                return_value="2026-09-21T12:00:00+00:00",
            ),
            patch(
                "astra_session.project.uuid.uuid4",
                return_value=UUID("00000000-0000-4000-8000-000000000001"),
            ),
        ):
            initialize(atlas)
        fixed_mtime = 1_789_992_000_000_000_000
        for source in (
            atlas / "AGENTS.md",
            atlas / "CLAUDE.md",
            atlas / "GEMINI.md",
            atlas / ".astra/project.json",
            atlas / ".astra/method.json",
            atlas / ".astra/METHOD.md",
        ):
            os.utime(source, ns=(fixed_mtime, fixed_mtime))
        store = Store(root / "private-state")
        new_single_session(store, atlas, "Existing synthetic session")

        app = AstraTui(store, atlas)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            app.save_screenshot("08-bonded-launcher.svg", str(output))

            app.action_new_session()
            await pilot.pause()
            app.save_screenshot("09-fresh-session-home.svg", str(output))

            app.action_context()
            await pilot.pause()
            app.save_screenshot("10-project-context.svg", str(output))

            app.query_one("#context-filter").value = "budget"
            await pilot.pause()
            await pilot.press("enter")
            app.save_screenshot("12-context-budget.svg", str(output))

            await pilot.press("escape", "escape", "ctrl+s", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            app.save_screenshot("13-headless-setup.svg", str(output))

            app.action_launcher()
            app._show_bootstrap()
            app.query_one("#bootstrap-parent").value = "/tmp/astra-demo-projects"
            app.query_one("#bootstrap-name").value = "new-project"
            await pilot.pause()
            app.save_screenshot("11-bootstrap-project.svg", str(output))

        for name, scene, runtime_size in (
            ("14-entity-runtime.svg", "entity-runtime", (120, 32)),
            ("15-runtime-messages.svg", "runtime-messages", (80, 24)),
            ("16-staged-context.svg", "staged-context", (60, 20)),
        ):
            runtime_app = AstraTui(
                store,
                atlas,
                runtime_state=build_capture_state(scene),
            )
            async with runtime_app.run_test(size=runtime_size) as pilot:
                await pilot.pause()
                runtime_app.save_screenshot(name, str(output))

    # Textual leaves whitespace on blank SVG lines; keep generated assets Git-clean.
    for name in CURRENT_CAPTURES:
        screenshot = output / name
        clean = "\n".join(line.rstrip() for line in screenshot.read_text().splitlines())
        stable_prefix = f"terminal-astra-{screenshot.stem}"
        clean = re.sub(r"terminal-\d+", stable_prefix, clean)
        clean = re.sub(r"\d{8}-[0-9a-f]{10}", "20260921-0123456789", clean)
        clean = re.sub(
            r">[0-9a-f]{6}&#160;·&#160;method",
            ">456789&#160;·&#160;method",
            clean,
        )
        clean = re.sub(r"(&#160;·&#160;)[0-9a-f]{6}(</text>)", r"\g<1>456789\g<2>", clean)
        clean = re.sub(r"/private/tmp/as-[^/]+", "/private/tmp/as-demo", clean)
        clean = re.sub(
            r"created&#160;\d{4}-\d{2}-\d{2}T[0-9:.]+\+00:00",
            "created&#160;2026-09-21T12:00:00+00:00",
            clean,
        )
        clean = re.sub(
            r"mtime&#160;\(Unix&#160;ns\):&#160;\d+",
            "mtime&#160;(Unix&#160;ns):&#160;1789992000000000000",
            clean,
        )
        screenshot.write_text(clean + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "docs/images/tui",
    )
    parser.add_argument("--width", type=int, default=112)
    parser.add_argument("--height", type=int, default=28)
    args = parser.parse_args()
    if args.width < 60 or args.height < 20:
        parser.error("Capture needs at least 60 columns and 20 rows")
    asyncio.run(capture(args.output, (args.width, args.height)))
    for name in CURRENT_CAPTURES:
        print(args.output / name)


if __name__ == "__main__":
    main()
