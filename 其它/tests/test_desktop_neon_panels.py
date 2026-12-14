"""Exercise only local Qt panels and the shared motion switch."""

import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractAnimation, Qt
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QMainWindow,
    QPlainTextEdit,
    QTabWidget,
)
from reviewdesk_desktop.assistant_panel import AssistantPanel
from reviewdesk_desktop.bottom_panel import BottomPanel


class NeonPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.app.setProperty("neonMotion", True)
        host = self.host = QMainWindow()
        self.addCleanup(host.close)
        host.revision = {"revision_id": "r1", "project_id": "p1", "sources": [{"path": "main.py"}]}
        host.editable = True
        host.run_settings = {"python_executable": ""}
        host.model = "deepseek-flash"
        host.load_project_python = Mock()
        host.work = Mock()
        host.work.execution.return_value.runtime_info.return_value = {
            "max_timeout_seconds": 300, "compile_python_version": "3.14"}
        host.async_call = Mock()
        host.open_settings = Mock()
        host.locate = Mock()
        host.tabs = QTabWidget(host)
        host.intents = QListWidget(host)
        editor = QPlainTextEdit("print(42)")
        editor.path = "main.py"
        host.tabs.addTab(editor, editor.path)

    def display(self, widget, width, height):
        self.host.setCentralWidget(widget)
        self.host.resize(width, height)
        self.host.show()
        self.app.processEvents()

    def test_sidebar_interrupt_and_instant_mode(self):
        panel = AssistantPanel(self.host)
        self.display(panel, 248, 415)
        panel.input.setPlainText("需求草稿")
        panel.chat_tab.click()
        strip = panel.modes
        self.assertEqual(strip.slide.state(), QAbstractAnimation.State.Running)
        strip.slide.setCurrentTime(60)
        self.assertGreater(strip.progress, .3)
        self.assertLess(strip.progress, 1)
        interrupted = strip._rect()
        panel.generate_tab.click()
        self.assertEqual(strip.start, interrupted)
        self.assertEqual("需求草稿", panel.input.toPlainText())
        self.app.setProperty("neonMotion", False)
        panel.chat_tab.click()
        self.assertEqual(strip.slide.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(strip.progress, 1)
        self.assertEqual(strip._rect().toRect(), panel.chat_tab.geometry())
        self.assertTrue(panel.input.isVisible())
        self.assertFalse(panel.steps.isVisible())
        self.assertFalse(panel.chat_tab.icon().isNull())

    def test_bottom_tab_animation_does_not_resize_output(self):
        panel = BottomPanel(self.host)
        self.display(panel, 720, 200)
        height = panel.sizeHint().height()
        panel.tabs[0].click()
        expanded = panel.sizeHint().height()
        self.assertEqual(expanded - height, panel.body.maximumHeight())
        panel.tabs[1].click()
        panel.runner._render({"project_id": "p1", "revision_id": "r1", "entry_path": "main.py",
                              "message": "程序已正常退出。", "stdout": "<b>42</b>", "stderr": "",
                              "cwd": "project", "interpreter": "python", "exit_code": 0,
                              "elapsed_seconds": .15, "status": "succeeded"})
        self.assertIn("已完成", panel.status.text())
        self.assertIn("<b>42</b>", panel.output.toPlainText())
        self.assertTrue(panel.locate.isVisible())
        panel.strip.slide.setCurrentTime(panel.strip.slide.duration())
        self.assertEqual(panel.strip.slide.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(panel.sizeHint().height(), expanded)
        self.app.setProperty("neonMotion", False)
        panel.tabs[0].click()
        self.assertIs(panel.strip.target, panel.tabs[0])
        self.assertEqual(panel.strip.slide.state(), QAbstractAnimation.State.Stopped)
        panel.toggle.click()
        self.assertTrue(panel.body.isHidden())
        self.assertEqual(panel.sizeHint().height(), height)

    def test_previous_project_task_callback_cannot_replace_current_status(self):
        panel = BottomPanel(self.host)
        self.display(panel, 720, 200)
        panel.tabs[2].click()
        ready = self.host.async_call.call_args.args[1]
        self.host.revision = {"project_id": "p2", "revision_id": "r2"}
        panel.sync()
        ready([("旧记录", "main.py", "succeeded")])
        self.assertFalse(panel.tasks.count())
        self.assertTrue(panel.body.isHidden())
        self.assertNotIn("旧记录", panel.status.text())

    def test_focus_light_is_two_pixels_and_leaves_input_interactive(self):
        panel = AssistantPanel(self.host)
        self.display(panel, 300, 570)
        panel.focus_input(True)
        self.app.processEvents()
        light = panel.light
        self.assertTrue(light.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(2, light.height())
        self.assertEqual(panel.composer.width()-24, light.width())
        self.assertEqual(QAbstractAnimation.State.Running, light.flow.state())
        self.assertTrue(light.reverse)
        panel.input.insertPlainText("这句代码有什么作用？")
        light.flow.setCurrentTime(170)
        panel.grab()
        self.assertEqual("这句代码有什么作用？", panel.input.toPlainText())
        panel.focus_input(False)
        self.assertFalse(light.reverse)
        self.app.setProperty("neonMotion", False)
        light.flow.setCurrentTime(90)
        self.assertTrue(light.isHidden())
        self.assertEqual(QAbstractAnimation.State.Stopped, light.flow.state())

    def test_switching_tasks_reverses_edge_light_and_drops_it_on_collapse(self):
        panel = BottomPanel(self.host)
        self.display(panel, 720, 220)
        panel.tabs[2].click()
        self.app.processEvents()
        self.assertEqual(panel.body.width(), panel.light.width())
        self.assertFalse(panel.light.reverse)
        panel.light.flow.setCurrentTime(120)
        panel.tabs[1].click()
        self.assertTrue(panel.light.reverse)
        panel.toggle.click()
        self.assertEqual(QAbstractAnimation.State.Stopped, panel.light.flow.state())
        self.assertTrue(panel.light.isHidden())
        self.app.setProperty("neonMotion", False)
        panel.tabs[2].click()
        self.assertTrue(panel.tasks.isVisible())
        self.assertTrue(panel.light.isHidden())
