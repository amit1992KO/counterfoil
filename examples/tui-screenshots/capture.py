"""Capture Astra 0.6.0 Textual flows using only temporary synthetic projects."""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path

from astra_session.project import initialize
from astra_session.store import Store
from astra_session.tui import AstraTui
from astra_session.tui_state import new_single_session

CURRENT_CAPTURES = (
    "08-bonded-launcher.svg",
    "09-fresh-session-home.svg",
    "10-project-context.svg",
    "11-bootstrap-project.svg",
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
        initialize(atlas)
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

            app.action_launcher()
            app._show_bootstrap()
            app.query_one("#bootstrap-parent").value = "/tmp/astra-demo-projects"
            app.query_one("#bootstrap-name").value = "new-project"
            await pilot.pause()
            app.save_screenshot("11-bootstrap-project.svg", str(output))

    # Textual leaves whitespace on blank SVG lines; keep generated assets Git-clean.
    for name in CURRENT_CAPTURES:
        screenshot = output / name
        clean = "\n".join(line.rstrip() for line in screenshot.read_text().splitlines())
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
    if args.width < 60 or args.height < 24:
        parser.error("Capture needs at least 60 columns and 24 rows")
    asyncio.run(capture(args.output, (args.width, args.height)))
    for name in CURRENT_CAPTURES:
        print(args.output / name)


if __name__ == "__main__":
    main()
