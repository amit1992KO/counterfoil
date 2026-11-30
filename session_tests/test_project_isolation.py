"""Cross-project state and owner isolation in one repository and copied checkouts."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from counterfoil_session.app import Inspector
from counterfoil_session.assessment import (
    assess,
    assessment_history,
    assessment_input_template,
    inspect_work,
    list_assessment_inputs,
    read_assessment,
    review_assessment,
    work_listing,
)
from counterfoil_session.cli import main, parser, shell
from counterfoil_session.observer import snapshot as observer_snapshot
from counterfoil_session.owner_config import load_owner_config_for
from counterfoil_session.project import (
    initialize,
    primitive_store_for,
    project_context,
    project_context_for,
)
from counterfoil_session.project_scope import ProjectRef, resolve_project
from counterfoil_session.replica import initialize_project_replica
from counterfoil_session.review_cli import dispatch
from counterfoil_session.session_binding import RefusalKind, SessionBindingRefusal
from counterfoil_session.store import Store


class ProjectIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repository)], check=True)
        initialize(self.repository)
        self.ref_main = initialize_project_replica(
            resolve_project(self.repository),
            "00000000-0000-4000-8000-000000000000",
        )
        (self.repository / "main-context.md").write_text("MAIN_PRIVATE_SENTINEL\n")
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["context"] = ["main-context.md"]
        manifest["observation"] = {"records": ["content"]}
        manifest_path.write_text(json.dumps(manifest))
        for slug in ("alpha", "beta"):
            self._internal(slug)
        self.ref_a = initialize_project_replica(
            resolve_project(self.repository, "project-alpha"),
            "00000000-0000-4000-8000-000000000001",
        )
        self.ref_b = initialize_project_replica(
            resolve_project(self.repository, "project-beta"),
            "00000000-0000-4000-8000-000000000002",
        )

    def _internal(self, slug: str) -> None:
        content = self.repository / "content" / slug
        content.mkdir(parents=True)
        (content / "work.json").write_text(
            json.dumps({"title": f"{slug} work", "work_id": "shared-work"})
        )
        directory = self.repository / ".counterfoil/projects" / slug
        directory.mkdir(parents=True)
        (directory / "METHOD.md").write_text(f"{slug.upper()[0]}_SENTINEL\n")
        (directory / "method.json").write_bytes(
            (self.repository / ".counterfoil/method.json").read_bytes()
        )
        (directory / "project.json").write_text(
            json.dumps(
                {
                    "schema": "counterfoil-internal-project-v1",
                    "project_id": f"project-{slug}",
                    "slug": slug,
                    "display_name": slug.title(),
                    "content_scope": [f"content/{slug}"],
                    "method_file": f".counterfoil/projects/{slug}/method.json",
                    "guide_file": f".counterfoil/projects/{slug}/METHOD.md",
                    "bindings": {
                        "work": {
                            "kind": "sqlite",
                            "path": f".counterfoil/state/projects/project-{slug}/work.db",
                        },
                        "evidence": {"kind": "files", "path": f"content/{slug}"},
                    },
                    "context_packages": {},
                    "loadouts": {},
                    "default_loadout_id": None,
                }
            )
        )

    def _put_work(self, store: object, label: str) -> None:
        store.put(
            {
                "id": "shared-work",
                "kind": "work",
                "expected_revision": 0,
                "write_key": f"write-{label}",
                "body": {"outcome": label, "acceptance": ["reviewed"]},
                "links": [],
            }
        )

    def test_project_context_excludes_other_project_sentinels(self) -> None:
        rendered = json.dumps(project_context_for(self.ref_a), sort_keys=True)
        self.assertIn("A_SENTINEL", rendered)
        self.assertNotIn("B_SENTINEL", rendered)
        self.assertNotIn("MAIN_PRIVATE_SENTINEL", rendered)

    def test_main_context_paths_inside_internal_scope_are_refused(self) -> None:
        path = self.repository / "content/alpha/leaked.md"
        path.write_text("A_PRIVATE_CONTEXT\n")
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["context"] = ["content/alpha/leaked.md"]
        manifest_path.write_text(json.dumps(manifest))
        for read in (
            lambda: project_context(self.repository),
            lambda: project_context_for(self.ref_main),
        ):
            with (
                self.subTest(read=read),
                self.assertRaisesRegex(ValueError, "Main project context.*internal"),
            ):
                read()

    def test_corrupt_sibling_replica_does_not_block_main_work_listing(self) -> None:
        main = primitive_store_for(self.ref_main)
        main.initialize()
        self._put_work(main, "main")
        sibling_identity = self.ref_b.private_state_root / "replica.json"
        sibling_identity.write_text("not json")
        for target in (self.repository, self.ref_main):
            with self.subTest(target=type(target).__name__):
                works = work_listing(target)["works"]
                self.assertEqual([row["work_ref"] for row in works], ["record:shared-work"])
                self.assertEqual(works[0]["title"], "main")

    def test_internal_session_pins_replica_across_replacement(self) -> None:
        store = Store(self.root / "saved-sessions")
        session = store.create(self.ref_a, project_bound=True)
        self.assertEqual(store.read(session["id"])["replica_id"], self.ref_a.replica_id)
        with self.assertRaisesRegex(ValueError, "immutable"):
            store.update(
                session["id"], lambda value: value.update(replica_id=self.ref_b.replica_id)
            )
        identity = self.ref_a.private_state_root / "replica.json"
        replacement = json.loads(identity.read_text())
        replacement["replica_id"] = "00000000-0000-4000-8000-000000000099"
        identity.write_text(json.dumps(replacement))
        with self.assertRaisesRegex(ValueError, "replica"):
            store.for_launch(session["id"])

    def test_internal_session_resolves_explicit_private_state_root(self) -> None:
        external = self.root / "separate-project-state"
        selected = initialize_project_replica(
            resolve_project(self.repository, "project-alpha", state_root=external),
            "00000000-0000-4000-8000-000000000088",
        )
        store = Store(self.root / "saved-sessions")
        session = store.create(selected, project_bound=True)
        self.assertEqual(store.for_launch(session["id"])["project_id"], "project-alpha")

    def test_legacy_main_session_reads_without_replica_pin(self) -> None:
        store = Store(self.root / "saved-sessions")
        session = store.create(self.repository, project_bound=True)
        self.assertNotIn("replica_id", store.read(session["id"]))
        self.assertEqual(
            store.for_launch(session["id"])["project_id"], self.ref_main.project_id
        )

    def test_shell_and_inspector_use_selected_internal_work(self) -> None:
        store = Store(self.root / "saved-sessions")
        session = store.create(self.ref_a, project_bound=True)
        output = StringIO()
        with (
            patch("counterfoil_session.cli.ensure_server", return_value={"port": 12345}),
            patch("builtins.input", side_effect=["work list", "detach"]),
            redirect_stdout(output),
        ):
            self.assertEqual(shell(store, session["id"]), 0)
        self.assertIn("file:content/alpha/work.json", output.getvalue())
        inspector = Inspector(store, session["id"])
        listed = inspector.work_list()
        self.assertEqual(listed["project_id"], "project-alpha")
        self.assertTrue(
            any(row["work_ref"] == "file:content/alpha/work.json" for row in listed["works"])
        )

    def test_internal_inspector_state_reads_only_selected_owners(self) -> None:
        for ref, label in (
            (self.ref_main, "MAIN_INSPECTOR_SENTINEL"),
            (self.ref_a, "A_INSPECTOR_SENTINEL"),
            (self.ref_b, "B_INSPECTOR_SENTINEL"),
        ):
            selected = primitive_store_for(ref)
            selected.initialize()
            self._put_work(selected, label)
        store = Store(self.root / "saved-sessions")
        session = store.create(self.ref_a, project_bound=True)
        state = Inspector(store, session["id"]).state()
        self.assertEqual(state["project_id"], self.ref_a.project_id)
        self.assertEqual(
            state["primitive_owners"]["work"]["path"],
            ".counterfoil/state/projects/project-alpha/work.db",
        )
        rendered = json.dumps(state)
        self.assertIn("A_INSPECTOR_SENTINEL", rendered)
        self.assertNotIn("MAIN_INSPECTOR_SENTINEL", rendered)
        self.assertNotIn("B_INSPECTOR_SENTINEL", rendered)

    def test_internal_inspector_detail_and_check_keep_saved_log_project(self) -> None:
        store = Store(self.root / "saved-sessions")
        session = store.create(self.ref_a, project_bound=True)
        work_ref = "file:content/alpha/work.json"
        store.select_work(session["id"], work_ref, project_ref=self.ref_a)
        log = self.root / "worker.jsonl"
        log.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {"id": "native-a", "cwd": str(self.repository)},
                }
            )
            + "\n"
        )
        store.update(
            session["id"],
            lambda value: value["launches"].append(
                {
                    "id": "launch-a",
                    "provider": "codex",
                    "provider_session_id": "native-a",
                    "work_ref": work_ref,
                }
            ),
        )
        store.add_source(session["id"], "codex", log, launch_id="launch-a")
        inspector = Inspector(store, session["id"])
        detail = inspector.work_detail(work_ref)
        self.assertEqual(detail["project_id"], self.ref_a.project_id)
        self.assertEqual(
            detail["snapshot"]["source_specs"][0]["project_id"], self.ref_a.project_id
        )
        self.assertEqual(detail["snapshot"]["source_specs"][0]["project"], str(self.repository))
        self.assertEqual(
            detail["snapshot"]["source_specs"][0]["replica_id"], self.ref_a.replica_id
        )
        self.assertEqual(
            detail["snapshot"]["coverage"]["native_sources"][0]["root_cwd_association"][
                "native_runs"
            ],
            ["native-a"],
        )
        from counterfoil_session.review_cli import selected_sources

        original_source = store.read(session["id"])["sources"][0]
        for field, value in (
            ("project_id", self.ref_b.project_id),
            ("project", str(self.root)),
            ("replica_id", "another-replica"),
            ("provider_session_id", "another-native-session"),
        ):
            with self.subTest(field=field):
                store.update(
                    session["id"],
                    lambda record, key=field, item=value: record["sources"][0].update(
                        {key: item}
                    ),
                )
                with self.assertRaisesRegex(ValueError, "selected project|conflicts"):
                    inspector.work_detail(work_ref)
                store.update(
                    session["id"],
                    lambda record: record["sources"].__setitem__(0, dict(original_source)),
                )
        # A subsequent selection never rewrites an earlier launch's Work.
        (self.repository / "content/alpha/other.json").write_text('{"title":"Other Work"}')
        store.select_work(
            session["id"], "file:content/alpha/other.json", project_ref=self.ref_a
        )
        pinned_sources = selected_sources(store.read(session["id"]), work_ref)
        self.assertEqual(pinned_sources[0]["work_ref"], work_ref)
        self.assertEqual(pinned_sources[0]["provider_session_id"], "native-a")
        store.update(
            session["id"],
            lambda record: record["launches"][0].update(
                work_ref="file:content/alpha/other.json"
            ),
        )
        with self.assertRaisesRegex(ValueError, "Work conflicts"):
            inspector.work_detail(work_ref)
        store.update(
            session["id"], lambda record: record["launches"][0].update(work_ref=work_ref)
        )
        receipt = inspector.action(
            "/api/check",
            {
                "project_id": self.ref_a.project_id,
                "work_ref": work_ref,
                "persist": False,
                "input_file": None,
            },
        )
        self.assertEqual(receipt["project_id"], self.ref_a.project_id)
        self.assertFalse(primitive_store_for(self.ref_a).path.exists())
        self.assertNotIn("project_id", store.read(session["id"])["sources"][0])
        store.update(
            session["id"],
            lambda value: value["sources"][0].update(project_id=self.ref_b.project_id),
        )
        with self.assertRaisesRegex(ValueError, "selected project"):
            inspector.work_detail(work_ref)
        with self.assertRaisesRegex(ValueError, "selected project"):
            inspector.state()

    def test_main_observer_excludes_internal_content_from_broad_owner(self) -> None:
        (self.repository / "content/main.json").write_text('{"title":"MAIN_OBSERVER_SENTINEL"}')
        observed = observer_snapshot(self.repository, [])
        self.assertEqual(observed["project_id"], self.ref_main.project_id)
        rendered = json.dumps(observed)
        self.assertIn("content/main.json", rendered)
        self.assertNotIn("content/alpha/work.json", rendered)
        self.assertNotIn("content/beta/work.json", rendered)

    def test_cli_attach_launches_saved_internal_project(self) -> None:
        store = Store(self.root / "saved-sessions")
        session = store.create(self.ref_a, project_bound=True)
        with (
            patch("counterfoil_session.cli.ensure_server", return_value={"port": 12345}),
            patch(
                "counterfoil_session.launch.provider_command",
                return_value=[sys.executable, "-c", "pass"],
            ),
        ):
            self.assertEqual(
                main(["--state-dir", str(store.root), "attach", session["id"], "codex"]), 0
            )
        receipt = store.read(session["id"])["launches"][0]
        snapshot = json.loads(Path(receipt["instruction_snapshot"]).read_text())
        self.assertIn("A_SENTINEL", snapshot["prompt"])
        self.assertNotIn("MAIN_PRIVATE_SENTINEL", snapshot["prompt"])

    def test_same_work_ids_have_separate_databases_and_assessment_reviews(self) -> None:
        main = primitive_store_for(self.ref_main)
        a = primitive_store_for(self.ref_a)
        b = primitive_store_for(self.ref_b)
        for store, label in ((main, "main"), (a, "alpha"), (b, "beta")):
            store.initialize()
            self._put_work(store, label)
        self.assertEqual(
            [store.list_records("work")[0]["body"]["outcome"] for store in (main, a, b)],
            ["main", "alpha", "beta"],
        )
        receipt = assess(self.ref_a, "record:shared-work", sources=[], persist=True)
        review = review_assessment(
            self.ref_a,
            receipt["id"],
            "accepted-with-gaps",
            "Reviewer",
            "Scoped review",
            expected_digest=receipt["digest"],
        )
        self.assertEqual(read_assessment(self.ref_a, receipt["id"])["review"], review)
        self.assertEqual(assessment_history(self.ref_b, "record:shared-work"), [])
        with self.assertRaises(ValueError):
            read_assessment(self.ref_b, receipt["id"])

    def test_same_project_id_in_two_replicas_has_separate_databases(self) -> None:
        second = self.root / "clone"
        shutil.copytree(self.repository, second, ignore=shutil.ignore_patterns("state"))
        ref_a_two = initialize_project_replica(
            resolve_project(second, "project-alpha"),
            "00000000-0000-4000-8000-000000000003",
        )
        self.assertNotEqual(
            primitive_store_for(self.ref_a).path,
            primitive_store_for(ref_a_two).path,
        )
        self.assertNotEqual(self.ref_a.replica_id, ref_a_two.replica_id)

    def test_sqlite_owner_must_name_selected_private_database(self) -> None:
        self.assertEqual(
            load_owner_config_for(self.ref_a)["bindings"]["work"]["path"],
            ".counterfoil/state/projects/project-alpha/work.db",
        )
        declaration = self.ref_a.declaration_path
        manifest = json.loads(declaration.read_text())
        for wrong in (
            ".counterfoil/state/work.db",
            ".counterfoil/state/projects/project-beta/work.db",
        ):
            with self.subTest(wrong=wrong):
                manifest["bindings"]["work"]["path"] = wrong
                declaration.write_text(json.dumps(manifest))
                with self.assertRaises(ValueError):
                    load_owner_config_for(resolve_project(self.repository, "project-alpha"))

    def test_undeclared_internal_owners_use_selected_fallback(self) -> None:
        declaration = self.ref_b.declaration_path
        manifest = json.loads(declaration.read_text())
        manifest["bindings"] = {}
        declaration.write_text(json.dumps(manifest))
        ref = resolve_project(self.repository, "project-beta")
        bindings = load_owner_config_for(ref)["bindings"]
        self.assertEqual(
            bindings["work"],
            {
                "kind": "sqlite",
                "path": ".counterfoil/state/projects/project-beta/work.db",
            },
        )
        self.assertNotEqual(primitive_store_for(ref).path, primitive_store_for(self.ref_a).path)

    def test_main_broad_owner_excludes_internal_scopes(self) -> None:
        main = work_listing(self.repository)
        scoped_main = work_listing(self.ref_main)
        a = work_listing(self.ref_a)
        self.assertFalse(any("content/alpha" in row["work_ref"] for row in main["works"]))
        self.assertFalse(any("content/beta" in row["work_ref"] for row in main["works"]))
        self.assertEqual(main["works"], scoped_main["works"])
        self.assertTrue(any("content/alpha" in row["work_ref"] for row in a["works"]))

    def test_case_variant_main_owner_cannot_enumerate_internal_scope(self) -> None:
        variant = self.repository / "Content/alpha"
        variant.mkdir(parents=True, exist_ok=True)
        (variant / "variant.json").write_text('{"title":"CASE_VARIANT_SENTINEL"}')
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["observation"]["records"] = ["Content"]
        manifest_path.write_text(json.dumps(manifest))
        same_directory = variant.samefile(self.repository / "content/alpha")
        for target in (self.repository, resolve_project(self.repository)):
            listed = any(
                "variant.json" in row["work_ref"] for row in work_listing(target)["works"]
            )
            self.assertEqual(listed, not same_directory)
            with self.assertRaises(ValueError):
                inspect_work(target, "file:content/alpha/work.json", sources=[])
            if same_directory:
                with self.assertRaises(ValueError):
                    inspect_work(target, "file:Content/alpha/variant.json", sources=[])
            else:
                self.assertEqual(
                    inspect_work(target, "file:Content/alpha/variant.json", sources=[])[
                        "project_id"
                    ],
                    self.ref_main.project_id,
                )

    def test_missing_main_database_keeps_legacy_error(self) -> None:
        primitive_store_for(self.ref_main).path.unlink()
        for target in (self.repository, self.ref_main):
            with self.subTest(target=type(target).__name__), self.assertRaises(ValueError):
                work_listing(target)

    def test_distinct_case_variant_owner_remains_main_owned(self) -> None:
        variant = self.repository / "Content/alpha"
        variant.mkdir(parents=True, exist_ok=True)
        (variant / "variant.json").write_text('{"title":"DISTINCT_CASE_SENTINEL"}')
        manifest_path = self.repository / ".counterfoil/project.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["observation"]["records"] = ["Content"]
        manifest_path.write_text(json.dumps(manifest))
        scope = self.repository / "content/alpha"
        original_samefile = Path.samefile

        def case_sensitive_samefile(path: Path, other: Path) -> bool:
            if path == variant and other == scope:
                return False
            return original_samefile(path, other)

        with patch.object(Path, "samefile", case_sensitive_samefile):
            for target in (self.repository, resolve_project(self.repository)):
                self.assertTrue(
                    any(
                        "Content/alpha/variant.json" in row["work_ref"]
                        for row in work_listing(target)["works"]
                    )
                )
                self.assertEqual(
                    inspect_work(target, "file:Content/alpha/variant.json", sources=[])[
                        "project_id"
                    ],
                    self.ref_main.project_id,
                )
            with self.assertRaises(ValueError):
                inspect_work(self.ref_a, "file:Content/alpha/variant.json", sources=[])

    def test_saved_internal_session_can_select_check_and_review(self) -> None:
        primitive_store_for(self.ref_a).initialize()
        store = Store(self.root / "saved-sessions")
        session = store.create(self.ref_a, "Alpha", project_bound=True)
        work_ref = "file:content/alpha/work.json"

        def command(*argv: str, target: Path | ProjectRef = self.ref_a) -> tuple[int, dict]:
            with redirect_stdout(StringIO()) as output:
                status = dispatch(
                    parser().parse_args(list(argv)),
                    store,
                    target,
                    session["id"],
                    environment={},
                )
            return status, json.loads(output.getvalue())

        _, selection = command("work", "select", work_ref, "--lane", "alpha")
        self.assertEqual(selection["project_id"], self.ref_a.project_id)
        self.assertEqual(store.read(session["id"])["work_ref"], work_ref)
        _, receipt = command("check", "--json")
        self.assertEqual(receipt["project_id"], self.ref_a.project_id)
        self.assertEqual(receipt["work_ref"], work_ref)
        _, review = command(
            "review",
            "--assessment",
            receipt["id"],
            "--verdict",
            "accepted-with-gaps",
            "--reviewer",
            "Reviewer",
            "--rationale",
            "Scoped review",
            "--expected-digest",
            receipt["digest"],
        )
        self.assertEqual(review["project_id"], self.ref_a.project_id)
        self.assertEqual(read_assessment(self.ref_a, receipt["id"])["review"], review)

    def test_a_main_path_review_command_refuses_an_internal_projects_session(self) -> None:
        """The main-path target checks the Project ID like an exact ProjectRef does."""
        store = Store(self.root / "saved-sessions")
        internal = store.create(self.ref_a, "Alpha", project_bound=True)
        before = store.read(internal["id"])
        work = "file:content/alpha/work.json"
        for argv, flag in (
            (("work", "list"), False),  # a project listing takes no --session
            (("work", "select", work), True),
            (("check", "--work", work, "--read-only"), True),
        ):
            sources: list[tuple[str, str | None, tuple[str, ...]]] = [
                ("attached shell", internal["id"], ())
            ]
            if flag:
                sources.append(("--session", None, ("--session", internal["id"])))
            for source, attached, named in sources:
                with self.subTest(argv=argv, source=source):
                    with self.assertRaises(SessionBindingRefusal) as refusal:
                        dispatch(
                            parser().parse_args([*argv, *named]),
                            store,
                            self.repository,
                            attached,
                            environment={},
                        )
                    self.assertEqual(refusal.exception.kind, RefusalKind.FOREIGN_PROJECT)
        self.assertEqual(store.read(internal["id"]), before)

    def test_internal_work_select_with_no_session_is_refused_by_kind(self) -> None:
        store = Store(self.root / "saved-sessions")
        with redirect_stdout(StringIO()), self.assertRaises(SessionBindingRefusal) as refusal:
            dispatch(
                parser().parse_args(["work", "select", "file:content/alpha/work.json"]),
                store,
                self.ref_a,
                None,
                environment={},
            )
        self.assertEqual(
            refusal.exception.kind, RefusalKind.INTERNAL_PROJECT_NEEDS_EXPLICIT_SESSION
        )
        self.assertEqual(store.sessions(), [])

    def test_cross_scope_file_references_are_refused(self) -> None:
        self.assertEqual(
            inspect_work(self.ref_a, "file:content/alpha/work.json", sources=[])["project_id"],
            "project-alpha",
        )
        with self.assertRaises(ValueError):
            inspect_work(self.ref_a, "file:content/beta/work.json", sources=[])
        with self.assertRaises(ValueError):
            inspect_work(self.ref_main, "file:content/alpha/work.json", sources=[])
        work = self.repository / "content/alpha/work.json"
        body = json.loads(work.read_text())
        body["evidence"] = [{"path": "content/beta/work.json"}]
        work.write_text(json.dumps(body))
        with self.assertRaises(ValueError):
            inspect_work(self.ref_a, "file:content/alpha/work.json", sources=[])

    def test_absent_database_and_cross_project_native_source_are_bounded(self) -> None:
        b = primitive_store_for(self.ref_b)
        b.initialize()
        self._put_work(b, "beta")
        self.assertFalse(primitive_store_for(self.ref_a).path.exists())
        self.assertEqual(assessment_history(self.ref_a, "file:content/alpha/work.json"), [])
        main_bytes = primitive_store_for(self.ref_main).path.read_bytes()
        with self.assertRaises(ValueError):
            assess(self.ref_a, "file:content/alpha/work.json", sources=[], persist=True)
        self.assertEqual(primitive_store_for(self.ref_main).path.read_bytes(), main_bytes)
        self.assertEqual(b.list_records("work")[0]["body"]["outcome"], "beta")
        with self.assertRaises(ValueError):
            inspect_work(
                self.ref_a,
                "file:content/alpha/work.json",
                sources=[
                    {
                        "provider": "codex",
                        "path": "/tmp/other.jsonl",
                        "project_id": "project-beta",
                    }
                ],
            )

    def test_assessment_inputs_are_selected_project_metadata(self) -> None:
        work_ref = "file:content/alpha/work.json"
        descriptor = assessment_input_template(self.ref_a, work_ref, sources=[])
        directory = self.repository / ".counterfoil/projects/alpha/review-inputs"
        directory.mkdir()
        path = directory / "review.json"
        path.write_text(json.dumps(descriptor))
        relative = ".counterfoil/projects/alpha/review-inputs/review.json"
        snapshot = inspect_work(self.ref_a, work_ref, sources=[], input_file=relative)
        self.assertEqual(snapshot["input_file"], relative)
        self.assertEqual(list_assessment_inputs(self.ref_a, work_ref)[0]["path"], relative)
        self.assertEqual(list_assessment_inputs(self.ref_b, work_ref), [])
        with self.assertRaises(ValueError):
            inspect_work(
                self.ref_b, "file:content/beta/work.json", sources=[], input_file=relative
            )

    def test_copied_identity_and_damaged_database_do_not_touch_other_project(self) -> None:
        a = primitive_store_for(self.ref_a)
        b = primitive_store_for(self.ref_b)
        for store, label in ((a, "alpha"), (b, "beta")):
            store.initialize()
            self._put_work(store, label)
        b_bytes = b.path.read_bytes()
        a.path.write_bytes(b"not sqlite")
        with self.assertRaises(ValueError):
            a.list_records("work")
        self.assertEqual(b.list_records("work")[0]["body"]["outcome"], "beta")
        self.assertEqual(b.path.read_bytes(), b_bytes)
        copied = self.root / "copied"
        shutil.copytree(self.repository, copied)
        with self.assertRaisesRegex(ValueError, "Copied private replica identity"):
            resolve_project(copied, "project-alpha")


if __name__ == "__main__":
    unittest.main()
