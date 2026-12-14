"""Project tree metadata is independent of the files admitted into the editor."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QApplication
from reviewdesk_desktop.navigation import ProjectTree
from reviewdesk_desktop.tree_directory import list_level
from reviewdesk_desktop.tree_icons import HINT


class ProjectTreeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tree = ProjectTree()
        self.addCleanup(self.tree.close)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.jobs = []

    def queue(self, fn, ready, failed):
        self.jobs.append((fn, ready, failed))

    def finish(self):
        fn, ready, _ = self.jobs.pop(0)
        ready(fn())

    def populate(self):
        with QSignalBlocker(self.tree):
            self.tree.populate(["a.py", "pkg/__init__.py", "pkg/nested/z.py", "tests/test_a.py"],
                               title="演示项目", root=self.root, async_call=self.queue)

    def test_directory_order_empty_folders_and_lazy_library_are_view_only(self):
        for folder in (".venv/Lib", "dist", "empty", "tests", "pkg"):
            (self.root / folder).mkdir(parents=True)
        (self.root / ".venv/hidden.py").touch()
        (self.root / "a.py").touch()
        self.populate()
        root = self.tree.topLevelItem(0)
        assert root is not None
        self.assertEqual(root.text(0), "演示项目")
        self.assertTrue(root.isExpanded())
        self.finish()
        self.assertFalse(self.jobs)
        self.assertEqual([child.text(0) for i in range(root.childCount()) if (child := root.child(i))],
                         [".venv", "dist", "empty", "pkg", "tests", "a.py"])
        self.assertEqual(self.tree.folders["pkg/"].child(0).text(0), "nested")
        venv = self.tree.folders[".venv/"]
        self.assertEqual(venv.childCount(), 0)
        self.assertIn("library", venv.data(0, HINT))
        venv.setExpanded(True)
        self.finish()
        self.assertEqual(venv.child(0).text(0), "Lib")
        restricted = venv.child(1)
        self.assertIsNone(restricted.data(0, Qt.ItemDataRole.UserRole))
        self.assertNotIn(".venv/hidden.py", self.tree.nodes)
        self.assertIn("仅显示名称", restricted.toolTip(0))
        venv.setExpanded(False)
        venv.setExpanded(True)
        self.assertFalse(self.jobs)
        self.tree.folders["empty/"].setExpanded(True)
        self.finish()
        self.assertEqual(self.tree.folders["empty/"].childCount(), 0)

    def test_filter_is_purely_local_and_late_results_never_reach_a_different_project(self):
        (self.root / "dist").mkdir()
        self.populate()
        self.tree.apply_filter("z.py")
        self.assertTrue(self.tree.folders["pkg/nested/"].isExpanded())
        self.assertTrue(self.tree.folders["pkg/"].isExpanded())
        self.assertTrue(self.tree.folders["tests/"].isHidden())
        self.tree.apply_filter("")
        self.assertFalse(self.tree.folders["pkg/"].isExpanded())
        self.assertEqual(len(self.jobs), 1)
        self.tree.populate(["other.py"], title="另一个项目")
        self.finish()
        self.assertEqual(list(self.tree.nodes), ["other.py"])
        self.assertFalse(self.tree.folders)

    def test_project_manifest_attaches_in_one_batch(self):
        batches = []
        self.tree.model().rowsInserted.connect(lambda *_: batches.append(1))
        self.tree.populate([f"pkg/{i}/file.py" for i in range(100)], title="批量加载")
        self.assertEqual(len(self.tree.nodes), 100)
        self.assertEqual(len(batches), 1)

    def test_failed_directory_retries_and_limits_total_names(self):
        for name in ("first", "second", "third"):
            (self.root / name).mkdir()
        self.populate()
        _, _, failed = self.jobs.pop()
        failed("blocked")
        root = self.tree.root_item
        assert root is not None
        root.setExpanded(False)
        root.setExpanded(True)
        with patch("reviewdesk_desktop.navigation.TREE_LIMIT", 2):
            self.finish()
        self.assertEqual(len(set(self.tree.folders) & {"first/", "second/", "third/"}), 2)
        last = root.child(root.childCount()-1)
        assert last is not None
        self.assertIn("上限", last.text(0))

    def test_preview_bounds_and_restricted_paths(self):
        for i in range(5):
            (self.root / str(i)).touch()
        with patch("reviewdesk_desktop.tree_directory.LEVEL_LIMIT", 2):
            entries, truncated = list_level(self.root, "")
            self.assertEqual(len(entries), 2)
            self.assertTrue(truncated)
        for prefix in ("../", "pkg/../../", "/absolute/", "D:/other/", "a\\b/"):
            with self.assertRaises(ValueError):
                list_level(self.root, prefix)
        os.link(self.root / "0", self.root / "alias")
        self.assertEqual({name for name, *_ in list_level(self.root, "")[0]}, {"1", "2", "3", "4"})
