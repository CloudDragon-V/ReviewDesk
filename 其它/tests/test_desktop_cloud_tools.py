"""No live services. Exercise native consent, per-tool inputs and receipt identity."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QPushButton
from reviewdesk import cloud_activity
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.window import DesktopWindow

USAGE = {'prompt_tokens': 20, 'completion_tokens': 4, 'actual': True, 'estimated_cost_cny': '0.01'}
MODEL = 'gpt-6.3-astra'


class CloudToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        guard = self.enterContext(patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('offline')))
        self.addCleanup(guard.assert_not_called)
        self.work = Workbench(root)
        self.addCleanup(self.work.close)
        self.work.set_key('unit-test-credential', False, 'openai')
        self.host = DesktopWindow(self.work)
        self.host.show()
        self.addCleanup(self.close_window)
        self.host.open_cloud_tools()
        self.view = next(iter(self.host.dialogs))
        self.wait()

    def wait(self, condition=lambda: True):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            self.app.processEvents()
            if not self.host.bridge.callbacks and not self.view.busy and condition():
                return
            time.sleep(.015)
        self.fail(self.view.status.text())

    def close_window(self):
        self.view.reject()
        self.host.bridge.shutdown()
        self.host.close()
        self.app.processEvents()

    def approve(self):
        button = self.view.findChild(QPushButton, 'cloudConfirm')
        self.assertIsNotNone(button)
        button.click()
        self.wait()

    def receipts(self):
        with self.work.store.connect() as db:
            return [row['usage'] for row in db.execute('SELECT usage FROM usage_receipts')]

    def test_agent_submit_poll_and_reopen_without_automatic_resubmission(self):
        running = {'session_id': 'ags_demo01', 'terminal': False, 'status': 'in_progress', 'turn_status': '',
                       'output_text': '', 'message': '等待', 'model': MODEL, 'usage': None}
        done = dict(running, terminal=True, status='idle', turn_status='completed', output_text='42', usage=USAGE)
        with patch('reviewdesk.hosted_agents.HostedAgents.create', return_value=running) as create, \
             patch('reviewdesk.hosted_agents.HostedAgents.retrieve', return_value=done):
            self.view.prompts['agent'].setPlainText('17+25')
            self.view.findChild(QPushButton, 'agentSubmit').click()
            create.assert_not_called()
            self.approve()
            create.assert_called_once()
            self.assertEqual('ags_demo01', self.view.identifiers['agent'].currentText())
            for _ in range(2):
                self.view.findChild(QPushButton, 'agentStatus').click()
                self.wait()
            self.assertEqual('42', self.view.outputs['agent'].toPlainText())
            self.assertEqual(1, len(self.receipts()))
            self.view.reject()
            self.host.open_cloud_tools()
            self.view = next(iter(self.host.dialogs))
            self.assertEqual('ags_demo01', self.view.identifiers['agent'].currentText())
            create.assert_called_once()

    def test_decide_and_do_not_persist_text_or_send_credential(self):
        d = self.view
        d.tabs.setCurrentIndex(1)
        mock = self.enterContext(patch('reviewdesk.openai_decisions.decide', return_value={
            'model': 'gpt-6-luna', 'type': 'choice', 'choice': 'JSON', 'confidence': .9, 'usage': USAGE,
            'probabilities': [{'value': 'JSON', 'probability': .9}, {'value': 'CSV', 'probability': .1}]}))
        d.prompts['decision'].setPlainText('unit-test-credential')
        d._submit()
        self.assertIn('敏感', d.status.text())
        mock.assert_not_called()
        d.prompts['decision'].setPlainText('sample-for-decisions')
        d.options.setPlainText('JSON\nCSV')
        d._submit()
        mock.assert_not_called()
        self.approve()
        self.assertIn('90.00%', d.outputs['decision'].toPlainText())
        self.assertNotIn('sample-for-decisions', str(self.work.store.list_jobs()))
        self.assertNotIn('unit-test-credential', str(self.receipts()))

    def test_multi_line_batch_submission_results_and_no_duplicate_receipts(self):
        d = self.view
        d.tabs.setCurrentIndex(2)
        d.prompts['batch'].setPlainText('first\nline two\n---\nother')
        params = {'id': 'batch_001', 'total': 2, 'status': 'completed', 'completed': 1, 'failed': 1, 'message': ''}
        replies = [{'custom_id': 'request-1', 'ok': True, 'text': 'done', 'usage': USAGE},
                   {'custom_id': 'request-2', 'ok': False, 'error': 'unavailable', 'usage': {}}]
        with patch('reviewdesk.openai_batch.submit', return_value=params) as submit, \
             patch('reviewdesk.openai_batch.results', return_value=replies):
            d._submit()
            submit.assert_not_called()
            self.approve()
            self.assertEqual(['first\nline two', 'other'], submit.call_args.args[2])
            for _ in range(2):
                d.findChild(QPushButton, 'batchResults').click()
                self.wait()
            self.assertIn('unavailable', d.outputs['batch'].toPlainText())
            self.assertIn('done', d.outputs['batch'].toPlainText())
            self.assertEqual(2, len(self.receipts()))

    def test_unrecognised_operation_never_calls_provider(self):
        with self.assertRaises(ValueError):
            cloud_activity.request(self.work, 'batch', 'other', {})
        with self.assertRaises(ValueError):
            cloud_activity.request(self.work, 'decision', 'cancel', {})

