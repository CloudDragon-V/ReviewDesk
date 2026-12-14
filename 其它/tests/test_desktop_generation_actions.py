"""Exercise the actual Windows desktop handoffs without sending code or incurring fees."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton
from reviewdesk.providers import usage_for_model
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.window import DesktopWindow

REQUEST = '## 创建商品、封面图片和 Excel 并检查 100 条商品 ##\n'
PROGRAM = ('import json\nfrom pathlib import Path\n'
           'Path("output.json").write_text(json.dumps([{"id": i} for i in range(100)]))\nprint("100")\n')
IMAGE = {'width': 160, 'height': 100, 'background': ['#081635', '#5342AD'],
         'shapes': [{'type': 'circle', 'cx': 60, 'cy': 50, 'r': 28, 'fill': '#61ECE7'}]}
RESPONSE = {'summary': '创建示例封面、表格和验收程序。', 'edits': [
    {'action': 'replace', 'path': 'main.py', 'old': REQUEST, 'new': PROGRAM, 'reason': '实现入口'},
    {'action': 'create', 'path': 'items.xlsx', 'old': '', 'new': '[{"sku":"0001","cost":15.5}]', 'reason': '表格'},
    {'action': 'create', 'path': 'cover.png', 'old': '', 'new': json.dumps(IMAGE), 'reason': '封面'}],
    'actions': {'entry': 'main.py', 'checks': [{'path': 'output.json', 'count': 100, 'unique': 'id'}]}}


class GeneratedActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        network = self.enterContext(patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('offline')))
        self.addCleanup(network.assert_not_called)
        self.work = Workbench(root / 'library')
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.host.model = 'deepseek-flash'
        self.host.effects.setChecked(False)
        self.errors = []
        self.host.error = self.errors.append
        self.addCleanup(self.shutdown)
        self.host.show()
        self.wait()

    def shutdown(self):
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.bridge.shutdown()
        self.host.clear_editors()
        self.host.close()
        self.app.processEvents()

    def wait(self, predicate=lambda: True):
        end = time.monotonic() + 26
        while time.monotonic() < end:
            self.app.processEvents()
            self.assertFalse(self.errors)
            if not self.host.busy and not self.host.bridge.callbacks and predicate():
                return
            time.sleep(.012)
        self.fail([d.status.text() for d in self.host.dialogs if hasattr(d, 'status')])

    def load(self, path, text):
        job = self.work.import_files('数据转换', [{'path': path, 'content': text}], new_project=True)
        self.host.load_revision(self.host.bridge.job_result(job)['revision_id'])
        self.wait()

    def click(self, widget, name):
        self.wait(lambda: any(b.isVisible() for b in widget.findChildren(QPushButton, name)))
        next(b for b in widget.findChildren(QPushButton, name) if b.isVisible()).click()

    def test_extract_without_key_then_convert_excel_and_read_saved_sheet(self):
        self.load('items.py', '"""商品数据"""\nitems = [{"name":"笔","sku":"001","price":4.5}]\n')
        self.host.open_generation(mode='extract')
        dialog = next(iter(self.host.dialogs))
        self.wait(lambda: not dialog.busy and dialog.extract.preview.isEnabled())
        self.assertEqual('items.json', dialog.extract.filename.text())
        dialog.extract.preview.click()
        self.wait(lambda: bool(dialog.proposal))
        self.assertIn('001', dialog.after.toPlainText())
        dialog.apply.click()
        self.click(dialog, 'generationApplyConfirm')
        self.wait(lambda: self.host.active_path() == 'items.json')
        self.assertEqual('001', json.loads(self.host.editors['items.json'].source_text())[0]['sku'])
        self.assertIn('items.json', self.host.sources['items.py']['content'])
        self.host.open_conversion()
        other = next(iter(self.host.dialogs))
        other.format.setCurrentIndex(other.format.findData('.xlsx'))
        other.preview()
        self.wait(lambda: other.save.isEnabled())
        other.save.click()
        self.wait(lambda: 'items.xlsx' in self.host.resources and bool(self.host.dialogs))
        from PySide6.QtWidgets import QTableWidget
        table = next(iter(self.host.dialogs)).findChild(QTableWidget, 'excelPreview')
        self.assertEqual('001', table.item(0, 1).text())
        self.assertEqual('4.5', table.item(0, 2).text())

    def test_review_image_and_sheet_approve_write_then_explicitly_execute(self):
        self.load('main.py', REQUEST)
        self.work.set_key('unit-test-key', False)
        self.host.open_generation()
        d = next(iter(self.host.dialogs))
        self.wait(lambda: d.prepared is not None)
        d.output_format.setCurrentIndex(d.output_format.findData('.xlsx'))
        self.assertFalse(d.generate.isEnabled())
        d.refresh.click()
        self.wait(lambda: d.prepared is not None)
        with patch('reviewdesk.api.DeepSeekClient.complete',
                   return_value=(RESPONSE, usage_for_model('deepseek-flash', note='mock'))) as api:
            d.generate.click()
            self.click(d, 'generationSendConfirm')
            self.wait(lambda: bool(d.proposal))
            instructions, data = api.call_args.args[:2]
            self.assertIn('actions', instructions)
            self.assertIn('"reuse":true', instructions)
            self.assertIn('不联网、不重写', instructions)
            self.assertIn('只补缺少的记录', instructions)
            self.assertEqual('.xlsx', json.loads(data)['target_format'])
        self.assertEqual(d.artifact_index, d.review_tabs.currentIndex())
        self.assertIn('100', d.action_details.toPlainText())
        for i, change in enumerate(d.proposal['edits']):
            d.files.setCurrentIndex(i)
            if change['path'] == 'cover.png':
                self.assertEqual(160, d.artifact.original.width())
            elif change['path'] == 'items.xlsx':
                self.assertEqual('0001', d.artifact.table.item(0, 0).text())
        root = self.host.resource_root
        assert root is not None
        self.assertFalse((root / 'cover.png').exists())
        d.apply_run.click()
        self.click(d, 'generationApplyConfirm')
        self.wait(lambda: any(w.objectName() == 'actionDialog' for w in self.host.dialogs))
        action = next(iter(self.host.dialogs))
        self.assertTrue((root / 'cover.png').read_bytes().startswith(b'\x89PNG'))
        self.assertTrue((root / 'items.xlsx').read_bytes().startswith(b'PK'))
        self.assertFalse((root / 'output.json').exists())
        action.reject()
        self.host.open_actions()
        action = next(iter(self.host.dialogs))
        self.assertFalse(self.work.execution().list_runs()['runs'])
        self.click(action, 'actionExecute')
        self.wait(lambda: not action.busy)
        self.assertIn('验收通过', action.status.text(), action.output.toPlainText())
        self.assertEqual(100, len(json.loads((root / 'output.json').read_text())))
