"""Offline tests of sidebar scope, confirmation, estimates and editor isolation."""

import json
import os
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QTabWidget,
)
from reviewdesk.editor_chat import prepare_editor_request
from reviewdesk.models import Usage
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.assistant_panel import AssistantPanel
from reviewdesk_desktop.tasks import TaskBridge


class DesktopAssistantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.client = self.enterContext(patch("reviewdesk.api.DeepSeekClient.chat",
            return_value=("<b>说明</b>", Usage(actual=True, prompt_tokens=42, completion_tokens=7,
                                                estimated_cost_cny="0.01"))))
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline")))
        host = self.host = QMainWindow()
        host.work = Workbench(root)
        host.work.set_key("local-test-only", False)
        host.work.set_key("other-provider-secret", False, "openai")
        self.addCleanup(host.work.close)
        bridge = TaskBridge(host, host.work)
        self.addCleanup(bridge.shutdown)
        host.async_call = bridge.submit
        host.revision = {"revision_id": "r1", "project_id": "p1"}
        host.editable = True
        host.tabs = QTabWidget(host)
        host.intents = QListWidget(host)
        host.model = "deepseek-flash"
        host.open_settings = Mock()
        host.open_generation = Mock()
        host.locate = Mock()
        host.insert_intent = Mock(return_value=True)
        self.box = None

        def show_dialog(box):
            self.box = box
            box.open()

        host.show_dialog = show_dialog
        for path in ("main.py", "b.py"):
            editor = QPlainTextEdit()
            editor.setPlainText("print(42)\n# private")
            editor.path = path
            host.tabs.addTab(editor, path)
        self.panel = AssistantPanel(host)
        host.setCentralWidget(self.panel)
        host.resize(300, 590)
        host.show()
        self.app.processEvents()
        self.addCleanup(host.close)

    def wait(self, predicate):
        end = time.monotonic()+8
        while not predicate():
            if time.monotonic() > end:
                self.fail(self.panel.status.text())
            self.app.processEvents()
            time.sleep(.01)

    def test_requirements_and_independent_file_drafts(self):
        p = self.panel
        row = QListWidgetItem("main.py 第 1 行\n打印结果")
        row.setData(Qt.ItemDataRole.UserRole, ("main.py", 1))
        self.host.intents.addItem(row)
        p.sync()
        self.assertIs(p.items.model(), self.host.intents.model())
        self.assertEqual(1, p.items.model().rowCount())
        p.submit.click()
        self.host.open_generation.assert_called_once()
        self.host.insert_intent.assert_not_called()
        p.input.setPlainText("需求一")
        self.host.tabs.setCurrentIndex(1)
        self.assertEqual("", p.input.toPlainText())
        p.input.setPlainText("需求二")
        p.chat_tab.click()
        self.assertEqual("", p.input.toPlainText())
        p.generate_tab.click()
        p.submit.click()
        self.host.insert_intent.assert_called_once_with("需求二")
        self.host.tabs.setCurrentIndex(0)
        self.assertEqual("需求一", p.input.toPlainText())
        self.host.revision["revision_id"] = "r2"
        p.sync()
        self.assertEqual("需求一", p.input.toPlainText())
        self.host.revision["project_id"] = "p2"
        p.sync()
        self.assertFalse(p.input.toPlainText())
        self.host.revision["project_id"] = "p1"
        p.sync()
        self.assertEqual("需求一", p.input.toPlainText())
        self.client.assert_not_called()

    def test_chat_selection_history_and_confirmation(self):
        self.enterContext(patch("reviewdesk.editor_chat.review_estimate_cost", return_value=Decimal(720)))
        p = self.panel
        editor = self.host.tabs.currentWidget()
        initial = editor.toPlainText()
        cursor = editor.textCursor()
        cursor.setPosition(9, cursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        p.chat_tab.click()
        p.selection.click()
        p.input.setPlainText("为什么？ other-provider-secret")
        p.submit.click()
        self.wait(lambda: self.box)
        self.assertIn("本次估算 USD 100", self.box.text())
        self.assertNotIn("上限", self.box.text())
        self.client.assert_not_called()
        self.box.reject()
        self.assertFalse(p.sending)
        self.box = None
        for index in range(2):
            p.submit.click()
            self.wait(lambda: self.box)
            self.assertEqual(index, self.client.call_count)
            self.box.buttons()[0].click()
            self.wait(lambda: not p.sending)
            self.box = None
            self.assertIn("<b>说明</b>", p.transcript.toPlainText())
            self.assertIn("估算 ¥0.01", p.status.text())
            history = self.client.call_args.args[1]
            self.assertEqual(2*index+1, len(history))
            self.assertNotIn("other-provider-secret", str(history))
            self.assertNotIn("private", str(history))
            content = json.loads(history[-1]["content"])["file"]["content"]
            self.assertEqual("print(42)" if not index else "", content)
            p.selection.setChecked(False)
            p.input.setPlainText("追问")
        self.assertEqual(initial, editor.toPlainText())
        p.selection.setChecked(True)
        self.host.revision["revision_id"] = "r2"
        p.sync()
        self.assertFalse(p.selection.isChecked())
        self.assertEqual("追问", p.input.toPlainText())
        self.assertFalse(p.transcript.toPlainText())
        self.host.revision["project_id"] = "p2"
        p.sync()
        self.assertFalse(p.input.toPlainText())
        self.assertFalse(p.transcript.toPlainText())

    def test_ignores_stored_cap_but_refuses_stale_confirmation(self):
        p = self.panel
        p.focus_input(True)
        self.host.work.store.save_preferences({"max_cost_cny": "0.00000001"})
        p.input.setPlainText("解释")
        p.submit.click()
        self.wait(lambda: self.box)
        self.assertIn("本次估算 USD", self.box.text())
        self.host.revision["project_id"] = "p2"
        p.sync()
        self.box.buttons()[0].click()
        self.assertFalse(p.sending)
        self.assertFalse(p.input.toPlainText())
        self.client.assert_not_called()

    def test_unpriced_chat_keeps_real_token_receipt(self):
        self.enterContext(patch("reviewdesk.editor_chat.review_estimate_cost", return_value=None))
        self.client.return_value = ("答复", Usage(actual=True, prompt_tokens=24, completion_tokens=8,
                                              estimated_cost_cny="未知"))
        p = self.panel
        p.focus_input(True)
        p.input.setPlainText("解释")
        p.submit.click()
        self.wait(lambda: self.box)
        self.client.assert_not_called()
        self.assertIn("单价未知", self.box.text())
        self.box.buttons()[0].click()
        self.wait(lambda: not p.sending)
        self.client.assert_called_once()
        self.assertIn("输入 24 / 输出 8 Token", p.status.text())
        self.assertIn("单价未知", p.status.text())
        self.assertNotIn("¥未知", p.status.text())

    def test_explicit_chat_limit_still_applies(self):
        with self.assertRaisesRegex(ValueError, "超过"):
            prepare_editor_request(self.host.work, model=self.host.model, path="main.py", content="",
                                   question="解释", history=[], max_cost_cny="0.000001", uncapped=True)
        self.client.assert_not_called()
