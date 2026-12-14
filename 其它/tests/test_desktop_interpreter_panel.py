"""Native interpreter picker, using isolated libraries and no candidate processes or network."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
from reviewdesk import bundled_environment, package_index
from reviewdesk.workbench import Workbench
from reviewdesk_desktop import interpreters
from reviewdesk_desktop.interpreter_panel import InterpreterDialog
from reviewdesk_desktop.module_manager import ModuleDialog
from reviewdesk_desktop.window import DesktopWindow


class InterpreterPanelTests(unittest.TestCase):
    """Use real project changes, settings, confirmation buttons, and async UI delivery."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, condition):
        limit = time.monotonic() + 25
        while time.monotonic() < limit:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail('Timed out waiting for interpreter UI')

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.enterContext(patch.object(package_index, 'update_index', return_value=False))
        self.enterContext(patch.object(bundled_environment, 'available', return_value=True))
        self.bundled = self.enterContext(patch.object(bundled_environment, 'create_bundled'))
        self.create = self.enterContext(patch.object(interpreters, 'create_venv'))
        self.inspect = self.enterContext(patch.object(interpreters, 'probe'))
        self.chosen = str(self.root / 'chosen/Scripts/python.exe')
        self.base = str(self.root / 'external/python.exe')
        self.detect = self.enterContext(patch.object(interpreters, 'discover', return_value=[
            {'path': self.chosen, 'kind': '虚拟环境', 'source': '项目'},
            {'path': self.base, 'kind': '系统 Python', 'source': 'PATH'},
        ]))
        self.info = {'python': self.chosen, 'path': self.chosen, 'kind': '虚拟环境', 'version': '3.14.2',
                     'bits': 64, 'virtual': True, 'pip': True}
        self.inspect.return_value = self.info
        self.work = Workbench(self.root / 'work')
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.addCleanup(self.close_window)
        self.host.show()
        self.wait(lambda: not self.host.bridge.callbacks)
        self.host.ensure_workspace()
        self.runner = self.host.bottom.runner
        self.first = self.project('解释器测试')
        self.load(self.first)

    def close_window(self):
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.bridge.shutdown()
        self.host.close()
        self.app.processEvents()

    def project(self, name):
        job = self.work.import_files(name, [{'path': 'main.py', 'content': 'print(1)\n'}], new_project=True)
        return self.host.bridge.job_result(job)['revision_id']

    def load(self, revision):
        self.host.load_revision(revision, 'main.py')
        self.wait(lambda: not self.host.busy and self.host.revision.get('revision_id') == revision
                  and self.host.active_path() == 'main.py')

    def picker(self, trigger=None):
        (trigger or self.host.python_button).click()
        self.wait(lambda: any(isinstance(d, InterpreterDialog) for d in self.host.dialogs))
        view = next(d for d in self.host.dialogs if isinstance(d, InterpreterDialog))
        self.wait(lambda: not view.busy and view.listing.topLevelItemCount() >= 3)
        return view

    def confirm(self, view, name):
        prompt = next(box for box in view.findChildren(QMessageBox) if box.isVisible())
        prompt.findChild(QPushButton, name).click()
        self.wait(lambda: view not in self.host.dialogs or not view.busy)

    def check_project(self, path):
        self.assertEqual(path, self.host.run_settings['python_executable'])
        self.assertEqual(path, self.runner.config.interpreter.text())
        self.assertTrue(self.host.python_button.isVisible())
        self.assertIn(path or '内置', self.host.python_button.toolTip())
        self.assertEqual(path, self.host.settings.value('python/' + self.host.revision['project_id'], ''))

    def test_check_before_select_switch_projects_and_restore_builtin(self):
        self.check_project('')
        old_scope = self.runner._scope()
        self.runner.trusted.add(old_scope)
        view = self.picker()
        self.detect.assert_called_once()
        view.search.setText('虚拟环境')
        candidate = view.listing.topLevelItem(1)
        self.assertFalse(candidate.isHidden())
        self.assertTrue(view.listing.topLevelItem(0).isHidden())
        view.listing.setCurrentItem(candidate)
        self.assertEqual(self.chosen, view.path.text())
        self.inspect.assert_not_called()
        view.check.click()
        self.confirm(view, 'pythonTrust')
        self.assertIn('3.14.2', view.detail.text())
        self.assertIn('64 位', view.detail.text())
        self.assertIn('pip 可用', view.detail.text())
        self.check_project('')
        self.assertIn(old_scope, self.runner.trusted)
        view.apply.click()
        self.inspect.assert_called_once_with(self.chosen)
        self.assertNotIn(old_scope, self.runner.trusted)
        self.check_project(self.chosen)
        self.assertIn('chosen', self.host.python_button.text())
        self.load(self.project('另一个项目'))
        self.check_project('')
        self.load(self.first)
        self.check_project(self.chosen)
        view = self.picker(self.runner.config.findChild(QPushButton, 'runBrowse'))
        self.assertEqual(self.chosen, view.path.text())
        view.listing.setCurrentItem(view.listing.topLevelItem(0))
        view.apply.click()
        self.check_project('')
        self.inspect.assert_called_once()

    def test_decline_failure_and_stale_result_preserve_selection(self):
        self.host.set_project_python(self.base)
        view = self.picker()
        view.path.setText(self.chosen)
        view.apply.click()
        box = view.findChild(QMessageBox)
        self.assertIn(self.chosen, box.text())
        box.reject()
        self.inspect.assert_not_called()
        self.check_project(self.base)
        self.inspect.side_effect = ValueError('解释器检查失败')
        view.apply.click()
        self.confirm(view, 'pythonTrust')
        self.assertTrue(view.status.text())
        self.assertIsNone(view.verified)
        self.check_project(self.base)
        self.inspect.side_effect = None
        view.check.click()
        self.confirm(view, 'pythonTrust')
        self.host.set_project_python('')
        view.apply.click()
        self.assertIn('未切换', view.status.text())
        self.check_project('')

    def test_create_external_environment_from_package_manager(self):
        self.host.open_modules()
        self.wait(lambda: any(isinstance(d, ModuleDialog) for d in self.host.dialogs))
        packages = next(d for d in self.host.dialogs if isinstance(d, ModuleDialog))
        view = self.picker(packages.findChild(QPushButton, 'moduleChoose'))
        view.tabs.setCurrentIndex(1)
        view.base.setCurrentIndex(view.base.findData(self.base))
        folder = str(Path(self.chosen).parents[1])
        view.folder.setText(folder)
        self.create.return_value = self.info
        view.apply.click()
        self.create.assert_not_called()
        self.assertIn(folder, view.findChild(QMessageBox).text())
        self.confirm(view, 'venvConfirm')
        self.create.assert_called_once_with(self.base, folder)
        self.bundled.assert_not_called()
        self.inspect.assert_not_called()
        self.check_project(self.chosen)
        self.assertEqual(self.chosen, packages.python)
        self.assertEqual(self.chosen, packages.target.text())
        self.assertEqual(self.chosen, packages.browser.destination.toolTip())
        packages.reject()

    def test_bundled_creation_requires_confirmation_and_uses_managed_folder(self):
        view = self.picker()
        view.tabs.setCurrentIndex(1)
        self.assertEqual('', view.base.currentData())
        self.assertTrue(view.folder.isReadOnly())
        self.assertEqual(str(view.managed.parents[1]), view.folder.text())
        path = str(view.managed)
        self.bundled.return_value = {'python': path}
        view.apply.click()
        view.findChild(QMessageBox).reject()
        self.bundled.assert_not_called()
        self.check_project('')
        view.apply.click()
        self.confirm(view, 'venvConfirm')
        self.bundled.assert_called_once_with(self.work.directory, self.host.revision['project_id'], confirmed=True)
        self.create.assert_not_called()
        self.check_project(path)
