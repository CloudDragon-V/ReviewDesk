"""Native chart behavior with temporary offline receipts, without a live account."""

import os
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QPlainTextEdit, QWidget
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.preferences import Activity
from reviewdesk_desktop.usage_chart import amount, details

_MON = date(2025, 12, 29)


class ReceiptHost(QWidget):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.requests = []

    def async_call(self, fn, success, failure):
        self.requests.append((fn, success, failure))

    def finish(self, index=0):
        fn, success, _ = self.requests.pop(index)
        success(fn())


class UsagePanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.enterContext(patch('reviewdesk_desktop.usage_panel.current_week', return_value=_MON))
        self.work = Workbench(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.addCleanup(self.work.close)
        self.host = ReceiptHost(self.work)
        self.addCleanup(self.host.close)
        self.addCleanup(self.app.setProperty, 'neonMotion', self.app.property('neonMotion'))
        self.app.setProperty('neonMotion', False)

    def record(self, index, **updates):
        stamp = datetime.combine(_MON + timedelta(days=index), datetime.min.time()).astimezone(UTC)
        usage = {'model': 'deepseek-flash', 'prompt_tokens': 10, 'completion_tokens': 3, 'actual': True,
                 'estimated_cost_cny': '0.000000013', 'recorded_at': stamp.isoformat()}
        ident = self.work.store.create_job('generation')
        self.work.store.record_usage(ident, 'response_received', usage | updates)
        self.work.store.update_job(ident, 'succeeded', 100, '合成任务')

    def open(self):
        self.dialog = Activity(self.host)
        self.dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.dialog.show()
        self.addCleanup(self.dialog.close)
        self.host.finish()
        self.app.processEvents()
        return self.dialog.usage

    def test_week_switch_and_model_filter_preserve_task_history(self):
        self.record(-1)
        self.record(0)
        self.record(6, model='gpt-5', estimated_cost_usd='0.1', estimated_cost_cny='0.72')
        page = self.open()
        self.assertEqual(0, self.dialog.tabs.currentIndex())
        self.assertEqual(7, len(page.chart.days))
        self.assertEqual('2025-12-29', page.chart.days[0]['date'])
        self.assertEqual('2026-01-04', page.chart.days[-1]['date'])
        self.assertFalse(page.next.isEnabled())
        self.assertEqual('2', page.metrics['count'].value.text())
        page.model.setCurrentIndex(page.model.findData('deepseek-flash'))
        self.host.finish()
        self.assertEqual(1, page.report['total']['count'])
        self.assertEqual('0.000000013', page.report['total']['cny'])
        self.assertNotEqual('¥ 0', page.metrics['cny'].value.text())
        page.previous.click()
        self.host.finish()
        self.assertTrue(page.next.isEnabled())
        self.assertEqual(1, page.chart.days[-1]['count'])
        page.next.click()
        self.host.finish()
        self.assertEqual(_MON, page.monday)
        self.dialog.tabs.setCurrentIndex(1)
        self.host.finish()  # Task labels
        self.host.finish()  # Selected task only
        detail = self.dialog.findChild(QPlainTextEdit, 'activityDetail')
        assert detail is not None
        self.assertIn('合成任务', detail.toPlainText())

    def test_history_only_loads_selected_task_and_ignores_out_of_order_details(self):
        for message in ['older', 'newer']:
            job = self.work.store.create_job('generation')
            self.work.store.update_job(job, 'succeeded', 100, message)
        self.dialog = Activity(self.host, history=True)
        self.addCleanup(self.dialog.close)
        self.assertEqual(self.dialog.tabs.currentIndex(), 1)
        self.assertEqual(self.dialog.usage.serial, 0)
        self.assertEqual(len(self.host.requests), 1)
        self.host.finish()
        items = self.dialog.findChild(QListWidget, 'activityRecords')
        self.assertEqual(len(self.host.requests), 1)
        items.setCurrentRow(1)
        self.host.finish(1)
        self.host.finish()
        detail = self.dialog.findChild(QPlainTextEdit, 'activityDetail')
        self.assertIn(self.dialog.records[1]['message'], detail.toPlainText())
        self.dialog.tabs.setCurrentIndex(0)
        self.assertEqual(len(self.host.requests), 1)
        self.host.finish()
        self.assertEqual(self.dialog.usage.report['total']['count'], 0)

    def test_unknown_receipts_never_become_zero_and_hover_keeps_precision(self):
        self.record(0)
        self.record(0, actual=False)
        self.record(1, estimated_cost_cny=None)
        self.record(2, actual=False)
        page = self.open()
        plot = page.chart._plot()
        point = QPointF(plot.left() + plot.width()/14, plot.center().y())
        event = QMouseEvent(QEvent.Type.MouseMove, point, point, Qt.MouseButton.NoButton,
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(page.chart, event)
        self.assertEqual(0, page.chart.active)
        self.assertIn('¥ 0.000000013', page.chart.accessibleDescription())
        self.assertIn('1 次用量未知', page.chart.accessibleDescription())
        self.assertIn('1 次缺少单价', page.notice.text())
        self.assertIsNone(page.chart.values[1])
        self.assertIsNone(page.chart.values[2])
        QTest.keyClick(page.chart, Qt.Key.Key_Right)
        self.assertEqual(1, page.chart.active)
        self.assertIn('未知', page.chart.accessibleDescription())
        self.assertFalse(page.chart.grab().isNull())
        self.assertEqual('未知', amount(None))
        self.assertEqual('0', amount('0.00'))
        self.assertIn('没有云端调用记录', details(page.chart.days[3]))

    def test_empty_week_failure_and_out_of_order_reads(self):
        self.record(-1)
        page = self.open()
        self.assertIn('没有云端调用', page.chart.notice)
        page.previous.click()
        page.today.click()
        self.host.finish(1)
        self.host.finish(0)
        self.assertEqual(_MON.isoformat(), page.report['monday'])
        page.previous.click()
        self.host.requests.pop()[2]('读取失败')
        self.assertEqual('读取失败', page.notice.text())
        self.assertIsNone(page.report)
        self.assertEqual('—', page.metrics['count'].value.text())

    def test_metric_switches_respect_motion_and_stop_when_hidden(self):
        self.record(6)
        page = self.open()
        page.metrics['tokens'].click()
        self.assertEqual('tokens', page.chart.measure)
        self.assertEqual(13, page.chart.values[6])
        self.assertEqual(1, page.chart.progress)
        self.app.setProperty('neonMotion', True)
        page.metrics['count'].click()
        self.assertEqual(1, page.chart.values[6])
        self.assertTrue(page.metrics['count'].isChecked())
        self.assertFalse(page.metrics['tokens'].isChecked())
        self.assertLess(page.chart.progress, 1)
        self.dialog.tabs.setCurrentIndex(1)
        self.assertEqual(1, page.chart.progress)
