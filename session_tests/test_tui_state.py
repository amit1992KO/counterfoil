"""Session launcher scope and isolation checks, without touching live state."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from counterfoil_session.project import initialize
from counterfoil_session.store import Store
from counterfoil_session.tui_state import (
    create_multi_session,
    new_single_session,
    read_multi_session,
    session_choices,
    switch_multi_project,
)


class TuiStateTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = Store(self.root / "private-state")
        self.alpha = self.root / "alpha"
        self.beta = self.root / "beta"
        for project in (self.alpha, self.beta):
            project.mkdir()
            initialize(project)

    def test_new_always_creates_a_fresh_session(self) -> None:
        first = new_single_session(self.store, self.alpha, "Release work")
        second = new_single_session(self.store, self.alpha, "Release work")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(
            self.store.project_session(self.alpha, "Release work")["id"], second["id"]
        )
        listed = session_choices(self.store, self.alpha)
        self.assertEqual({item.id for item in listed}, {first["id"], second["id"]})
        self.assertTrue(all(item.project == str(self.alpha) for item in listed))

    def test_multi_session_keeps_child_project_contexts_separate(self) -> None:
        value = create_multi_session(self.store, [self.alpha, self.beta], "Joint release")
        self.assertEqual(len(value["members"]), 2)
        self.assertEqual(value["active_session_id"], value["members"][0]["session_id"])
        first, second = [
            self.store.for_launch(member["session_id"]) for member in value["members"]
        ]
        self.assertEqual(first["project"], str(self.alpha))
        self.assertEqual(second["project"], str(self.beta))
        self.assertNotEqual(first["project_id"], second["project_id"])
        self.assertEqual(len(session_choices(self.store)), 3)
        self.assertEqual(len(session_choices(self.store, self.alpha)), 2)
        changed = switch_multi_project(self.store, value["id"], second["id"])
        self.assertEqual(changed["active_session_id"], second["id"])
        self.assertEqual(self.store.read(first["id"])["project"], str(self.alpha))

    def test_invalid_multi_selection_does_not_create_children(self) -> None:
        with self.assertRaisesRegex(ValueError, "only once"):
            create_multi_session(self.store, [self.alpha, self.alpha])
        self.assertEqual(self.store.sessions(), [])

    def test_changed_project_identity_refuses_resume(self) -> None:
        value = create_multi_session(self.store, [self.alpha, self.beta])
        manifest = self.alpha / ".counterfoil/project.json"
        data = json.loads(manifest.read_text())
        data["project_id"] = "changed-project-id"
        manifest.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            read_multi_session(self.store, value["id"])

    def test_switch_rejects_an_unrelated_saved_session(self) -> None:
        value = create_multi_session(self.store, [self.alpha, self.beta])
        other = new_single_session(self.store, self.alpha)
        with self.assertRaisesRegex(ValueError, "child session"):
            switch_multi_project(self.store, value["id"], other["id"])


if __name__ == "__main__":
    unittest.main()
