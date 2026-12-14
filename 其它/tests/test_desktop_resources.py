"""Desktop project resources and fresh execution in disposable local workspaces."""

import os
import py_compile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QPushButton
from reviewdesk.desktop_runtime import DesktopSources
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.window import DesktopWindow


class DesktopResourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.work = Workbench(self.root / 'library')
        self.addCleanup(self.work.close)
        self.folder = self.root / 'original'
        self.folder.mkdir()
        host = self.host = DesktopWindow(self.work)
        host.effects.setChecked(False)
        host.ensure_workspace()
        self.runner = host.bottom.runner
        self.errors = []
        host.error = Mock(side_effect=self.errors.append)
        self.addCleanup(self.shutdown)
        host.show()
        self.wait()

    def shutdown(self):
        self.host.bridge.shutdown()
        self.host.clear_editors()
        self.host.close()
        self.app.processEvents()

    def wait(self, condition=None):
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            self.app.processEvents()
            self.assertFalse(self.errors)
            if condition and condition():
                return
            if not condition and not self.host.busy and not self.host.bridge.callbacks and not self.runner.busy:
                return
            time.sleep(.012)
        self.fail((self.host.statusBar().currentMessage(), self.runner.output.toPlainText()))

    def copy(self, files):
        names = []
        for name, text in files.items():
            source = self.folder / name
            source.write_text(text, encoding='utf-8')
            names.append(str(source))
        self.host.import_selected(names)
        self.wait()

    def edit(self, path, text):
        self.host.select_file(path)
        self.wait()
        self.assertEqual(path, self.host.active_path())
        editor = self.host.editors[path]
        editor.selectAll()
        editor.insertPlainText(text)
        self.assertTrue(editor.document().isModified())

    def execute(self):
        def consent():
            return next((b for b in self.runner.findChildren(QPushButton, 'runConsentYes') if b.isVisible()), None)
        self.host.open_run()
        self.wait(consent)
        consent().click()
        self.wait()
        record = self.runner.last_run
        assert record is not None, self.runner.output.toPlainText()
        self.assertEqual('succeeded', record['status'], record['stderr'])
        self.assertEqual('main.py', record['entry_path'])
        return record['stdout'].strip()

    def test_mixed_import_save_run_output_reload_and_conflict_protection(self):
        self.copy({'main.py': 'from items import amount\nimport json\nfrom pathlib import Path\n'
                   'n = amount + json.loads(Path("data.json").read_text())["extra"]\n'
                   'Path(__file__).with_name("out.csv").write_text(str(n))\nprint(n)\n',
                   'items.py': 'amount = 1\n', 'data.json': '{"extra": 2}', '.env': 'LOCAL=value'})
        window = self.host
        self.edit('data.json', '{"extra": 10}')
        self.assertEqual({'revision_id': window.revision['revision_id'], 'drafts': [], 'active_path': ''},
                         window.context())
        self.assertIsNone(window.assistant._active()[1])
        self.edit('items.py', 'amount = 90\n')
        self.assertEqual(['items.py'], [d['path'] for d in window.context()['drafts']])
        self.assertEqual('100', self.execute())
        self.assertFalse(window.drafts())
        self.assertIn('out.csv', window.resources)
        self.assertEqual('{"extra": 2}', (self.folder / 'data.json').read_text())
        files = window.resource_root
        assert files is not None
        self.assertEqual('100', (files / 'out.csv').read_text())
        self.assertFalse((files / 'items.py').exists())
        window.select_file('out.csv')
        self.wait()
        self.edit('items.py', 'amount = 91\n')
        self.assertEqual('101', self.execute())
        self.assertEqual('101', window.editors['out.csv'].toPlainText())
        self.edit('out.csv', 'unsaved')
        (files / 'out.csv').write_text('external')
        window.refresh_project_files()
        self.wait()
        self.assertEqual('unsaved', window.editors['out.csv'].toPlainText())
        self.assertEqual('external', (files / 'out.csv').read_text())

    def test_data_only_project_can_gain_notebook_and_script(self):
        self.copy({'notes.md': '文档'})
        self.assertFalse(self.runner.entry_path())
        self.host.file_actions.command("python", "")
        dialog = next(iter(self.host.dialogs))
        dialog.name.setText("data/example.ipynb")
        dialog.create_button.click()
        self.wait()
        self.assertIn('"nbformat":4', self.host.editors['data/example.ipynb'].toPlainText())
        source = self.folder / 'main.py'
        source.write_text('from pathlib import Path\nprint(Path("data/example.ipynb").is_file())')
        self.host.import_selected([str(source)], append=True)
        self.wait()
        self.assertEqual('True', self.execute())

    def test_bound_project_ignores_timestamp_valid_old_bytecode(self):
        helper = self.folder / 'items.py'
        helper.write_text('n = 1\n')
        py_compile.compile(str(helper), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        stat = helper.stat()
        helper.write_text('n = 2\n')
        os.utime(helper, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        (self.folder / 'main.py').write_text('import items\nprint(items.n)')
        job = self.work.import_folder('bound', str(self.folder), allow_empty=True)
        self.host.load_revision(self.host.bridge.job_result(job)['revision_id'])
        self.wait()
        self.assertEqual('2', self.execute())

    def test_copy_never_replaces_an_existing_script(self):
        self.copy({'main.py': 'print(1)'})
        assert self.host.resource_root is not None
        old = self.host.resource_root / 'main.py'
        old.write_bytes(b'local')
        with self.assertRaisesRegex(ValueError, '同名'):
            DesktopSources(self.work.directory, self.host.revision['project_id'], {'main.py': b'new'})
        self.assertEqual(b'local', old.read_bytes())
