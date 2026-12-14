"""Native source round-trips and delayed operations, without live projects or keys."""

import os
import tempfile
import time
import tokenize
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData
from PySide6.QtWidgets import QApplication, QFileDialog
from reviewdesk.intent_precompile import scan_requirements
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.editor import CodeEditor
from reviewdesk_desktop.window import DesktopWindow


class SourceWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.work = Workbench(self.root / "data")
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.addCleanup(self.close_window)
        self.errors = []
        self.host.error = Mock(side_effect=self.errors.append)
        self.host.show()
        self.ready()

    def close_window(self):
        self.host.bridge.shutdown()
        self.host.clear_editors()
        self.host.prompt.clear()
        self.host.close()
        self.app.processEvents()

    def wait(self, condition):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.012)
        self.fail(f"Qt timeout {self.host.statusBar().currentMessage()} / {self.errors}")

    def ready(self):
        self.wait(lambda: not self.host.busy and not self.host.bridge.callbacks)

    def project(self, **files):
        data = [{"path": name + ".py", "content": source} for name, source in files.items()]
        self.host.import_job(lambda: self.work.import_files("临时工作区", data, new_project=True))
        self.ready()
        self.assertFalse(self.errors)
        return self.current_editor()

    def current_editor(self) -> CodeEditor:
        editor = self.host.tabs.currentWidget()
        assert isinstance(editor, CodeEditor)
        return editor

    def rescan(self):
        # Flush pending syntax formatting before replacing the normal debounce.
        self.app.processEvents()
        self.host.intent_timer.stop()
        self.host.scan_intents()
        self.ready()

    def test_scan_reuses_only_unchanged_tabs_and_saves_live_text(self):
        host = self.host
        main = self.project(main="v = 1\n", other="n = 2\n")
        host.select_file("other.py")
        self.ready()
        other = self.current_editor()
        other.insertPlainText("## 统计总和 ##\n")
        with patch("reviewdesk_desktop.editing.scan_requirements", wraps=scan_requirements) as scan:
            self.rescan()
            self.assertEqual(1, scan.call_count)
            self.assertIn("统计总和", host.intents.item(0).text())
            host.select_file("main.py")
            with patch.object(other, "source_text", wraps=other.source_text) as unchanged:
                main.insertPlainText("# ordinary comment\n")
                self.rescan()
                unchanged.assert_not_called()
                self.assertEqual(1, scan.call_count)
            other.undo()
            self.rescan()
            self.assertEqual(0, host.intents.count())
            other.redo()
            self.rescan()
            self.assertIn("统计总和", host.intents.item(0).text())
            self.assertEqual(2, scan.call_count)
        main.insertPlainText("limit = 2\n")
        host.save_all()
        self.ready()
        self.assertFalse(self.errors)
        self.assertEqual("# ordinary comment\nlimit = 2\nv = 1\n", host.sources["main.py"]["content"])
        self.assertIn("统计总和", host.sources["other.py"]["content"])
        host.clear_editors()
        self.assertIsNone(host._intent_cache)

    def test_scan_retries_warnings_and_rejects_late_results(self):
        editor = self.project(main="pass\n")
        host = self.host
        editor.insertPlainText("##\n")
        with patch("reviewdesk_desktop.editing.scan_requirements", wraps=scan_requirements) as scan:
            self.rescan()
            self.assertEqual("需求格式待检查", host.intent_label.text())
            self.rescan()
            self.assertEqual(2, scan.call_count)
        editor.setPlainText("## 过期任务 ##\n")
        with patch.object(host, "async_call") as paused:
            self.rescan()
            fn, done, _ = paused.call_args.args
        editor.setPlainText("## 最新任务 ##\n")
        self.rescan()
        done(fn())
        self.assertIn("最新任务", host.intents.item(0).text())
        with patch("reviewdesk_desktop.editing.scan_requirements") as cached:
            self.rescan()
            cached.assert_not_called()
        editor.clear()
        self.rescan()
        self.assertEqual(0, host.intents.count())

    def test_local_unicode_crlf_save_preserves_nonbreaking_space_and_line_separator(self):
        path = self.root / "project"
        path.mkdir()
        file = path / "main.py"
        initial = 'value = "成本\u00a0预算\u2028🪁"\r\n'
        file.write_bytes(initial.encode())
        self.host.import_job(lambda: self.work.import_folder("temp", str(path)))
        self.ready()
        current = self.current_editor()
        current.insertPlainText("# 注释\n")
        self.assertEqual("# 注释\n" + initial.replace("\r\n", "\n"), self.host.drafts()[0]["content"])
        self.host.save_all()
        self.ready()
        self.assertEqual([], self.errors)
        self.assertEqual(("# 注释\r\n" + initial).encode(), file.read_bytes())
        self.assertTrue(current.document().isUndoAvailable())
        self.assertFalse(self.host.drafts())

    def test_unsupported_separators_read_only_and_export_exact_copy(self):
        original = 's = "段\u2029落"\n'
        current = self.project(main=original, other="ok = True\n")
        self.assertTrue(current.isReadOnly())
        self.assertEqual(original, current.source_text())
        path = self.root / "copy.py"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            self.host.export_current()
        self.assertEqual(original.encode(), path.read_bytes())
        self.host.select_file("other.py")
        self.ready()
        clipboard = QMimeData()
        clipboard.setText(original)
        self.current_editor().insertFromMimeData(clipboard)
        self.assertFalse(self.host.drafts())
        self.assertIn("段落分隔符", self.errors[-1])

    def test_save_as_rewrites_only_python_encoding_cookie(self):
        body = '#!/usr/bin/python\n# -*- coding: gbk -*-\ns = "中文 coding: gbk"\n'
        editor = self.project(main=body)
        path = self.root / "副本.py"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            self.host.export_current()
        with tokenize.open(path) as stream:
            self.assertEqual(body.replace("coding: gbk", "coding: utf-8", 1), stream.read())
        self.assertEqual(body, editor.source_text())
        self.assertFalse(self.host.drafts())

    def test_workspace_redaction_stops_before_any_write_and_keeps_both_drafts(self):
        editor = self.project(main="a = 1\n", other="b = 2\n")
        initial = self.host.revision["revision_id"]
        editor.insertPlainText("# keep this\n")
        self.host.select_file("other.py")
        self.ready()
        self.current_editor().insertPlainText('password = "synthetic-for-test"\n')
        pending = self.host.drafts()
        after = Mock()
        self.host.save_all(after)
        self.ready()
        after.assert_not_called()
        self.assertEqual(initial, self.host.revision["revision_id"])
        self.assertEqual(pending, self.host.drafts())
        self.assertEqual(2, len(pending))
        self.assertNotIn("synthetic-for-test", str(self.errors))
        self.assertIn("脱敏", self.errors[-1])
        self.assertEqual(1, self.host.versions.count())

    def test_committed_save_then_read_failure_keeps_latest_and_editor_draft(self):
        editor = self.project(main="v = 1\n")
        initial = self.host.revision["revision_id"]
        editor.insertPlainText("# pending\n")
        original = self.work.open_editor
        def unavailable(revision_id, path):
            if revision_id != initial:
                raise OSError("unavailable")
            return original(revision_id, path)
        after = Mock()
        with patch.object(self.work, "open_editor", side_effect=unavailable):
            self.host.save_all(after)
            self.ready()
        after.assert_not_called()
        self.assertEqual(2, self.host.versions.count())
        self.assertNotEqual(initial, self.host.revision["revision_id"])
        self.assertEqual(self.host.versions.itemData(0), self.host.revision["revision_id"])
        self.assertEqual("# pending\nv = 1\n", self.host.drafts()[0]["content"])
        self.assertIn("无法核对", self.errors[-1])

    def test_delay_open_keeps_transition_locked_and_never_overrides_new_tab(self):
        self.project(main="first = 1\n", other="second = 2\n")
        revision = self.host.revision["revision_id"]
        started, release = Event(), Event()
        original = self.work.open_editor
        def slow(rev, path):
            started.set()
            if not release.wait(8):
                raise RuntimeError("test timeout")
            return original(rev, path)
        completed = []
        with patch.object(self.work, "open_editor", side_effect=slow):
            self.host.load_revision(revision, "other.py", lambda: completed.append(self.host.active_path()))
            try:
                self.wait(started.is_set)
                self.assertTrue(self.host.busy)
                self.host.select_file("main.py")
            finally:
                release.set()
            self.ready()
        self.assertEqual(["other.py"], completed)
        self.assertEqual("other.py", self.host.active_path())
        self.assertFalse(self.errors)

    def test_delayed_format_ignored_after_switch_and_save_does_not_erase_later_edits(self):
        editor = self.project(main="x=1\n", other="pass\n")
        pending = []
        with patch.object(self.host, "async_call", side_effect=lambda fn, success: pending.append(success)):
            self.host.format_current()
        self.host.select_file("other.py")
        self.ready()
        pending.pop()("x = 1\n")
        self.assertEqual("x=1\n", editor.source_text())
        self.assertFalse(self.host.drafts())
        editor.insertPlainText("# before\n")
        completed = Mock()
        self.host.save_all(completed)
        editor.insertPlainText("# after\n")
        self.ready()
        completed.assert_not_called()
        self.assertEqual("# before\n# after\nx=1\n", self.host.drafts()[0]["content"])
        self.host.save_all()
        self.ready()
        self.assertFalse(self.host.drafts())
        self.assertEqual("# before\n# after\nx=1\n", self.host.sources["main.py"]["content"])
