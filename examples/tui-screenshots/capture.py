"""Capture Astra's actual Textual screens using only temporary demo projects."""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from astra_session import assessment
from astra_session.guide import GuideAnswer, guide_context
from astra_session.project import initialize, primitive_store
from astra_session.store import Store
from astra_session.tui import AstraTui
from astra_session.tui_state import create_multi_session, new_single_session

CHECKS = ("capabilities", "comparisons", "accounting", "learning")


def add_work(project: Path, work_id: str, title: str, lane: str) -> str:
    """Write a small synthetic work item through the public fallback record API."""
    primitive_store(project).put(
        {
            "id": work_id,
            "kind": "work",
            "expected_revision": 0,
            "write_key": f"screenshot-{work_id}",
            "body": {
                "title": title,
                "lane": lane,
                "owner": "Demo operator",
                "outcome": f"Decide whether {title.lower()} is ready",
                "acceptance": ["Name the evidence and the remaining limits"],
                "evidence": [],
                "checks": {
                    name: {
                        "not_applicable": True,
                        "reason": f"The screenshot fixture makes no {name} claim",
                    }
                    for name in CHECKS
                    if name != "comparisons" or work_id != "release-readiness"
                }
                | ({"applicable": ["comparisons"]} if work_id == "release-readiness" else {}),
            },
            "links": [],
        }
    )
    return f"record:{work_id}"


def demo_answer(store: Store, session_id: str, _: str) -> GuideAnswer:
    """A clearly labelled sample answer; screenshot creation needs no model account."""
    sources = guide_context(store, session_id)["sources"]
    has_assessment = "assessment" in sources
    return GuideAnswer(
        summary=(
            "A local assessment exists for the selected release work. Review its findings "
            "and freshness before handoff."
            if has_assessment
            else "Only the active project's work is shown. Switch projects explicitly "
            "to inspect another child."
        ),
        citations=tuple(
            source_id
            for source_id in ("session", "work_list", "work", "assessment")
            if source_id in sources
        ),
        unknowns=("External delivery and model compliance are not established here.",),
        next_action="review" if has_assessment else "none",
        reason=(
            "The latest assessment needs an explicit human decision."
            if has_assessment
            else "Choose exact work before taking an action."
        ),
        provider="demo",
        source_ids=tuple(sorted(sources)),
    )


async def capture(output: Path, size: tuple[int, int] = (96, 24)) -> None:
    output.mkdir(parents=True, exist_ok=True)
    short_temp = Path("/private/tmp")
    with tempfile.TemporaryDirectory(
        prefix="as-", dir=short_temp if short_temp.is_dir() else None
    ) as temporary:
        root = Path(temporary).resolve()
        atlas, northstar = root / "atlas", root / "northstar"
        for project in (atlas, northstar):
            project.mkdir()
            initialize(project)
        store = Store(root / "private-state")
        work_ref = add_work(atlas, "release-readiness", "Release readiness", "release")
        add_work(atlas, "source-review", "Source review", "inquiry")
        add_work(northstar, "launch-notes", "Launch notes", "planning")
        single = new_single_session(store, atlas, "Release readiness")
        store.select_work(single["id"], work_ref)
        assessment.assess(atlas, work_ref, sources=[], persist=True)
        coordination = create_multi_session(store, [atlas, northstar], "Two-project launch")

        # Fill the captured view explicitly so teardown never races a background guide task.
        with (
            patch("astra_session.tui.ask_guide", side_effect=demo_answer),
            patch.object(AstraTui, "_answer", return_value=None),
        ):
            app = AstraTui(store, atlas)
            async with app.run_test(size=size) as pilot:
                await pilot.pause()
                app.save_screenshot("01-session-picker.svg", str(output))

                app._show_create("multi")
                await pilot.pause()
                app.save_screenshot("02-new-multi.svg", str(output))

                app.action_launcher()
                app._open_choice(single["id"])
                await app._ask_async(app.session_id, "Demo orientation")
                await pilot.pause(0.5)
                app.save_screenshot("03-ai-workbench.svg", str(output))

                app._open_focus("evidence")
                await pilot.pause()
                app.save_screenshot("05-assessment.svg", str(output))

                app.action_launcher()
                app._open_choice(coordination["id"])
                app._open_focus("project")
                app._choose_focus(coordination["members"][1]["session_id"])
                await app._ask_async(app.session_id, "Demo orientation")
                await pilot.pause(0.5)
                app.save_screenshot("04-multi-project.svg", str(output))

                # Captures are views only; the selected launch assignment stays exact.
                assert store.read(single["id"])["work_ref"] == work_ref

            compact = AstraTui(store, atlas)
            async with compact.run_test(size=(80, 24)) as pilot:
                compact._open_choice(single["id"])
                await compact._ask_async(compact.session_id, "Demo orientation")
                await pilot.pause(0.5)
                compact.save_screenshot("06-compact-workbench.svg", str(output))

            narrow = AstraTui(store, atlas)
            async with narrow.run_test(size=(60, 20)) as pilot:
                narrow._open_choice(single["id"])
                await narrow._ask_async(narrow.session_id, "Demo orientation")
                await pilot.pause(0.5)
                narrow.save_screenshot("07-narrow-workbench.svg", str(output))

    # Textual leaves whitespace on blank SVG lines; keep generated assets Git-clean.
    for screenshot in output.glob("*.svg"):
        clean = "\n".join(line.rstrip() for line in screenshot.read_text().splitlines())
        screenshot.write_text(clean + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "docs/images/tui",
    )
    parser.add_argument("--width", type=int, default=96)
    parser.add_argument("--height", type=int, default=24)
    args = parser.parse_args()
    if args.width < 60 or args.height < 24:
        parser.error("Capture needs at least 60 columns and 24 rows")
    asyncio.run(capture(args.output, (args.width, args.height)))
    for screenshot in sorted(args.output.glob("*.svg")):
        print(screenshot)


if __name__ == "__main__":
    main()
