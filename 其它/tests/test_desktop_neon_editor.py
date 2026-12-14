"""Exercise native painting, text integrity and reduced motion on disposable controls."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractAnimation, QPointF, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTabWidget
from reviewdesk_desktop.editor import CodeEditor, PythonInk
from reviewdesk_desktop.generation import _DiffColors
from reviewdesk_desktop.lab import _route
from reviewdesk_desktop.navigation import (
    GLYPHS,
    BrandMark,
    ProjectTree,
    RailButton,
    icon,
)
from reviewdesk_desktop.workspace import DocumentBar


class NeonEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def show(self, widget):
        self.addCleanup(widget.close)
        widget.show()
        self.app.processEvents()
        return widget

    def setUp(self):
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.app.setProperty("neonMotion", True)

    def test_real_requirements_have_gutter_markers_but_quoted_markers_do_not(self):
        text = ('s = """字符串\n## 文本 ##\n\\"""\n## 仍是字符串 ##\n"""\n'
                '##\n# 计算平均值 🧭\n##\n## 显示成绩 ##\nprint("## 忽略 ##")\n')
        editor = self.show(CodeEditor("main.py", text, {"editable": True}))
        editor.ink.rehighlight()
        blocks = [editor.document().findBlockByNumber(i) for i in range(editor.blockCount())]
        marked = [i for i, block in enumerate(blocks)
                  if block.userState() in (PythonInk.intent_open, PythonInk.intent_end)]
        self.assertEqual(marked, [5, 6, 7, 8])
        self.assertEqual(blocks[6].layout().formats()[0].length, blocks[6].length() - 1)
        string_span = blocks[3].layout().formats()[0]
        self.assertEqual(string_span.format.foreground().color().name(), "#9ee2bf")
        editor.setTextCursor(QTextCursor(blocks[6]))
        self.app.processEvents()
        self.assertEqual(editor.active_line, 6)
        selected_line = editor.extraSelections()[0]
        self.assertEqual(selected_line.cursor.blockNumber(), 6)
        self.assertEqual(text, editor.source_text())
        self.assertFalse(editor.document().isModified())

    def test_large_file_scroll_only_paints_the_visible_gutter(self):
        class MeasuredEditor(CodeEditor):
            samples = 0

            def blockBoundingGeometry(self, block):
                self.samples += 1
                return super().blockBoundingGeometry(block)

        editor = self.show(MeasuredEditor("data.py", "x = 1\n" * 12000, {"editable": True}))
        editor.resize(540, 320)
        editor.verticalScrollBar().setValue(9000)
        self.app.processEvents()
        before = editor.firstVisibleBlock().blockNumber()
        self.assertGreater(before, 8000)
        editor.samples = 0
        self.assertFalse(editor.numbers.grab().isNull())
        self.assertGreater(editor.samples, 0)
        self.assertLess(editor.samples, 100)
        margin = editor.margin
        editor.zoomIn(4)
        self.assertGreater(editor.margin, margin)

    def test_diff_foreground_and_background_cover_utf16_text(self):
        view = self.show(QPlainTextEdit())
        highlighter = _DiffColors(view.document())
        view.setPlainText("@@ 第一处 @@\n- old\n+ new 🧭\n normal")
        highlighter.rehighlight()
        for row, expected in enumerate(("#bea8ff", "#ff91b6", "#63f2bc")):
            block = view.document().findBlockByNumber(row)
            span = block.layout().formats()[0]
            self.assertEqual(span.format.foreground().color().name(), expected)
            self.assertEqual(span.length, block.length() - 1)
        self.assertFalse(view.document().lastBlock().layout().formats())

    def test_vector_icons_are_visible_and_hover_respects_motion_switch(self):
        for name in GLYPHS:
            bitmap = icon(name).pixmap(24, 24).toImage()
            self.assertFalse(bitmap.isNull())
            self.assertTrue(any(bitmap.pixelColor(x, y).alpha() for x in range(24) for y in range(24)), name)
        self.app.setProperty("neonMotion", False)
        button = self.show(RailButton("review", "审查"))
        button._hover(1.0)
        self.assertEqual(button.level, 1.0)
        self.assertEqual(button.fade.state(), QAbstractAnimation.State.Stopped)
        self.app.setProperty("neonMotion", True)
        button._hover(0.0)
        self.assertEqual(button.fade.state(), QAbstractAnimation.State.Running)
        QTest.qWait(250)
        self.assertEqual(button.level, 0.0)
        self.assertEqual(button.fade.state(), QAbstractAnimation.State.Stopped)
        button._hover(1.0)
        self.app.setProperty("neonMotion", False)
        button.fade.setCurrentTime(60)
        self.assertEqual(button.fade.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(button.level, 1.0)

    def test_rail_press_checks_and_hide_settle_independently(self):
        mark = self.show(BrandMark(home=True, size=36))
        self.assertEqual(mark.size().toTuple(), (36, 36))
        self.assertFalse(mark.grab().isNull())
        button = self.show(RailButton("folder", "项目"))
        button.setCheckable(True)
        QTest.mousePress(button, Qt.MouseButton.LeftButton)
        button.pressure.setCurrentTime(55)
        self.assertGreater(button.pressure.amount, 0)
        QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
        self.assertTrue(button.isChecked())
        button.chosen.setCurrentTime(110)
        self.assertGreater(button.chosen.amount, 0)
        button.hide()
        self.assertEqual(button.chosen.amount, 1)
        self.assertEqual(button.pressure.amount, 0)
        for animation in (button.chosen, button.fade, button.pressure):
            self.assertEqual(animation.state(), QAbstractAnimation.State.Stopped)

    def test_cursor_motion_and_location_are_visual_only(self):
        source = "value = 2\n" * 200
        editor = self.show(CodeEditor("main.py", source, {"editable": True}))
        numbers = editor.numbers
        numbers.grab()
        start_y = numbers.marker_y
        editor.moveCursor(QTextCursor.MoveOperation.Down)
        self.assertEqual(editor.active_line, 1)
        self.assertEqual(numbers.travel.state(), QAbstractAnimation.State.Running)
        numbers.travel.setCurrentTime(60)
        numbers.grab()
        self.assertGreater(numbers.marker_y, start_y)
        self.assertLess(numbers.marker_y, editor.cursorRect().y())
        editor.setTextCursor(QTextCursor(editor.document().findBlockByNumber(155)))
        editor.centerCursor()
        self.assertEqual(numbers.travel.state(), QAbstractAnimation.State.Stopped)
        numbers.emphasize()
        numbers.pulse.setCurrentTime(230)
        editor.grab()
        self.assertGreater(numbers.strength(), .8)
        self.assertEqual(editor.textCursor().blockNumber(), 155)
        self.assertEqual(editor.source_text(), source)
        self.assertFalse(editor.document().isUndoAvailable())
        self.app.setProperty("neonMotion", False)
        numbers.pulse.setCurrentTime(280)
        self.assertEqual(numbers.pulse.state(), QAbstractAnimation.State.Stopped)
        editor.moveCursor(QTextCursor.MoveOperation.Down)
        self.assertEqual(numbers.travel.state(), QAbstractAnimation.State.Stopped)

    def test_scanned_intent_pulses_once_and_only_on_its_file(self):
        editor = self.show(CodeEditor("demo.py", "##\n# 统计\n##\n", {"editable": True}))
        other = {"path": "other.py", "id": "first", "start_line": 1, "end_line": 3}
        editor.show_intents([other])
        self.assertEqual(editor.numbers.pulse.state(), QAbstractAnimation.State.Stopped)
        items = [other, dict(other, path="demo.py")]
        editor.show_intents(items)
        self.assertEqual(editor.numbers.marked, {0, 1, 2})
        self.assertFalse(editor.numbers.locating)
        editor.numbers.pulse.setCurrentTime(editor.numbers.pulse.duration())
        editor.show_intents(items)
        self.assertEqual(editor.numbers.pulse.state(), QAbstractAnimation.State.Stopped)
        editor.show_intents([*items, {"path": "demo.py", "id": "second", "start_line": 5, "end_line": 5}])
        self.assertEqual(editor.numbers.marked, {4})

    def test_tab_marker_tracks_rapid_switches_and_reordering_without_deferring_focus(self):
        tabs = QTabWidget()
        bar = DocumentBar()
        tabs.setTabBar(bar)
        tabs.setMovable(True)
        tabs.resize(630, 350)
        for title in ("main.py", "input.py", "analysis.py"):
            tabs.addTab(QPlainTextEdit(), title)
        self.show(tabs)
        bar.grab()
        for index in (2, 1, 0, 2):
            tabs.setCurrentIndex(index)
            self.assertEqual(tabs.currentWidget(), tabs.widget(index))
            self.assertEqual(bar.slide.state(), QAbstractAnimation.State.Running)
            bar.slide.setCurrentTime(80)
            bar.grab()
        self.app.setProperty("neonMotion", False)
        bar.slide.setCurrentTime(135)
        self.assertEqual(bar.slide.state(), QAbstractAnimation.State.Stopped)
        bar.moveTab(2, 0)
        tabs.removeTab(0)
        tabs.setCurrentIndex(1)
        bar.grab()
        self.assertEqual(bar.slide.state(), QAbstractAnimation.State.Stopped)
        self.assertAlmostEqual(bar.tabRect(1).center().x(), bar._last.center().x(), delta=1)

    def test_native_tree_keeps_duplicate_leaf_identities_and_disclosure_control(self):
        tree = self.show(ProjectTree())
        tree.populate(["src/data.py", "tests/data.py", "main.py"])
        self.app.processEvents()
        node = tree.nodes["tests/data.py"]
        self.assertEqual(node.data(0, Qt.ItemDataRole.UserRole), "tests/data.py")
        folder = node.parent()
        self.assertTrue(folder.isExpanded())
        point = tree.visualItemRect(folder).center()
        point.setX(tree.indentation() // 2)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertFalse(folder.isExpanded())
        tree.apply_filter("tests/")
        self.assertTrue(folder.isExpanded())
        self.assertTrue(tree.nodes["src/data.py"].isHidden())
        self.assertFalse(tree.grab().isNull())

    def test_long_architecture_arrows_bypass_a_middle_node(self):
        points, unit = _route(QPointF(100, 80), QPointF(500, 80), (200, 160), (140, 70), False)
        self.assertEqual(points.count(), 4)
        self.assertLess(points[1].y(), 80 - 35)
        self.assertEqual(points.last().x(), 500)
        self.assertEqual(unit, QPointF(0, 1))
