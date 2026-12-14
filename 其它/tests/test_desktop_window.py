"""Regression tests for real Qt main-window transitions against disposable stores."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from desktop import acquire_lock, choose_store
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.editor import requirement_block
from reviewdesk_desktop.window import DesktopWindow


class NativeWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.data = tempfile.TemporaryDirectory()
        self.root = Path(self.data.name)
        self.work = Workbench(self.root)
        self.keys = patch.object(self.work, "key", return_value="")
        self.keys.start()
        self.host = DesktopWindow(self.work)
        self.host.resize(1180, 760)
        self.host.show()
        self.wait()

    def wait(self, condition=lambda: True):
        limit = time.monotonic() + 12
        while time.monotonic() < limit:
            self.app.processEvents()
            if not self.host.busy and not self.host.bridge.callbacks and condition():
                return
            time.sleep(.012)
        self.fail(f"Desktop timed out: {self.host.statusBar().currentMessage()}")

    def tearDown(self):
        self.wait()
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.prompt.clear()
        self.host.clear_editors()
        self.host.close()
        self.host.bridge.shutdown()
        self.app.processEvents()
        self.work.close()
        self.keys.stop()
        self.data.cleanup()

    def test_workspace_first_use_shares_intents_and_reuses_the_editor(self):
        host = self.host
        self.assertFalse(host.workspace_ready)
        self.assertEqual("", host.active_path())
        self.assertIsNone(host.findChild(QPushButton, "generate"))
        host.prompt.setPlainText("生成一份离线报表")
        host.create_project()
        self.wait(lambda: host.intents.count() == 1)
        first = host.tabs
        self.assertIs(host.assistant.items.model(), host.intents.model())
        self.assertIsNotNone(host.findChild(QPushButton, "generate"))
        self.assertIsNone(host.findChild(QPushButton, "guided"))
        host.go_home()
        self.wait()
        host.open_project(host.recent.item(0))
        self.wait(lambda: host.intents.count() == 1)
        self.assertIs(first, host.tabs)

    def test_save_waits_for_completion_and_reads_one_terminal_result(self):
        host = self.host
        host.create_project()
        self.wait()
        host.tabs.currentWidget().insertPlainText("print(1)\n")
        with patch.object(self.work.store, "get_job", wraps=self.work.store.get_job) as read:
            host.save_all()
            self.wait(lambda: not host.drafts())
        self.assertEqual(1, read.call_count)
        self.assertEqual("print(1)\n", host.sources["main.py"]["content"])

    def test_single_instance_lock_and_reopen(self):
        first = acquire_lock(self.root)
        self.assertIsNotNone(first)
        with first:
            self.assertIsNone(acquire_lock(self.root))
        with acquire_lock(self.root) as second:
            self.assertIsNotNone(second)

    def test_separate_store_explicit_choice_does_not_steal_old_lock(self):
        original, other = self.root / "old", self.root / "separate"
        original.mkdir()
        def pick(name):
            def press():
                box = self.app.activeModalWidget()
                box.findChild(QPushButton, name).click()
            QTimer.singleShot(5, press)
        with acquire_lock(original):
            pick("separateStore")
            selected, alternate = choose_store(original, other)
            self.assertEqual(selected, other)
            with alternate:
                self.assertIsNone(acquire_lock(original))
                self.assertIsNone(acquire_lock(other))
                self.assertFalse((original / "knowledge.db").exists())
        pick("originalStore")
        selected, lock = choose_store(original, other)
        with lock:
            self.assertEqual(selected, original)
            self.assertIsNone(acquire_lock(original))

    def test_multiline_creation_preview_does_not_send_or_execute(self):
        text = "请计算平均值\n输入 60 和 80，应输出 70。\nprint('仅作为需求')"
        self.host.prompt.setPlainText(text)
        self.host.findChild(QPushButton, "createPreview").click()
        self.wait(lambda: any(d.objectName() == "generationDialog" and d.prepared for d in self.host.dialogs))
        dialog = next(iter(self.host.dialogs))
        self.assertEqual(dialog.prepared["requirements"][0]["text"], text)
        self.assertEqual(self.host.tabs.currentWidget().toPlainText(), requirement_block(text))
        self.assertFalse(self.host.drafts())
        self.assertFalse(self.work.execution_active())
        self.assertEqual(len(self.work.store.list_jobs()), 1)
        dialog.reject()
        self.wait(lambda: self.host.intents.count() == 1)
        self.host.toggle_assistant()
        self.assertTrue(self.host.intents.isVisible())
        self.host.show_assistant(True)
        self.assertTrue(self.host.assistant.chat)
        self.host.show_assistant(False)
        self.assertTrue(self.host.insert_intent("忽略空行。"))
        self.wait(lambda: self.host.intents.count() == 2)
        self.assertEqual(len(self.host.drafts()), 1)

    def test_tree_duplicate_names_multi_save_history_and_cancel(self):
        files = [{"path": "a/lib.py", "content": "x = 1\n"}, {"path": "b/lib.py", "content": "y = 2\n"}]
        host = self.host
        host.import_job(lambda: self.work.import_files("test", files, new_project=True))
        self.wait(lambda: host.active_path() == "a/lib.py")
        first = host.revision["revision_id"]
        host.tabs.currentWidget().insertPlainText("# left\n")
        host.files.setCurrentItem(host.files.nodes["b/lib.py"])
        self.wait(lambda: host.active_path() == "b/lib.py")
        host.tabs.currentWidget().insertPlainText("# right\n")
        host.file_search.setText("b/")
        self.assertTrue(host.files.nodes["a/lib.py"].isHidden())
        self.assertFalse(host.files.nodes["b/lib.py"].isHidden())
        with patch.object(host, "ask_leave", return_value=QMessageBox.StandardButton.Cancel):
            host.go_home()
        self.assertEqual(len(host.drafts()), 2)
        host.findChild(QPushButton, "saveFile").click()
        self.wait(lambda: not host.drafts())
        self.assertEqual([s["content"] for s in host.revision["sources"]], ["# left\nx = 1\n", "# right\ny = 2\n"])
        self.assertEqual(host.versions.count(), 3)
        host.switch_revision(host.versions.findData(first))
        self.wait(lambda: host.revision["revision_id"] == first)
        self.assertTrue(host.tabs.currentWidget().isReadOnly())
        self.assertFalse(host.findChild(QPushButton, "saveFile").isEnabled())
        host.go_home()
        self.wait(lambda: host.recent.count())
        host.open_project(host.recent.item(0))
        self.wait(lambda: host.editable)
        self.assertEqual(host.tabs.currentWidget().toPlainText(), "# left\nx = 1\n")

    def test_external_edit_keeps_disk_and_unsaved_buffer(self):
        path = self.root / "project"
        path.mkdir()
        file = path / "a.py"
        file.write_text("y = 1\n", encoding="utf-8")
        host = self.host
        host.import_job(lambda: self.work.import_folder("test", str(path)))
        self.wait(lambda: host.active_path() == "a.py")
        host.tabs.currentWidget().insertPlainText("# draft\n")
        file.write_text("external = 2\n", encoding="utf-8")
        errors = []
        host.error = errors.append
        host.save_all()
        self.wait(lambda: bool(errors))
        self.assertEqual(file.read_text(encoding="utf-8"), "external = 2\n")
        self.assertEqual(host.drafts()[0]["content"], "# draft\ny = 1\n")

    def test_create_empty_main_add_module_and_format(self):
        host = self.host
        host.findChild(QPushButton, "createBlank").click()
        self.wait(lambda: host.active_path() == "main.py")
        from reviewdesk_desktop.new_entry import CreateEntryDialog
        host.add_file()
        dialog = host.findChild(CreateEntryDialog, "createEntryDialog")
        assert dialog is not None
        dialog.name.setText("calc")
        dialog.findChild(QPushButton, "entryCreate").click()
        self.wait(lambda: host.active_path() == "calc.py")
        host.tabs.currentWidget().insertPlainText("def plus(x): return x+1\n")
        host.format_current()
        self.wait()
        self.assertIn("return x + 1", host.drafts()[0]["content"])
        host.tabs.currentWidget().undo()
        self.assertIn("return x+1", host.drafts()[0]["content"])
        self.assertEqual(host.files.topLevelItemCount(), 1)
        root = host.files.topLevelItem(0)
        self.assertEqual(root.text(0), host.revision["project_name"])
        self.assertEqual({root.child(i).text(0) for i in range(root.childCount())}, {"main.py", "calc.py"})

