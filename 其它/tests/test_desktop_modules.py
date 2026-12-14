"""Offline checks for project-owned Python environments and module imports."""

import base64
import hashlib
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton
from reviewdesk import module_manager as modules
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.module_manager import ModuleDialog
from reviewdesk_desktop.window import DesktopWindow


def _wheel(directory: Path) -> Path:
    """Construct a tiny, valid local wheel with no dependencies or build hooks."""
    info = 'reviewdesk_fixture-1.0.dist-info/'
    files = {'desk_synthetic.py': b'ANSWER = 42\n',
             info + 'WHEEL': b'Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
             info + 'METADATA': b'Metadata-Version: 2.1\nName: reviewdesk-fixture\nVersion: 1.0\n'}
    records = []
    for path, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode('ascii')
        records.append(f'{path},sha256={digest},{len(data)}')
    files[info + 'RECORD'] = ('\n'.join(records + [info + 'RECORD,,']) + '\n').encode('ascii')
    wheel = directory / 'reviewdesk_fixture-1.0-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'x') as archive:
        for filename, contents in files.items():
            archive.writestr(filename, contents)
    return wheel


class ModuleTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.work = Workbench(self.directory / 'data')
        self.addCleanup(self.work.close)

    def test_no_shell_options_no_global_writes_no_unapproved_execution(self):
        with patch.object(modules, '_execute', side_effect=AssertionError('no child')) as child:
            for name in ('--user', '-r file', '../local', 'mypkg @ https://example.invalid', 'a & b', 'a=='):
                with self.assertRaises(ValueError):
                    modules.install_package(sys.executable, name, confirmed=True)
            with self.assertRaises(ValueError):
                modules.install_package(sys.executable, 'requests', confirmed=False)
            with self.assertRaises(ValueError):
                modules.install_package(sys.executable, 'requests', confirmed=True)
            with self.assertRaises(ValueError):
                modules.create_environment(self.directory, 'a' * 32, sys.executable, confirmed=False)
            with self.assertRaises(ValueError):
                modules.project_python(self.directory, '../outside')
            child.assert_not_called()

    def test_generated_plan_keeps_each_install_cancellable_without_relisting_packages(self):
        target = modules.project_python(self.directory, 'b' * 32)
        target.parent.mkdir(parents=True)
        target.touch()
        (target.parent.parent / 'pyvenv.cfg').touch()
        with patch.object(modules, '_execute', return_value='') as child:
            for name in ('one', 'two', 'three'):
                modules.install_package(str(target), name, confirmed=True, refresh=False)
        self.assertEqual([op.args[1] for op in child.call_args_list], ['install'] * 3)
        self.assertEqual([op.args[2] for op in child.call_args_list], [['one'], ['two'], ['three']])
        (target.parent.parent / 'pyvenv.cfg').unlink()
        with patch.object(modules, '_execute', side_effect=AssertionError('no child')), self.assertRaises(ValueError):
            modules.install_package(str(target), 'one', confirmed=True, refresh=False)

    def test_valid_import_statement_after_header_and_future(self):
        text = '#!/usr/bin/python\n# coding: utf-8\n"""说明"""\nfrom __future__ import annotations\nprint(1)\n'
        self.assertEqual((4, 'import tools.work as helper\n'), modules.insertion(text, 'tools.work', 'helper'))
        self.assertEqual('folder.tools', modules.module_name('folder/tools.py'))
        self.assertEqual('folder', modules.module_name('folder/__init__.py'))
        for value in ('bad/module', 'class', 'a.b;print(1)', 'pkg\npass', 'a..b'):
            with self.assertRaises(ValueError):
                modules.insertion('', value)
        with self.assertRaises(ValueError):
            modules.insertion('import math\n', 'math')

    @unittest.skipUnless(os.name == 'nt', 'Windows CPython only')
    def test_offline_wheel_in_private_venv_and_local_module(self):
        def result(identifier):
            limit = time.monotonic() + 15
            while time.monotonic() < limit:
                job = self.work.store.get_job(identifier)
                if job['status'] not in ('queued', 'running'):
                    self.assertEqual('succeeded', job['status'], job)
                    return job['result']
                time.sleep(.02)
            self.fail('Job did not finish')

        first = result(self.work.import_files('隔离测试', [{'path': 'main.py', 'content':
            'import desk_synthetic\nimport my_utils\nprint(desk_synthetic.ANSWER + my_utils.VALUE)\n'}],
            new_project=True))
        local = self.directory / 'my_utils.py'
        local.write_text('VALUE = 1\n', encoding='utf-8')
        second = result(self.work.append_files(first['revision_id'], modules.read_modules([str(local)])))
        base = modules.suggest_python()
        self.assertTrue(base)
        wheel = _wheel(self.directory)
        run_child = modules._execute

        def inspect_only(python, action, args, timeout):
            self.assertEqual('info', action, 'Never write to a real system interpreter from this test')
            return run_child(python, action, args, timeout)

        with patch.object(modules, '_execute', inspect_only), self.assertRaisesRegex(ValueError, '系统 Python'):
            modules.install_package(base, wheel=str(wheel), confirmed=True)
        info = modules.create_environment(self.work.directory, first['project_id'], base, confirmed=True)
        self.assertTrue(info['virtual'])
        self.assertTrue(info['pip'])
        self.assertTrue(Path(info['python']).is_relative_to(self.directory))
        after = modules.install_package(info['python'], wheel=str(wheel), confirmed=True)
        self.assertIn(['reviewdesk-fixture', '1.0', 'desk_synthetic'], after['packages'])
        self.assertEqual([], modules.inspect_python(info['python'], include_packages=False)['packages'])
        manager = self.work.execution()
        run = manager.start(second['revision_id'], 'main.py', info['python'])
        limit = time.monotonic() + 15
        while time.monotonic() < limit:
            view = manager.get(run)
            if view['status'] != 'running':
                self.assertEqual('succeeded', view['status'], view)
                self.assertEqual('43', view['stdout'].strip())
                break
            time.sleep(.02)
        else:
            self.fail('Module import timed out')


class ModuleDialogTests(unittest.TestCase):
    """Exercise the actual desktop project and editor with synthetic files."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, condition):
        limit = time.monotonic() + 20
        while time.monotonic() < limit:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail('Desktop project action took too long')

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.work = Workbench(self.directory / 'data')
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.addCleanup(self.host.bridge.shutdown)
        self.addCleanup(self.host.hide)
        self.host.show()
        self.wait(lambda: not self.host.bridge.callbacks)
        job = self.work.import_files('临时模块测试', [{'path': 'main.py', 'content': 'print(1)\n'}], new_project=True)
        record = self.host.bridge.job_result(job)
        self.host.load_revision(record['revision_id'], 'main.py')
        self.wait(lambda: not self.host.busy and self.host.active_path() == 'main.py')

    def dialog(self):
        self.wait(lambda: any(isinstance(d, ModuleDialog) for d in self.host.dialogs))
        return next(d for d in self.host.dialogs if isinstance(d, ModuleDialog))

    def test_local_file_saved_draft_gates_import_and_undo(self):
        local = self.directory / 'local_test.py'
        local.write_text('def answer(): return 42\n', encoding='utf8')
        self.enterContext(patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(local)], '')))
        editor = self.host.editors['main.py']
        editor.insertPlainText('# 草稿一\n')
        expected = editor.source_text()
        original = self.host.revision['revision_id']
        for decision in (QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Save):
            self.host.open_modules()
            view = self.dialog()
            with patch.object(QMessageBox, 'question', return_value=decision) as ask:
                view.findChild(QPushButton, 'moduleAddFiles').click()
                view.findChild(QPushButton, 'moduleAddConfirm').click()
                self.wait(lambda: ask.called)
            if decision == QMessageBox.StandardButton.Cancel:
                self.assertEqual(original, self.host.revision['revision_id'])
                self.assertEqual(expected, editor.source_text())
                self.assertTrue(self.host.drafts())
        view = self.dialog()
        self.assertIn('local_test.py', self.host.sources)
        self.assertEqual('local_test', view.name.text())
        self.assertEqual(expected, self.host.editors['main.py'].source_text())
        view.findChild(QPushButton, 'moduleInsert').click()
        editor = self.host.editors['main.py']
        self.assertEqual('# 草稿一\nimport local_test\nprint(1)\n', editor.source_text())
        self.assertTrue(editor.document().isModified())
        editor.undo()
        self.assertEqual(expected, editor.source_text())
        self.assertEqual('def answer(): return 42\n', local.read_text(encoding='utf8'))

    def test_cancel_install_or_creation_never_launches_python(self):
        with patch.object(modules, '_execute', side_effect=AssertionError('no launch')) as execute:
            self.host.open_modules()
            view = self.dialog()
            view.package.setText('example')
            view.findChild(QPushButton, 'moduleInstall').click()
            prompt = view.findChild(QMessageBox)
            self.assertIsNotNone(prompt)
            prompt.reject()
            self.assertEqual('', self.host.run_settings['python_executable'])
            execute.assert_not_called()
            view.reject()

    def test_search_install_into_selected_interpreter_and_insert(self):
        from reviewdesk import package_index

        self.enterContext(patch.object(package_index, 'update_index', return_value=True))
        details = self.enterContext(patch.object(package_index, 'package_details', return_value={
            'name': 'requests', 'version': '9.1', 'summary': 'HTTP client'}))
        target = self.directory / 'chosen' / 'Scripts' / 'python.exe'
        target.parent.mkdir(parents=True)
        (target.parent.parent / 'pyvenv.cfg').touch()
        target.touch()
        self.host.set_project_python(str(target))
        installed = {'python': str(target), 'virtual': True, 'pip': True, 'version': '3.14',
                     'packages': [['dependency', '1', 'dependency'], ['requests', '9.1', 'requests']]}
        install = self.enterContext(patch.object(modules, 'install_package', return_value=installed))
        self.host.open_modules()
        dialog = self.dialog()
        browser = dialog.browser
        browser.query.setText('requ')
        self.wait(lambda: browser.results.count() >= 2)
        self.assertIsNone(install.call_args)
        item = next(i for i in range(browser.results.count()) if browser.results.item(i).text() == 'requests')
        browser.results.setCurrentRow(item)
        self.wait(lambda: browser.summary.text() == 'HTTP client' and browser.title.text() == 'requests')
        self.assertEqual(details.call_args.args[0], 'requests')
        browser.install.click()
        self.assertIn(str(target), dialog.findChild(QMessageBox).text())
        install.assert_not_called()
        dialog.findChild(QPushButton, 'moduleInstallConfirm').click()
        self.wait(lambda: dialog.name.text() == 'requests')
        install.assert_called_once_with(str(target), 'requests', wheel='', confirmed=True, allow_shared=False)
        self.assertEqual(dialog.pages.currentIndex(), 1)
        self.assertEqual(self.host.run_settings['python_executable'], str(target))
        dialog.findChild(QPushButton, 'moduleInsert').click()
        self.assertIn('import requests', self.host.editors['main.py'].source_text())

    def test_shared_environment_explicit_consent_and_late_search(self):
        from reviewdesk import package_index

        self.enterContext(patch.object(package_index, 'update_index', return_value=False))
        target = self.directory / 'python.exe'
        self.host.set_project_python(str(target))
        self.host.open_modules()
        dialog = self.dialog()
        browser = dialog.browser
        queued = []
        with patch.object(self.host, 'async_call', side_effect=lambda task, done, fail: queued.append(done)):
            browser.query.setText('old_search')
            browser._lookup()
            browser.query.setText('latest==2.0')
            browser._lookup()
            queued[1](['latest'])
            queued[0](['old-search'])
            self.assertEqual(browser.title.text(), 'latest==2.0')
            browser.install.click()
            box = dialog.findChild(QMessageBox)
            self.assertIn('多个项目', box.text())
            box.reject()
            self.assertEqual(len(queued), 2)
            dialog.reject()
