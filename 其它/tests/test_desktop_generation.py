"""Native Qt requirement flow against a temporary Workbench and its actual job queue."""

import os
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QWidget,
)
from reviewdesk import generation_workflow
from reviewdesk.intent_precompile import DEMO_FILES, demo_response
from reviewdesk.ollama_client import usage
from reviewdesk.providers import usage_for_model
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.generation import GenerationDialog
from reviewdesk_desktop.memory import MemoryDialog
from reviewdesk_desktop.tasks import TaskBridge


class Host(QMainWindow):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.bridge = TaskBridge(self, work)
        self.model = 'deepseek-flash'
        self.applied = self.continued = None
        self.active = 'controller.py'
        job = work.import_files('原生生成测试', [{'path': p, 'content': c} for p, c in DEMO_FILES.items()],
                                new_project=True)
        self.revision = work.get_revision(self.bridge.job_result(job)['revision_id'])

    def context(self):
        return {'revision_id': self.revision['revision_id'], 'drafts': [], 'active_path': self.active}

    def open_settings(self):
        raise AssertionError('Unexpected settings')

    def append_requirement(self, text, path):
        self.continued = text, path

    def async_call(self, fn, success, failure=None):
        self.bridge.submit(fn, success, failure)

    def job(self, fn, success, failure=None):
        self.bridge.submit(lambda: self.bridge.job_result(fn()), success, failure)

    def generation_applied(self, result, go_run):
        self.applied = result, go_run
        self.revision = self.work.get_revision(result['revision_id'])


class DesktopGenerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        for target in ('reviewdesk.api.DeepSeekClient.complete', 'reviewdesk.openai_api.OpenAIClient.complete',
                       'reviewdesk.ollama_client._request', 'urllib.request.OpenerDirector.open'):
            mock = self.enterContext(patch(target, side_effect=AssertionError('offline only')))
            self.addCleanup(mock.assert_not_called)
        work = Workbench(root / 'data')
        self.addCleanup(work.close)
        self.host = Host(work)
        self.addCleanup(self.host.bridge.shutdown)
        self.host.show()
        self.addCleanup(self.host.close)

    def wait(self, condition):
        end = time.monotonic() + 30
        while not condition():
            if time.monotonic() > end:
                self.fail('Timeout waiting for Qt operation')
            self.app.processEvents()
            time.sleep(.015)

    def dialog(self, mode):
        dialog = GenerationDialog(self.host, mode=mode, guided=True)
        dialog.show()
        self.wait(lambda: dialog.prepared is not None)
        return dialog

    def test_offline_demo_apply_then_continue(self):
        dialog = self.dialog('demo')
        original = self.host.revision['revision_id']
        self.assertIn('show_results', dialog.plan.toPlainText())
        self.assertIn('未发送', dialog.summary.text())
        dialog.generate.click()
        dialog.close()
        self.assertTrue(dialog.isVisible())
        self.wait(lambda: not dialog.busy)
        self.assertEqual(1, dialog.pages.currentIndex(), dialog.status.text())
        self.assertEqual(3, dialog.files.count())
        self.assertTrue(all(w.isReadOnly() for w in (dialog.before, dialog.after, dialog.diff, dialog.checks)))
        self.assertNotEqual(dialog.before.toPlainText(), dialog.after.toPlainText())
        self.assertIn('@@', dialog.diff.toPlainText())
        self.assertIn('新增', dialog.checks.toPlainText())
        dialog.apply_run.click()
        QTest.qWait(20)
        self.assertEqual(original, self.host.revision['revision_id'])
        dialog.findChild(QPushButton, 'generationApplyConfirm').click()
        self.wait(lambda: self.host.applied)
        self.assertTrue(self.host.applied[1])
        self.assertNotEqual(original, self.host.revision['revision_id'])
        memory = MemoryDialog(self.host)
        memory.show()
        self.wait(lambda: memory.memory)
        self.assertEqual(1, memory.list.count())
        memory.continue_button.click()
        self.assertIn('风险', self.host.continued[0])

    def test_unpriced_cloud_request_warns_without_blocking_confirmation(self):
        self.host.work.set_key('offline_mock', False)
        self.enterContext(patch('reviewdesk.generation_workflow.review_estimate_cost', return_value=None))
        receipt = usage_for_model(self.host.model, prompt_tokens=20, completion_tokens=10,
                                  actual=True, estimated_cost_cny='未知')
        complete = self.enterContext(patch('reviewdesk.api.DeepSeekClient.complete',
                                           return_value=(demo_response(DEMO_FILES), receipt)))
        dialog = self.dialog('ai')
        self.assertIsNone(dialog.findChild(QWidget, 'generationCost'))
        self.assertIsNone(dialog.prepared['estimated_cost_usd'])
        self.assertIn('单价未知', dialog.summary.text())
        text = self._confirm_mock_request(dialog, complete)
        self.assertIn('输入 20 / 输出 10 Token', text)
        self.assertIn('单价未知', text)
        self.assertNotIn('¥未知', text)

    def test_explicit_generation_limit_always_wins(self):
        for cost in (Decimal(720), None):
            with self.subTest(cost=cost), patch('reviewdesk.generation_workflow.review_estimate_cost', return_value=cost):
                preview = generation_workflow.preview_generation(
                    self.host.work, **self.host.context(), uncapped=True, max_cost_usd='1')
                self.assertFalse(preview['generation_allowed'])
                with self.assertRaisesRegex(ValueError, '上限'):
                    generation_workflow.start_generation(self.host.work, preview['preview_id'])

    def test_options_revoke_confirmation_and_local_mode_never_reuses_cloud_preview(self):
        dialog = self.dialog('ai')
        before = dialog.prepared['preview_id']
        dialog.generate.click()
        QTest.qWait(10)
        dialog.findChild(QMessageBox).reject()
        item = next(dialog.tree.topLevelItem(i) for i in range(dialog.tree.topLevelItemCount())
                    if dialog.tree.topLevelItem(i).text(0) == 'models.py')
        item.setCheckState(0, Qt.CheckState.Checked)
        dialog.note.setPlainText('保留界面')
        self.assertFalse(dialog.generate.isEnabled())
        dialog.refresh.click()
        self.wait(lambda: not dialog.busy)
        self.assertNotEqual(before, dialog.prepared['preview_id'])
        self.assertIn('保留界面', dialog.notebook.toPlainText())
        self.assertTrue(any(r['manual'] and r['path'] == 'models.py' for r in dialog.prepared['context_map']))
        dialog.mode.setCurrentIndex(dialog.mode.findData('ollama'))
        self.assertFalse(dialog.generate.isEnabled())
        self.assertIsNone(dialog.prepared)
        dialog.close()

    def test_memory_round_trip_and_invalidation(self):
        dialog = self.dialog('demo')
        dialog.findChild(QPushButton, 'generationMemory').click()
        memory = dialog.findChild(MemoryDialog)
        self.wait(lambda: memory.memory)
        memory.requirements.setPlainText('保持兼容 <b>plain</b>')
        memory.conventions.setPlainText('中文输出')
        memory.enabled.setChecked(True)
        memory.save_button.click()
        self.wait(lambda: memory.saved)
        memory.close()
        self.assertFalse(dialog.generate.isEnabled())
        dialog.refresh.click()
        self.wait(lambda: not dialog.busy)
        self.assertIn('保持兼容 <b>plain</b>', dialog.notebook.toPlainText())
        dialog.close()

    def _confirm_mock_request(self, dialog, complete):
        self.assertTrue(dialog.generate.isEnabled(), dialog.status.text())
        dialog.generate.click()
        self.app.processEvents()
        complete.assert_not_called()
        dialog.findChild(QPushButton, 'generationSendConfirm').click()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(1, dialog.pages.currentIndex(), dialog.status.text())
        complete.assert_called_once()
        self.assertIsNone(self.host.applied)
        dialog.close()
        return dialog.receipt.text()

    def test_ollama_requires_discovery_and_confirmation(self):
        model = 'qwen2.5-coder:7b'
        receipt = usage(model, {'prompt_eval_count': 10, 'eval_count': 5})
        models = self.enterContext(patch('reviewdesk_desktop.generation.list_models', return_value={'models': [model]}))
        complete = self.enterContext(patch('reviewdesk.ollama_client.complete',
                                           return_value=(demo_response(DEMO_FILES), receipt)))
        dialog = self.dialog('ai')
        dialog.mode.setCurrentIndex(dialog.mode.findData('ollama'))
        self.assertFalse(dialog.generate.isEnabled())
        models.assert_not_called()
        dialog.discover.click()
        self.wait(lambda: not dialog.busy)
        models.assert_called_once()
        self.assertEqual('ollama', dialog.prepared['provider'])
        text = self._confirm_mock_request(dialog, complete)
        self.assertIn('已发送至本机 Ollama', text)
        self.assertIn('无云端费用', text)

    def test_cloud_confirmation_and_usage(self):
        receipt = usage_for_model(self.host.model, prompt_tokens=20, completion_tokens=10,
                                  actual=True, estimated_cost_cny='0.0001')
        self.host.work.set_key('offline_mock', False)
        self.enterContext(patch('reviewdesk.generation_workflow.review_estimate_cost', return_value=Decimal(720)))
        complete = self.enterContext(patch('reviewdesk.api.DeepSeekClient.complete',
                                           return_value=(demo_response(DEMO_FILES), receipt)))
        dialog = self.dialog('ai')
        self.assertIsNone(dialog.prepared['max_cost_usd'])
        self.assertIn('预计 USD 100', dialog.summary.text())
        text = self._confirm_mock_request(dialog, complete)
        self.assertIn('已发送至云端模型', text)
        self.assertIn('估算 ¥0.0001', text)
