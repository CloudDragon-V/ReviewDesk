"""Version inspection uses disposable local snapshots and never sends code."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton
from reviewdesk.intent_precompile import _program
from reviewdesk.models import SourceFile
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.revision_changes import RevisionChanges, first_change
from reviewdesk_desktop.window import DesktopWindow


class RevisionChangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        network = self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline")))
        self.addCleanup(network.assert_not_called)
        self.work = Workbench(root / "library")
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.host.show()
        self.addCleanup(self.shutdown)
        self.wait()
        files = {"items.py": "# 数量\ncount = 10\n", "main.py": "print('run')\n", "retired.py": "old = 1\n"}
        self.save(files)
        self.host.load_revision(self.revision, "main.py")
        self.wait()

    def shutdown(self):
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.bridge.shutdown()
        self.host.clear_editors()
        self.host.close()
        self.app.processEvents()

    def save(self, files, **generation):
        data = _program(files)
        previous = self.host.revision
        if generation:
            data["generation"] = dict(generation, source_revision_id=previous["revision_id"], requirements=[],
                                      changed_paths=[*files, *generation.get("resource_paths", [])])
        sources = [SourceFile(path, content) for path, content in files.items()]
        self.revision = self.work.knowledge.save_revision(
            "比较测试", sources, data, project_id=previous.get("project_id"), force_new=bool(previous),
            expected_revision_id=previous.get("revision_id"), new_project=not previous)["revision_id"]

    def wait(self):
        deadline = time.monotonic() + 14
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.host.busy and not self.host.bridge.callbacks:
                return
            time.sleep(.01)
        self.fail(self.host.statusBar().currentMessage())

    def changes(self):
        trigger = self.host.findChild(QPushButton, "revisionChanges")
        assert trigger
        trigger.click()
        self.wait()
        dialog = next(d for d in self.host.dialogs if isinstance(d, RevisionChanges))
        self.assertTrue(dialog.files, dialog.status.text())
        return dialog

    def test_after_apply_focus_changed_code_compare_and_reopen(self):
        self.host.open_revision_changes()
        self.assertIn("首个版本", self.host.statusBar().currentMessage())
        original = self.revision
        self.save({"items.py": "# 数量\ncount = 100\n", "main.py": "print('run')\n", "loader.py": "import json\n"},
                  summary="调整数量，增加加载逻辑。")
        self.host.generation_applied({"revision_id": self.revision, "changed_paths": ["items.py", "loader.py"]})
        self.wait()
        self.assertEqual(self.host.active_path(), "items.py")
        self.assertEqual(self.host.editors["items.py"].textCursor().blockNumber(), 1)
        self.assertIn("工作台副本", self.host.statusBar().currentMessage())
        self.host.load_revision(self.revision, "main.py")
        self.wait()
        dialog = self.changes()
        self.assertEqual(dialog.base, original)
        self.assertEqual(dialog.files[dialog.list.currentRow()]["path"], "items.py")
        self.assertIn("-count = 10\n+count = 100", dialog.diff.toPlainText())
        self.assertEqual(dialog.after.toPlainText(), "# 数量\ncount = 100\n")
        self.assertEqual(dialog.before.toPlainText(), "# 数量\ncount = 10\n")
        self.assertTrue(all(view.isReadOnly() for view in (dialog.before, dialog.after, dialog.diff)))
        dialog.open_file.click()
        self.wait()
        self.assertEqual(self.host.active_path(), "items.py")
        self.assertEqual(self.host.editors["items.py"].textCursor().blockNumber(), 1)
        self.assertFalse(self.host.drafts())

    def test_resource_is_live_only_while_code_is_a_snapshot(self):
        folder = self.host.resource_root
        assert folder
        data = folder / "items.json"
        data.write_text('[{"price":12}]', encoding="utf-8")
        self.save({"items.py": "import json\n", "main.py": "import items\n"},
                  resource_paths=["items.json"], summary="在工作目录下新建数据。")
        self.host.generation_applied({"revision_id": self.revision, "changed_paths": ["items.py", "items.json"],
                                      "resource_paths": ["items.json"]})
        self.wait()
        self.assertEqual(self.host.active_path(), "items.json")
        self.host.editors["items.json"].insertPlainText("草稿")
        dialog = self.changes()
        self.assertEqual(dialog.tabs.tabText(dialog.tabs.currentIndex()), "当前磁盘内容")
        self.assertEqual(dialog.after.toPlainText(), '[{"price":12}]')
        self.assertFalse(dialog.tabs.isTabEnabled(0))
        self.assertIn("不随源码", dialog.status.text())
        dialog.open_file.click()
        self.wait()
        self.assertIn("草稿", self.host.editors["items.json"].toPlainText())
        self.assertEqual(data.read_text(encoding="utf-8"), '[{"price":12}]')

    def test_deleted_renamed_added_and_late_selection_results(self):
        self.save({"new.py": "old = 1\n", "added.py": "x = 3\n"})
        self.host.load_revision(self.revision)
        self.wait()
        dialog = self.changes()
        by_path = {f["path"]: i for i, f in enumerate(dialog.files)}
        dialog.list.setCurrentRow(by_path["main.py"])
        self.wait()
        self.assertFalse(dialog.open_file.isEnabled())
        self.assertEqual(dialog.before.toPlainText(), "print('run')\n")
        dialog.list.setCurrentRow(by_path["new.py"])
        self.wait()
        self.assertIn("仅路径变化", dialog.status.text())
        self.assertEqual(dialog.before.toPlainText(), dialog.after.toPlainText())
        dialog.list.setCurrentRow(by_path["items.py"])
        dialog.list.setCurrentRow(by_path["added.py"])
        self.wait()
        self.assertTrue(dialog.open_file.isEnabled())
        self.assertFalse(dialog.tabs.isTabEnabled(2))
        self.assertEqual(dialog.after.toPlainText(), "x = 3\n")
        dialog.list.setCurrentRow(by_path["items.py"])
        dialog.reject()
        self.wait()
        self.assertFalse(self.host.dialogs)

    def test_change_line_handles_eof_and_literal_unicode_separator(self):
        self.assertEqual(1, first_change("head\nremoved", "head"))
        self.assertEqual(2, first_change("a\u2028b\r\nx", "a\u2028b\ny"))
        self.assertEqual(1, first_change("", ""))
        self.assertEqual(2, first_change("a", "a\nb"))
