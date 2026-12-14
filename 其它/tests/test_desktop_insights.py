"""Exercise native report and analysis dialogs against an isolated Workbench."""

import json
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
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QWidget
from reviewdesk.models import Usage
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.lab import LabDialog
from reviewdesk_desktop.review import ReviewDialog
from reviewdesk_desktop.tasks import TaskBridge


class Host(QMainWindow):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.bridge = TaskBridge(self, work)
        self.model = 'deepseek-flash'
        self.drafts = []
        self.located = None
        files = {
            'main.py': 'from pkg.helper import twice\nif __name__ == "__main__":\n    print(twice(2))\n',
            'pkg/helper.py': 'def twice(number):\n    return number * 2\n',
            'pkg/bad.py': 'import math\n\ndef unused():\n    return missing\n',
        }
        job = work.import_files('测试项目', [{'path': k, 'content': v} for k, v in files.items()], new_project=True)
        self.revision = work.get_revision(self.bridge.job_result(job)['revision_id'])

    def context(self):
        return {'revision_id': self.revision['revision_id'], 'drafts': self.drafts, 'active_path': 'main.py'}

    def async_call(self, fn, success, failure=None):
        self.bridge.submit(fn, success, failure)

    def job(self, fn, success, failure=None):
        self.bridge.submit(lambda: self.bridge.job_result(fn()), success, failure)

    def locate(self, path, line):
        self.located = path, line


class DesktopInsightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        for target in ('reviewdesk.api.DeepSeekClient.complete', 'reviewdesk.openai_api.OpenAIClient.complete',
                       'reviewdesk.ollama_client._request', 'urllib.request.OpenerDirector.open'):
            blocked = self.enterContext(patch(target, side_effect=AssertionError('offline only')))
            self.addCleanup(blocked.assert_not_called)
        work = Workbench(self.root / 'data')
        self.addCleanup(work.close)
        self.host = Host(work)
        self.addCleanup(self.host.bridge.shutdown)
        self.host.show()
        self.addCleanup(self.host.close)

    def open(self, dialog):
        dialog.show()
        self.addCleanup(dialog.close)
        self.ready(dialog)
        return dialog

    def ready(self, dialog):
        stop = time.monotonic() + 20
        self.app.processEvents()
        while dialog.busy:
            if time.monotonic() > stop:
                self.fail(dialog.status.text())
            time.sleep(.01)
            self.app.processEvents()

    def export(self, dialog, button, target):
        path = self.root / target
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(path), '')):
            button.click()
            self.ready(dialog)
        self.assertTrue(path.exists(), dialog.status.text())
        return path.read_text(encoding='utf-8')

    def test_local_review_triage_history_and_manual(self):
        dialog = self.open(ReviewDialog(self.host))
        dialog.local.click()
        dialog.reject()
        self.assertTrue(dialog.isVisible())
        self.ready(dialog)
        self.assertEqual(1, dialog.history.count(), dialog.status.text())
        self.assertGreater(dialog.findings.model().rowCount(), 0)
        dialog.decision.setCurrentIndex(dialog.decision.findData('accepted'))
        dialog.note.setText('<b>人工确认</b>')
        dialog.save.click()
        self.ready(dialog)
        self.assertEqual('accepted', dialog.findings.selected()['status'])
        data = json.loads(self.export(dialog, dialog.json, 'report.json'))
        self.assertEqual('<b>人工确认</b>', data['findings'][0]['judgment_note'])
        self.assertIn('pkg/bad.py', self.export(dialog, dialog.download, 'report.md'))
        dialog.tabs.setCurrentIndex(1)
        self.ready(dialog)
        dialog.manual_create.click()
        self.ready(dialog)
        self.assertIn('twice', dialog.manual_reader.toPlainText(), dialog.status.text())
        self.assertEqual(dialog.manual_reader.toPlainText(), self.export(dialog, dialog.manual_export, 'manual.md'))
        dialog.close()
        reopened = self.open(ReviewDialog(self.host))
        self.assertEqual('<b>人工确认</b>', reopened.note.text())
        selected = reopened.findings.selected()
        self.host.drafts = [{'path': selected['path']}]
        reopened.locator.click()
        self.assertIsNone(self.host.located)
        self.host.drafts.clear()
        reopened.locator.click()
        self.assertEqual((selected['path'], selected['start_line']), self.host.located)

    def test_review_preserves_confirmation_for_high_and_unknown_prices(self):
        self.host.work.set_key('local-test-only', False)
        for cost, expected in ((Decimal(720), '保守估算 ¥720'), (None, '单价未知')):
            with self.subTest(cost=cost), patch('reviewdesk.service.review_estimate_cost', return_value=cost):
                usage = Usage(actual=True, prompt_tokens=42, completion_tokens=7,
                              estimated_cost_cny='0.01' if cost else '未知')
                dialog = self.open(ReviewDialog(self.host))
                with patch('reviewdesk.api.DeepSeekClient.complete', return_value=({'findings': []}, usage)) as complete:
                    self.assertIsNone(dialog.findChild(QWidget, 'reviewCostLimit'))
                    dialog.preview.click()
                    self.ready(dialog)
                    self.assertIn(expected, dialog.price.text(), dialog.status.text())
                    self.assertIsNone(dialog.pending['max_cost_cny'])
                    complete.assert_not_called()
                    dialog.send.click()
                    self.ready(dialog)
                    complete.assert_called_once()
                    self.assertIn('输入 42 / 输出 7 Token', dialog.summary.text())
                    self.assertIn('估算 ¥0.01' if cost else '单价未知', dialog.summary.text())
                    if cost is None:
                        self.assertIn('单价未知', dialog.details.toPlainText())
                        report = self.export(dialog, dialog.download, 'unpriced.md')
                        self.assertIn('估算费用：未知', report)
                        self.assertIn('模型单价未知', report)
                        self.assertNotIn('¥未知', report)
                    dialog.close()

    def test_preview_never_sends_if_options_change_or_tab_switches(self):
        dialog = self.open(ReviewDialog(self.host))
        with patch.object(self.host.work, 'generate_review') as submit:
            dialog.preview.click()
            self.ready(dialog)
            self.assertIn('twice', dialog.preview_text.toPlainText(), dialog.status.text())
            self.assertTrue(dialog.send.isEnabled())
            dialog.budget.setValue(3500)
            dialog.send.click()
            self.assertIn('重新预览', dialog.status.text())
            dialog.preview.click()
            self.ready(dialog)
            dialog.tabs.setCurrentIndex(1)
            self.ready(dialog)
            self.assertIsNone(dialog.pending)
            self.assertFalse(dialog.send.isEnabled())
            submit.assert_not_called()

    def test_graph_selection_and_offline_search(self):
        with patch('reviewdesk_desktop.lab.list_models', return_value={'models': ['embed:local']}) as models:
            dialog = self.open(LabDialog(self.host))
            self.assertEqual({('根目录', 'pkg'): [1, 1]}, dialog.graph.edges, dialog.status.text())
            dialog.graph.grab()
            point = dialog.graph.boxes['pkg'].center().toPoint()
            QTest.mouseClick(dialog.graph, Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(2, dialog.file_list.count())
            dialog.filter.setText('helper')
            self.assertEqual(['pkg/helper.py'], list(dialog.graph.nodes))
            dialog.tabs.setCurrentIndex(1)
            dialog.query.setText('twice')
            QTest.keyClick(dialog.query, Qt.Key.Key_Return)
            self.ready(dialog)
            self.assertGreater(dialog.hits.model().rowCount(), 0, dialog.status.text())
            models.assert_not_called()
            dialog._models()
            self.ready(dialog)
            models.assert_called_once()
            dialog.models.setCurrentIndex(1)
            self.assertTrue(dialog.disclosure.isVisible())
            self.assertEqual(0, dialog.hits.model().rowCount())

    def test_profile_requires_confirmation_and_only_runs_synthetic_fixture(self):
        dialog = self.open(LabDialog(self.host, tab=2))
        with patch.object(self.host, 'job', wraps=self.host.job) as submit:
            dialog.profile_run.click()
            dialog.stdin.setPlainText('2')
            dialog.confirm_profile.click()
            submit.assert_not_called()
            dialog.profile_run.click()
            dialog.confirm_profile.click()
            self.ready(dialog)
            submit.assert_called_once()
        self.assertIn('twice', [r['name'] for r in dialog.hotspots.model().records], dialog.status.text())
        self.assertTrue(dialog.confirm_profile.isHidden())

    def test_metrics_filter_omits_requirement_text_from_export(self):
        dialog = self.open(LabDialog(self.host, tab=3))
        self.assertEqual([], dialog.metrics['attempts'])
        base = {'time': '2026-01-01', 'stage': 'proposal', 'compiled': True, 'requirements': ['秘密'],
                'tests': {'passed': 2, 'total': 3, 'fixed': 1, 'regressed': 0}}
        dialog.metrics['attempts'] = [dict(base, mode='demo'), dict(base, mode='ai', model='model')]
        dialog.metric_mode.setCurrentIndex(dialog.metric_mode.findData('demo'))
        exported = self.export(dialog, dialog.export_metrics, 'metrics.json')
        self.assertNotIn('秘密', exported)
        self.assertEqual(1, len(json.loads(exported)['attempts']))
        self.assertIn('2/3', dialog.summary.text())
