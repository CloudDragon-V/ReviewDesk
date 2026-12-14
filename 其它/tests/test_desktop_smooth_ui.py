"""Exercise incremental console, file tree and editor work using disposable Qt widgets."""

import gc
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from reviewdesk_desktop.console_output import update_output
from reviewdesk_desktop.editor import CodeEditor, PythonInk, _SlicedInk
from reviewdesk_desktop.generation_widgets import reader
from reviewdesk_desktop.navigation import ProjectTree
from reviewdesk_desktop.resources import ProjectFiles


class _Workspace(ProjectFiles):
    def __init__(self, root):
        self.files = ProjectTree()
        self.revision = {"project_id": "p", "revision_id": "v", "project_name": "demo", "source_path": str(root)}
        self.editable = True
        self.resource_root = root
        self.resource_serial = 0
        self.sources = {"pkg/main.py": {}}
        self.editors = {}
        self.resources = {}
        self.project_directories = ["pkg"]
        self.file_search = SimpleNamespace(text=lambda: "")
        self.pending = []

    def mark_file(self, path):
        pass

    def active_path(self):
        return "pkg/main.py"

    def async_call(self, task, ready, failed=None):
        self.pending.append((task, ready))

    def statusBar(self):
        return SimpleNamespace(showMessage=lambda *_: None)

    def drain(self):
        while self.pending:
            task, ready = self.pending.pop(0)
            ready(task())


class SmoothUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls):
        # Release the tree's callback references before another suite starts workers.
        gc.collect()
        cls.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def dispose(self, widget):
        # Destroy the native widget on the GUI thread, even when callbacks form a cycle.
        widget.close()
        widget.deleteLater()
        self.app.sendPostedEvents(widget, QEvent.Type.DeferredDelete)

    def test_console_only_inserts_delta_and_preserves_selection_and_scroll(self):
        view = reader("console", code=True)
        self.addCleanup(self.dispose, view)
        view.resize(340, 160)
        view.show()
        self.app.processEvents()
        text = update_output(view, None, "line\r\n" * 600 + "last")
        scroll = view.verticalScrollBar()
        self.assertEqual(scroll.value(), scroll.maximum())
        cursor = view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.movePosition(QTextCursor.MoveOperation.Left, QTextCursor.MoveMode.KeepAnchor, 4)
        view.setTextCursor(cursor)
        scroll.setValue(120)
        changes = []
        view.document().contentsChange.connect(lambda *change: changes.append(change))
        after = update_output(view, text, text + "🧪\r\n")
        self.assertEqual(changes, [(len(text), 0, 3)])
        self.assertEqual(view.toPlainText(), after)
        self.assertEqual(view.textCursor().selectedText(), "last")
        self.assertEqual(scroll.value(), 120)
        self.assertFalse(view.document().isUndoAvailable())
        update_output(view, after, after)
        self.assertEqual(len(changes), 1)

    def test_console_mixed_channels_and_utf8_replacement(self):
        view = reader("console", code=True)
        self.addCleanup(self.dispose, view)
        before = update_output(view, None, "🧪\n错误输出\nerror")
        self.assertTrue(view.find("error"))
        after = update_output(view, before, "🧪\n中文\n错误输出\nerror #2")
        self.assertEqual(view.toPlainText(), after)
        self.assertEqual(view.textCursor().selectedText(), "error")
        partial = update_output(view, after, "new run\n�")
        update_output(view, partial, "new run\n新")
        self.assertEqual(view.toPlainText(), "new run\n新")

    def test_run_refresh_reuses_existing_nodes_and_restores_expanded_preview_only_children(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pkg = root / "pkg"
        pkg.mkdir()
        (pkg / "main.py").touch()
        (pkg / "old.pyc").touch()
        (pkg / "__pycache__").mkdir()
        (pkg / "__pycache__" / "code.pyc").touch()
        host: Any = _Workspace(root)
        tree = host.files
        self.addCleanup(self.dispose, tree)
        host.populate_tree()
        host.drain()
        for folder in ("pkg/", "pkg/__pycache__/"):
            tree.folders[folder].setExpanded(True)
            host.drain()
        original = tree.nodes["pkg/main.py"]
        tree.setCurrentItem(original)
        resets = []
        tree.model().modelReset.connect(lambda: resets.append(1))
        for name in (None, "output.csv", "first.txt"):
            if name:
                (pkg / name).touch()
            host.refresh_project_files()
            host.drain()
            self.assertIs(tree.currentItem(), original)
            self.assertIs(tree.nodes["pkg/main.py"], original)
            self.assertIn("pkg/old.pyc", tree._extras)
        self.assertIn("pkg/output.csv", tree.nodes)
        (pkg / "output.csv").unlink()
        host.refresh_project_files()
        host.drain()
        self.assertNotIn("pkg/output.csv", tree.nodes)
        self.assertFalse(resets)
        (pkg / "old.pyc").unlink()
        (pkg / "new.pyc").touch()
        (pkg / "newdir").mkdir()
        host.refresh_project_files()
        host.drain()
        self.assertNotIn("pkg/old.pyc", tree._extras)
        self.assertIn("pkg/new.pyc", tree._extras)
        self.assertTrue(tree.folders["pkg/__pycache__/"].isExpanded())
        self.assertIn("pkg/__pycache__/code.pyc", tree._extras)
        self.assertNotIn("pkg/__pycache__/code.pyc", tree.nodes)

    def test_large_document_highlighting_yields_and_propagates_edits_without_touching_text(self):
        source = ("value = max(1, x, 2)\n" * 4200) + "## 试验 🧪 ##\n"
        editor = CodeEditor("large.py", source, {"editable": True})
        self.addCleanup(self.dispose, editor)
        doc = editor.document()
        ink = editor.ink
        assert isinstance(ink, _SlicedInk)

        def settle():
            deadline = time.monotonic() + 8
            while ink.timer.isActive() and time.monotonic() < deadline:
                QTest.qWait(4)
            self.assertFalse(ink.timer.isActive())

        self.app.processEvents()
        self.assertTrue(ink.timer.isActive())
        self.assertEqual(doc.firstBlock().userState(), 0)
        self.assertEqual(doc.lastBlock().userState(), -1)
        editor.insertPlainText('"""')
        settle()
        self.assertEqual(doc.lastBlock().previous().userState(), 2)
        editor.undo()
        settle()
        marker = doc.lastBlock().previous()
        self.assertEqual(marker.userState(), PythonInk.intent_end)
        self.assertEqual(marker.layout().formats()[0].length, marker.length() - 1)
        self.assertEqual(editor.source_text(), source)
        self.assertFalse(doc.isModified())
        self.assertFalse(doc.isUndoAvailable())
