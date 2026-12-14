"""Folder identity, upload path consistency and AST-free unchanged refresh."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from reviewdesk.analysis import scan_project
from reviewdesk.knowledge import KnowledgeStore
from reviewdesk.project_sources import prepare_uploaded_sources
from reviewdesk.workbench import Workbench


FILES = [
    {"path": "main.py", "content": "from pkg.tools import calculate\nvalue = calculate()\n"},
    {"path": "pkg/__init__.py", "content": ""},
    {"path": "pkg/tools.py", "content": "def calculate():\n    return 42\n"},
]


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = Workbench(self.root / "data")

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def finish(self, identifier):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            job = self.workspace.store.get_job(identifier)
            if job["status"] not in {"running", "queued"}:
                self.assertEqual(job["status"], "succeeded", job)
                return job["result"]
            time.sleep(.01)
        self.fail("import timed out")

    def folder(self, location):
        target = self.root / location
        for item in FILES:
            path = target / item["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(item["content"].encode("utf-8"))
        return target

    def test_explicit_upload_root_matches_local_paths_and_calls(self):
        folder = self.folder("example")
        local = self.finish(self.workspace.import_folder("demo", str(folder)))
        upload = self.finish(self.workspace.import_files("demo", [
            {**item, "path": "example/" + item["path"]} for item in FILES],
            root_prefix="example", new_project=True))
        left = self.workspace.get_revision(local["revision_id"])
        right = self.workspace.get_revision(upload["revision_id"])
        self.assertEqual(left["sources"], right["sources"])
        self.assertEqual(left["program"]["calls"], right["program"]["calls"])
        self.assertTrue(any(call["resolved"] and call["callee"] == "calculate"
                            for call in left["program"]["calls"]))
        self.assertNotEqual(local["project_id"], upload["project_id"])

    def test_plain_upload_does_not_strip_package_directory(self):
        sources, _ = prepare_uploaded_sources([{"path": "pkg/module.py", "content": "x=1"}])
        self.assertEqual(sources[0].path, "pkg/module.py")

    def test_folder_prefix_must_match_every_path_and_never_hide_traversal(self):
        for prefix, path in [("demo", "other/main.py"), ("demo", "demo/../bad.py"),
                             ("../demo", "demo/main.py"), ("demo", "/demo/main.py")]:
            with self.subTest(prefix=prefix, path=path), self.assertRaises(ValueError):
                prepare_uploaded_sources([{"path": path, "content": "x=1"}], root_prefix=prefix)

    def test_upload_and_local_directory_exclusions_agree(self):
        folder = self.folder("ignored")
        excluded = [".hidden/a.py", ".venv/a.py", "venv/a.py", "build/a.py", "dist/a.py",
                    "node_modules/a.py", "site-packages/a.py", "secrets.py"]
        upload = list(FILES)
        for name in excluded:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("private=1", encoding="utf-8")
            upload.append({"path": name, "content": "private=1"})
        expected = sorted(item["path"] for item in FILES)
        selected, limits = prepare_uploaded_sources(upload)
        self.assertEqual(sorted(s.path for s in selected), expected)
        self.assertEqual(sorted(s.path for s in scan_project(folder, analyze=False).files), expected)
        self.assertTrue(any("隐藏" in note for note in limits))
        self.assertTrue(any("依赖" in note for note in limits))

    def test_upload_limits_skip_with_visible_reason(self):
        selected, limits = prepare_uploaded_sources(
            [{"path": f"file{i}.py", "content": "x=1"} for i in range(1501)] +
            [{"path": "large.py", "content": "#" * (256 * 1024 + 1)}])
        self.assertEqual(len(selected), 1500)
        self.assertTrue(any("1500" in note for note in limits))
        self.assertTrue(any("256 KiB" in note for note in limits))
        selected, limits = prepare_uploaded_sources(
            [{"path": f"file{i}.py", "content": "#" * (256 * 1024)} for i in range(33)])
        self.assertEqual(len(selected), 32)
        self.assertTrue(any("8 MiB" in note for note in limits))

    def test_same_directory_reuses_identity_and_distinct_same_name_does_not(self):
        left, right = self.folder("one/demo"), self.folder("two/demo")
        first = self.finish(self.workspace.import_folder("demo", str(left)))
        repeat = self.finish(self.workspace.import_folder("renamed display", str(left / ".")))
        other = self.finish(self.workspace.import_folder("demo", str(right)))
        self.assertEqual(first["revision_id"], repeat["revision_id"])
        self.assertNotEqual(first["project_id"], other["project_id"])
        self.assertEqual(len(self.workspace.knowledge.list_projects()), 2)
        self.assertEqual(self.workspace.get_revision(first["revision_id"])["source_path"], str(left.resolve()))

    def test_new_uploaded_projects_are_explicit_and_legacy_calls_remain_compatible(self):
        first = self.finish(self.workspace.import_files("same", FILES, new_project=True))
        second = self.finish(self.workspace.import_files("same", FILES, new_project=True))
        self.assertNotEqual(first["project_id"], second["project_id"])
        repeat = self.finish(self.workspace.import_files("same", FILES, project_id=first["project_id"]))
        self.assertEqual(first["revision_id"], repeat["revision_id"])
        legacy = self.finish(self.workspace.import_files("legacy", FILES))
        repeated_legacy = self.finish(self.workspace.import_files("legacy", FILES))
        self.assertEqual(legacy["revision_id"], repeated_legacy["revision_id"])

    def test_unchanged_directory_refresh_skips_all_ast_and_index_preparation(self):
        folder = self.folder("quick")
        first = self.finish(self.workspace.import_folder("quick", str(folder)))
        with patch("reviewdesk.understanding.PythonAdapter.analyze", side_effect=AssertionError("AST ran")), \
                patch("reviewdesk.analysis.analyze_sources", side_effect=AssertionError("scan analyzed")), \
                patch("reviewdesk.workbench.analyze_sources", side_effect=AssertionError("static analysis ran")), \
                patch.object(self.workspace.knowledge, "_prepare", side_effect=AssertionError("index rebuilt")):
            repeated = self.finish(self.workspace.refresh_project(first["project_id"]))
        self.assertEqual(first["revision_id"], repeated["revision_id"])
        self.assertTrue(repeated["unchanged"])
        self.assertEqual(repeated["refresh_mode"], "folder")

    def test_changed_folder_refresh_preserves_previous_snapshot(self):
        folder = self.folder("changed")
        first = self.finish(self.workspace.import_folder("changed", str(folder)))
        (folder / "pkg/tools.py").write_text("def calculate():\n    return 99\n", encoding="utf-8")
        second = self.finish(self.workspace.refresh_project(first["project_id"]))
        self.assertEqual(first["project_id"], second["project_id"])
        self.assertNotEqual(first["revision_id"], second["revision_id"])
        self.assertIn("42", self.workspace.get_revision(first["revision_id"])["sources"][-1]["content"])

    def test_analysis_index_and_review_versions_invalidate_cache(self):
        folder = self.folder("versions")
        last = self.finish(self.workspace.import_folder("versions", str(folder)))
        for target in ["reviewdesk.understanding.ANALYSIS_VERSION", "reviewdesk.knowledge.INDEX_VERSION",
                       "reviewdesk.review_workflow.REVIEW_ENGINE_VERSION"]:
            with self.subTest(target=target), patch(target, "next-version"):
                current = self.finish(self.workspace.refresh_project(last["project_id"]))
                repeated = self.finish(self.workspace.refresh_project(last["project_id"]))
                self.assertNotEqual(current["revision_id"], last["revision_id"])
                self.assertEqual(current["revision_id"], repeated["revision_id"])

    def test_upload_refresh_reports_saved_snapshot_boundary(self):
        first = self.finish(self.workspace.import_files("uploaded", FILES, new_project=True))
        repeated = self.finish(self.workspace.refresh_project(first["project_id"]))
        self.assertEqual(first["revision_id"], repeated["revision_id"])
        self.assertEqual(repeated["refresh_mode"], "snapshot")
        self.assertTrue(any("保存的源码快照" in note for note in repeated["limitations"]))

    def test_folder_rejects_upload_paste_and_git_without_touching_files(self):
        folder = self.folder("bound")
        first = self.finish(self.workspace.import_folder("bound", str(folder)))
        pid = first["project_id"]
        pasted = [{"path": "main.py", "content": "x = 2\n"}]
        for files in (pasted, FILES):
            with self.assertRaisesRegex(ValueError, "本机目录"):
                self.workspace.import_files("bound", files, project_id=pid)
        with self.assertRaisesRegex(ValueError, "本机目录"):
            self.workspace.import_git({"name": "bound", "project_id": pid})
        separate = self.finish(self.workspace.import_files("bound", pasted, new_project=True))
        self.assertEqual(separate["refresh_mode"], "snapshot")
        self.assertNotEqual(separate["project_id"], pid)
        self.assertEqual(len(self.workspace.knowledge.list_revisions(pid)), 1)
        self.assertEqual(self.finish(self.workspace.refresh_project(pid))["revision_id"], first["revision_id"])
        self.assertEqual((folder / "main.py").read_bytes(), FILES[0]["content"].encode())

    def test_queued_snapshot_refresh_reads_latest_after_save(self):
        first = self.finish(self.workspace.import_files("queued", FILES, new_project=True))
        opened = self.workspace.open_editor(first["revision_id"], "main.py")
        release = threading.Event()
        blocker = self.workspace.submit("import", lambda job: {"released": release.wait(10)})
        try:
            edit = self.workspace.save_editor({**opened, "content": "x = 2\n"})
            refresh = self.workspace.refresh_project(first["project_id"])
        finally:
            release.set()
        self.assertTrue(self.finish(blocker)["released"])
        saved = self.finish(edit)
        refreshed = self.finish(refresh)
        self.assertEqual(refreshed["revision_id"], saved["revision_id"])
        self.assertTrue(refreshed["unchanged"])
        self.assertEqual(len(self.workspace.knowledge.list_revisions(first["project_id"])), 2)

    def test_queued_snapshot_import_cannot_follow_later_folder_binding(self):
        first = self.finish(self.workspace.import_files("before", FILES, new_project=True))
        pid = first["project_id"]
        folder = self.folder("after")
        release = threading.Event()
        blocker = self.workspace.submit("import", lambda job: {"released": release.wait(10)})
        try:
            binding = self.workspace.import_folder("before", str(folder), project_id=pid)
            queued = self.workspace.import_files("before", [{"path": "a.py", "content": "x=2"}], project_id=pid)
        finally:
            release.set()
        self.assertTrue(self.finish(blocker)["released"])
        self.finish(binding)
        self.workspace.executor.shutdown(wait=True)
        job = self.workspace.store.get_job(queued)
        self.assertEqual(job["status"], "failed")
        self.assertIn("本机目录", job["error"])
        self.assertEqual(len(self.workspace.knowledge.list_revisions(pid)), 1)

    def test_legacy_database_migration_keeps_versions_and_source_contents(self):
        first = self.finish(self.workspace.import_files("old", FILES))
        before = self.workspace.knowledge.get_revision(first["revision_id"])
        with closing(sqlite3.connect(self.workspace.knowledge.path)) as db:
            db.execute("DROP TABLE project_sources")
            db.execute("PRAGMA user_version=1")
            db.commit()
        reopened = KnowledgeStore(self.workspace.knowledge.path)
        self.assertEqual(reopened.get_revision(first["revision_id"]), before)
        with closing(sqlite3.connect(reopened.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_empty_snapshot_refresh_after_engine_update_stays_empty(self):
        first = self.finish(self.workspace.create_empty_project("empty"))
        with patch("reviewdesk.review_workflow.REVIEW_ENGINE_VERSION", "next-review"):
            updated = self.finish(self.workspace.refresh_project(first["project_id"]))
            cached = self.finish(self.workspace.refresh_project(first["project_id"]))
        self.assertEqual(updated["revision_id"], cached["revision_id"])
        self.assertEqual(self.workspace.get_revision(updated["revision_id"])["sources"], [])

    def test_project_source_cannot_be_silently_rebound(self):
        left, right = self.folder("one"), self.folder("two")
        first = self.finish(self.workspace.import_folder("same", str(left)))
        job = self.workspace.import_folder("same", str(right), project_id=first["project_id"])
        self.workspace.executor.shutdown(wait=True)
        self.assertEqual(self.workspace.store.get_job(job)["status"], "failed")
        self.assertEqual(self.workspace.knowledge.get_project(first["project_id"])["source_path"], str(left.resolve()))


if __name__ == "__main__":
    unittest.main()
