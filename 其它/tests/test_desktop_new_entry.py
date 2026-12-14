"""Exercise the native chooser without writing into a live project."""

import ast
import json
import os
import unittest
from types import SimpleNamespace
from typing import ClassVar

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from reviewdesk_desktop.new_entry import _TYPES, CreateEntryDialog, _entry


class EntryTypesTests(unittest.TestCase):
    def test_all_templates_resolve_and_explicit_extension_wins(self):
        for kind, choice in _TYPES.items():
            with self.subTest(kind=kind):
                name = choice.default or ("tools.ts" if kind == "file" else "sample")
                action, target, content = _entry("src", name, kind)
                self.assertTrue(target.startswith("src/"))
                if action == "source":
                    ast.parse(content)
                if target.endswith((".ipynb", ".json")):
                    self.assertIsInstance(json.loads(content), dict)
        self.assertEqual(_entry("", "README", "md")[1], "README.md")
        self.assertEqual(_entry("", "订单.json", "script"), ("resource", "订单.json", "{}\n"))
        self.assertEqual(_entry("", "文件.PY", "json"), ("source", "文件.PY", ""))
        self.assertEqual(_entry("", "tools/data", "package"), ("source", "tools/data/__init__.py", ""))
        self.assertEqual(_entry("tests", r"assets\samples", "directory"), ("mkdir", "tests/assets/samples", ""))
        self.assertEqual(_entry("", "Dockerfile", "file"), ("resource", "Dockerfile", ""))
        self.assertEqual(_entry("", "test.pyw", "pyw"), ("source", "test.pyw", ""))

    def test_invalid_names_never_submit(self):
        for text in ("", "..", "../escape", r"..\escape", "tool./hello", "D:/other", r"\\server\dir",
                     "/abs", "a//b", "a/", "NUL", "dir/COM1", "test. ", "a/.venv/b", "tools:alt"):
            with self.subTest(text=text):
                for kind in ("python", "file", "directory", "package"):
                    with self.assertRaises(ValueError):
                        _entry("src", text, kind)
        for text in ("a.b", "a/for", "invalid-name", "1"):
            with self.assertRaises(ValueError):
                _entry("", text, "package")
        for text in ("photo.jpg", "book.xlsx", "a.exe", "pyvenv.cfg"):
            with self.assertRaises(ValueError):
                _entry("", text, "python")


class EntryWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, kind="python"):
        class Host(QWidget):
            sources: ClassVar = {"src/TOOLS.py": {}}
            resources: ClassVar = {"src/data.json": {}}
            files = SimpleNamespace(folders={"src/images/"}, _extras={"src/template.py"})

        host = Host()
        self.addCleanup(host.close)
        view = CreateEntryDialog(host, "src/", kind)
        self.addCleanup(view.reject)
        view.show()
        self.app.processEvents()
        return view

    def test_typing_filtering_and_single_submit(self):
        view = self.dialog()
        entries = []
        view.requested.connect(lambda *values: entries.append(values))
        self.assertFalse(view.create_button.isEnabled())
        for text in ("tools", "data.json", "template.py", "data.json/file"):
            view.name.setText(text)
            self.assertFalse(view.create_button.isEnabled())
            self.assertTrue(view.error.text())
        view.name.setText("nested/商品")
        self.assertEqual(view.preview.text(), "src/nested/商品.py")
        view.search.setText("no-match")
        self.assertFalse(view.create_button.isEnabled())
        view.search.setText("JSON")
        self.assertEqual(view.preview.text(), "src/nested/商品.json")
        self.assertTrue(view.create_button.isEnabled())
        QTest.keyClick(view.name, Qt.Key.Key_Return)
        self.assertEqual(entries, [("resource", "src/nested/商品.json", "{}\n")])
        self.assertFalse(view.isVisible())

    def test_directory_and_fixed_names(self):
        view = self.dialog("mkdir")
        entries = []
        view.requested.connect(lambda *values: entries.append(values))
        view.name.setText("images")
        self.assertFalse(view.create_button.isEnabled())
        view.name.setText("a/b")
        view.create_button.click()
        self.assertEqual(entries, [("mkdir", "src/a/b", "")])
        view = self.dialog("requirements")
        self.assertEqual(view.name.text(), "requirements.txt")
        view.search.setText("package")
        self.assertEqual(view.name.text(), "")
        view.name.setText("models")
        self.assertEqual(view.preview.text(), "src/models/__init__.py")
        view.reject()
        self.assertEqual(len(entries), 1)
