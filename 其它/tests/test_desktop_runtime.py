"""Offline native run and acceptance checks with real disposable Python children."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QPushButton
from reviewdesk.intent_precompile import _program
from reviewdesk.models import SourceFile
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.acceptance import AcceptanceDialog
from reviewdesk_desktop.run_config import recommended_entry
from reviewdesk_desktop.tasks import TaskBridge
from reviewdesk_desktop.window import DesktopWindow


class RuntimeHost(QMainWindow):

    def __init__(self, work):
        super().__init__()
        self.work = work
        self.bridge = TaskBridge(self, work)
        self.revision = {}
        self.drafts = []
        self.action = None

    def save(self, code, **modules):
        options = ({'project_id': self.revision['project_id'], 'force_new': True,
                    'expected_revision_id': self.revision['revision_id']} if self.revision else {'new_project': True})
        files = {'main.py': code, **modules}
        sources = [SourceFile(path, content) for path, content in files.items()]
        result = self.work.knowledge.save_revision('临时本地程序', sources, _program(files), **options)
        self.revision = self.work.get_revision(result['revision_id'])

    def context(self):
        return {'revision_id': self.revision['revision_id'], 'drafts': self.drafts, 'active_path': 'main.py'}

    def async_call(self, fn, success, failure=None):
        assert failure is not None
        self.bridge.submit(fn, success, failure)

    def job(self, fn, success, failure=None):
        assert failure is not None
        self.bridge.submit(lambda: self.bridge.job_result(fn()), success, failure)

    def append_requirement(self, text, path):
        self.action = text, path

    def open_generation(self, guided):
        self.action = guided

    def locate(self, path, line):
        self.action = path, line


class DesktopRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Replacing the whole environment loses empty Git configuration values on Windows.
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.work = Workbench(root / 'data')
        self.addCleanup(self.work.close)
        self.host = RuntimeHost(self.work)
        self.addCleanup(self.host.bridge.shutdown)
        self.host.show()
        self.addCleanup(self.host.close)

    def wait(self, test):
        end = time.monotonic() + 10
        while not test():
            if time.monotonic() >= end:
                self.fail(f'Qt task did not settle: {getattr(self, "errors", [])}')
            self.app.processEvents()
            time.sleep(.01)

    def open(self, kind):
        self.dialog = kind(self.host)
        self.dialog.show()
        self.wait(lambda: not self.dialog.busy)
        return self.dialog

    def console(self):
        window = DesktopWindow(self.work)
        self.window = window
        window.effects.setChecked(False)
        self.addCleanup(self.close_console)
        self.errors = []
        window.error = Mock(side_effect=self.errors.append)
        window.show()
        window.ensure_workspace()
        self.dialog = window.bottom.runner
        window.load_revision(self.host.revision['revision_id'])
        self.ready()
        return self.dialog

    def ready(self):
        self.wait(lambda: not self.window.busy and not self.dialog.busy and not self.window.bridge.callbacks)
        self.assertFalse(self.errors)

    def close_console(self):
        self.window.bridge.shutdown()
        self.window.clear_editors()
        self.window.close()
        self.app.processEvents()

    def consent(self, choice=True, trust=False):
        def box():
            return next((box for box in self.dialog.findChildren(QMessageBox) if box.isVisible()), None)

        self.wait(box)
        self.assertEqual(box().defaultButton(), box().button(QMessageBox.StandardButton.No))
        if trust:
            self.assertFalse(box().checkBox().isChecked())
            box().checkBox().setChecked(True)
        box().button(QMessageBox.StandardButton.Yes if choice else QMessageBox.StandardButton.No).click()

    def test_entry_recommendations_use_only_project_scripts_and_unambiguous_guards(self):
        self.assertEqual('main.py', recommended_entry(['__main__.py', 'main.py', 'items.py'], {}))
        self.assertEqual('__main__.py', recommended_entry(['nested/main.py', '__main__.py'], {}))
        self.assertEqual('main.pyw', recommended_entry(['items.py', 'main.pyw'], {}))
        self.assertEqual('__main__.pyw', recommended_entry(['items.py', '__main__.pyw'], {}))
        paths = ['items.py', 'window.pyw']
        entries = [{'path': 'outside.py'}, {'path': 'window.pyw'}]
        self.assertEqual('window.pyw', recommended_entry(paths, {'entry_points': entries}))
        entries.append({'path': 'items.py'})
        self.assertEqual('', recommended_entry(paths, {'entry_points': entries}))

    def test_unique_guard_in_pyw_is_a_runnable_entry(self):
        files = {'items.py': 'COUNT = 100\n', 'launch.pyw': 'if __name__ == "__main__":\n    print(42)\n'}
        sources = [SourceFile(path, content) for path, content in files.items()]
        result = self.work.knowledge.save_revision('窗口入口', sources, _program(files), new_project=True)
        self.host.revision = self.work.get_revision(result['revision_id'])
        view = self.console()
        self.window.select_file('items.py')
        self.ready()
        self.assertEqual('launch.pyw', view.entry_path())
        self.window.open_run()
        self.consent()
        self.ready()
        self.assertEqual('42', view.last_run['stdout'].strip())

    def test_open_helper_runs_main_unless_current_file_is_explicitly_selected(self):
        files = {'items.py': 'def items():\n    return list(range(100))\n'}
        main = 'from items import items\nprint(len(items()))\n'
        self.host.save(main, **files)
        view = self.console()
        self.window.select_file('items.py')
        self.ready()
        self.assertEqual('items.py', self.window.active_path())
        self.assertEqual('main.py', view.entry_path())
        self.assertIn('main.py', view.panel.status.text())
        self.assertEqual(120, view.config.timeout.value())
        self.assertEqual(1800, view.config.timeout.maximum())
        with patch.object(self.window, 'refresh_project_files', create=True) as refresh:
            self.window.open_run()
            self.assertIn('main.py', view.output.toPlainText())
            self.consent(trust=True)
            self.ready()
            refresh.assert_called_once_with()
        self.assertEqual('100', view.last_run['stdout'].strip())
        self.assertEqual('main.py', view.last_run['entry_path'])
        view.configure()
        select = view.config.file
        select.setCurrentIndex(select.findText('当前文件'))
        self.assertEqual('items.py', view.entry_path())
        self.assertIn('items.py', view.panel.status.text())
        self.window.open_run()
        self.ready()
        self.assertEqual('items.py', view.last_run['entry_path'])
        self.assertIn('没有控制台输出', view.output.toPlainText())
        self.assertIn('main.py', view.output.toPlainText())
        self.window.select_file('main.py')
        self.ready()
        self.assertEqual('main.py', view.entry_path())
        select.setCurrentIndex(select.findData('items.py'))
        self.assertEqual('items.py', view.entry_path())
        self.host.save(main + '# next version\n', **files)
        self.window.generation_applied({'revision_id': self.host.revision['revision_id'], 'changed_paths': ['main.py']}, True)
        self.ready()
        self.assertTrue(view.config.isVisible())
        self.assertEqual('items.py', view.entry_path())
        self.assertEqual(2, len(self.work.execution().list_runs()['runs']))

    def test_generation_uses_project_entry_and_waits_for_user(self):
        items = {'items.py': 'def total():\n    return 100\n'}
        self.host.save('pass\n', **items)
        view = self.console()
        self.window.select_file('items.py')
        self.ready()
        self.host.save('from items import total\nprint(total())\n', **items)
        self.window.generation_applied({'revision_id': self.host.revision['revision_id'], 'changed_paths': ['main.py']}, True)
        self.ready()
        self.assertEqual('items.py', self.window.active_path())
        self.assertEqual('main.py', view.config.file.currentData())
        self.assertTrue(view.config.isVisible())
        self.assertFalse(self.work.execution().list_runs()['runs'])

    def test_waiting_for_first_output_and_stop(self):
        self.host.save('import time\ntime.sleep(20)\n')
        view = self.console()
        self.window.open_run()
        self.consent()
        self.wait(lambda: view.stop.isEnabled())
        self.assertIn('等待程序输出', view.output.toPlainText())
        self.assertIn('main.py', view.panel.status.text())
        self.assertTrue(self.work.execution().has_active())
        view.stop.click()
        self.ready()
        self.assertTrue(view.repeat.isEnabled())
        self.assertEqual('cancelled', view.last_run['status'])

    def test_even_trusted_run_asks_before_saving_resource_drafts(self):
        self.host.save('print(1)\n')
        view = self.console()
        view.trusted.add(view._scope())
        context = self.window.context()
        with (patch.object(self.window, 'context', return_value=context),
              patch.object(self.window, 'drafts', return_value=[{'path': 'input.txt', 'content': '100'}]),
              patch.object(self.window, 'save_all') as save):
            self.window.open_run()
            self.consent(False)
            save.assert_not_called()
        self.assertFalse(self.work.execution().list_runs()['runs'])

    def test_drafts_diagnostics_and_ungenerated_requirements_block_launch(self):
        self.host.save('print(5)\n')
        view = self.console()
        editor = self.window.editors['main.py']
        editor.insertPlainText('\nreturn 3\n')
        self.window.open_run()
        self.ready()
        self.assertIn('编译未通过', view.panel.status.text())
        view.diagnostics.itemClicked.emit(view.diagnostics.item(0))
        self.assertEqual(editor.textCursor().blockNumber(), 1)
        editor.selectAll()
        editor.insertPlainText('## 计算总分 ##\n')
        self.window.open_run()
        self.ready()
        self.assertTrue(view.generate.isVisible())
        with patch.object(self.window, 'open_generation') as generate:
            view.generate.click()
            generate.assert_called_once_with(guided=True)
        self.assertFalse(self.work.execution().list_runs()['runs'])
        self.assertEqual(self.host.revision['revision_id'], self.window.revision['revision_id'])

    def test_confirm_cancel_arguments_and_stdout(self):
        self.host.save('import sys\nprint(input(), sys.argv[1])\nprint("<b>文本</b>", file=sys.stderr)\n')
        view = self.console()
        view.configure()
        self.assertTrue(view.config.isVisible())
        view.config.stdin.setPlainText('标准输入')
        view.config.args.setPlainText('参数 1')
        self.window.open_run()
        self.consent(False, trust=True)
        self.assertFalse(self.work.execution().list_runs()['runs'])
        self.assertFalse(view.trusted)
        self.window.open_run()
        self.consent()
        self.ready()
        self.assertIn('已完成', view.panel.status.text())
        self.assertEqual('标准输入 参数 1', view.last_run['stdout'].strip())
        self.assertEqual('<b>文本</b>', view.last_run['stderr'].strip())
        self.assertIn('<b>文本</b>', view.output.toPlainText())
        self.assertIn('解释器', view.output.toolTip())
        self.assertFalse(view.config.isVisible())
        self.assertFalse(view.trusted)

    def test_stop_prevents_unowned_background_execution(self):
        self.host.save('import time\nprint("已启动", flush=True)\ntime.sleep(15)\n')
        view = self.console()
        self.window.open_run()
        self.consent()
        self.wait(lambda: view.stop.isEnabled() and '已启动' in view.output.toPlainText())
        self.assertFalse(self.window.close())
        self.window.go_home()
        self.assertTrue(self.window.revision)
        self.window.open_modules()
        self.assertFalse(self.window.dialogs)
        view.stop.click()
        self.ready()
        self.assertIn('已停止', view.panel.status.text())
        self.assertFalse(self.work.execution().has_active())

    def test_timeout_and_inline_result_published_during_run(self):
        self.host.save('import time\nprint("测试输出", flush=True)\ntime.sleep(10)\n')
        view = self.console()
        panel = self.window.bottom
        self.assertTrue(panel.body.isHidden())
        collapsed = panel.sizeHint().height()
        view.config.timeout.setValue(1)
        self.window.open_run()
        self.consent()
        self.ready()
        self.assertIn('运行超时', panel.status.text())
        self.assertIn('更多运行配置', panel.output.toPlainText())
        self.assertFalse(panel.body.isHidden())
        self.assertTrue(panel.tabs[1].isChecked())
        self.assertEqual(panel.body.height(), panel.sizeHint().height() - collapsed)
        self.assertIn('测试输出', panel.output.toPlainText())
        with patch.object(self.window, 'locate') as locate:
            panel.locate.click()
            locate.assert_called_once_with('main.py', 1)
        panel.toggle.click()
        self.assertTrue(panel.body.isHidden())
        self.host.save('print(0)\n')
        self.window.load_revision(self.host.revision['revision_id'])
        self.ready()
        self.assertFalse(panel.output.toPlainText())

    def test_shortcuts_trust_rerun_revoke_and_generation_never_autostarts(self):
        self.host.save('print(3)\n')
        view = self.console()
        actions = self.window.findChildren(QAction)
        search = next(a for a in actions if a.text() == '查找')
        search.trigger()
        self.assertTrue(self.window.search_bar.isVisible())
        action = next(a for a in actions if a.text() == '运行')
        self.assertEqual(['F5', 'Shift+F10'], [key.toString() for key in action.shortcuts()])
        action.trigger()
        self.consent(trust=True)
        self.ready()
        self.assertTrue(view.revoke_button.isVisible())
        view.repeat.click()
        self.ready()
        self.assertEqual(2, len(self.work.execution().list_runs()['runs']))
        self.host.save('print(4)\n')
        self.window.generation_applied({'revision_id': self.host.revision['revision_id'], 'changed_paths': ['main.py']}, True)
        self.ready()
        self.assertFalse(view.trusted)
        self.assertTrue(view.config.isVisible())
        self.assertEqual(2, len(self.work.execution().list_runs()['runs']))
        action.trigger()
        self.consent(False)
        self.assertEqual(2, len(self.work.execution().list_runs()['runs']))

    def test_single_consent_saves_and_runs_only_exact_draft(self):
        self.host.save('print("initial")\n')
        view = self.console()
        editor = self.window.editors['main.py']
        editor.selectAll()
        editor.insertPlainText('print("draft")\n')
        self.window.open_run()
        self.consent(False)
        self.assertTrue(self.window.drafts())
        self.assertEqual(self.host.revision['revision_id'], self.window.revision['revision_id'])
        self.window.open_run()
        self.consent()
        self.ready()
        self.assertFalse(self.window.drafts())
        self.assertEqual('draft', view.last_run['stdout'].strip())
        self.assertEqual(self.window.revision['revision_id'], view.last_run['revision_id'])
        self.assertEqual(1, len(self.work.execution().list_runs()['runs']))

    def test_change_during_check_prevents_stale_run(self):
        self.host.save('print("first")\n')
        view = self.console()
        self.window.open_run()
        self.window.editors['main.py'].insertPlainText('# edited\n')
        self.ready()
        self.assertIn('已变化', view.output.toPlainText())
        self.assertFalse(self.work.execution().list_runs()['runs'])

    def test_project_python_is_shared_only_by_project_and_inputs_do_not_persist(self):
        self.host.save('print(3)\n')
        view = self.console()
        first = self.host.revision['revision_id']
        path = str(self.work.directory / 'project one' / 'python.exe')
        self.window.set_project_python(path)
        self.assertEqual(path, view.config.interpreter.text())
        view.config.args.setPlainText('temporary-args')
        view.config.stdin.setPlainText('temporary-input')
        self.window.go_home()
        self.ready()
        self.assertEqual('', self.window.run_settings['python_executable'])
        self.host.revision = {}
        self.host.save('print(4)\n')
        self.window.load_revision(self.host.revision['revision_id'])
        self.ready()
        self.assertEqual('', view.config.interpreter.text())
        self.window.load_revision(first)
        self.ready()
        self.assertEqual(path, view.config.interpreter.text())
        self.assertEqual('', view.config.args.toPlainText())
        self.assertEqual('', view.config.stdin.toPlainText())
        self.assertNotIn('temporary-', (self.work.directory / 'desktop.ini').read_text(encoding='utf-8'))

    def test_pycharm_detects_local_binary_and_passes_only_the_directory(self):
        from reviewdesk_desktop.pycharm_link import find_pycharm, open_project
        folder = self.work.directory / 'project & name'
        folder.mkdir()
        executable = self.work.directory / 'Programs/PyCharm 2025.2/bin/pycharm64.exe'
        executable.parent.mkdir(parents=True)
        executable.touch()
        host = Mock()
        host.busy = False
        host.revision = {'source_path': str(folder), 'revision_id': 'only'}
        host.async_call.side_effect = lambda work, ready: ready(work())
        with (patch('os.environ', {**os.environ, 'LOCALAPPDATA': str(self.work.directory), 'ProgramFiles': ''}),
              patch('reviewdesk_desktop.pycharm_link.QProcess.startDetached', return_value=(True, 42)) as start):
            self.assertEqual(executable, find_pycharm())
            open_project(host)
            start.assert_called_once_with(str(executable), [str(folder)], str(executable.parent))

    def test_bottom_panel_limits_findings_and_tasks_to_this_project(self):
        self.host.save('print(1)\n')
        self.host.revision['findings'] = [
            {'severity': 'warning', 'title': '<i>字面代码</i>', 'path': 'main.py', 'start_line': 3}]
        self.console()
        panel = self.window.bottom
        self.window.revision['findings'] = self.host.revision['findings']
        panel.sync()
        panel.tabs[0].click()
        self.assertEqual(1, panel.problems.count())
        issue = panel.problems.item(0)
        self.assertIn('<i>字面代码</i>', issue.text())
        with patch.object(self.window, 'locate') as locate:
            panel.problems.itemClicked.emit(issue)
            locate.assert_called_once_with('main.py', 3)
        rid = self.host.revision['revision_id']
        self.host.bridge.job_result(self.work.submit('edit', lambda _: {'revision_id': rid, 'path': 'main.py'}))
        self.host.bridge.job_result(self.work.submit('edit', lambda _: {'project_id': 'foreign', 'path': 'other.py'}))
        self.host.bridge.job_result(self.work.submit('edit', lambda _: {'path': 'unknown.py'}))
        panel.tabs[2].click()
        self.ready()
        self.assertEqual(1, panel.tasks.count())
        self.assertIn('main.py', panel.tasks.item(0).text())
        panel.tabs[2].click()
        self.assertTrue(panel.body.isHidden())

    def test_traceback_and_repair_draft_does_not_copy_private_errors(self):
        self.host.save('\nraise ValueError("仅留在本地")\n')
        view = self.console()
        self.window.open_run()
        self.consent()
        self.ready()
        self.assertIn('仅留在本地', view.output.toPlainText())
        self.assertTrue(view.panel.locate.isVisible())
        with patch.object(self.window, 'append_requirement') as repair:
            view.repair.click()
            message, path = repair.call_args.args
        self.assertEqual('main.py', path)
        self.assertIn('ValueError', message)
        self.assertIn('第 2 行', message)
        self.assertNotIn('仅留在本地', message)

    def test_extract_confirm_and_compare_same_suite_after_edit(self):
        self.host.save('def grade(score):\n    return "优秀"\n')
        view = self.open(AcceptanceDialog)
        view.prompt.setText('输入 95 返回 优秀；输入 80 返回 良好')
        view.findChild(QPushButton, 'acceptExtract').click()
        self.wait(lambda: not view.busy)
        self.assertEqual(2, view.cases.rowCount())
        self.assertEqual('grade', view.cases.cellWidget(0, 2).text())
        view.confirm.click()
        self.wait(lambda: not view.busy)
        self.assertTrue(view.cases.cellWidget(0, 3).isReadOnly())
        suite = view.current['id']
        view.run.click()
        self.consent(False)
        self.assertFalse(self.work.store.list_jobs())
        view.run.click()
        self.consent()
        self.wait(lambda: not view.busy)
        self.assertIn('通过 1/2', view.status.text())
        self.assertTrue(view.repair.isEnabled())
        view.repair.click()
        self.wait(lambda: self.host.action)
        action = self.host.action
        assert isinstance(action, tuple)
        self.assertIn('良好', action[0])
        self.host.save('def grade(score):\n    return "优秀" if score >= 90 else "良好"\n')
        view = self.open(AcceptanceDialog)
        self.assertEqual(suite, view.current['id'])
        self.assertFalse(view.repair.isEnabled())
        view.run.click()
        self.consent()
        self.wait(lambda: not view.busy)
        self.assertIn('通过 2/2', view.status.text())
        self.assertEqual('新通过', view.results.item(1, 2).text())
        self.assertFalse(view.repair.isEnabled())

    def test_console_multiline_case_and_edit_as_a_new_suite(self):
        self.host.save('print(int(input()) + int(input()))\n')
        view = self.open(AcceptanceDialog)
        view.cases.cellWidget(0, 3).setPlainText('3\n5')
        view.cases.cellWidget(0, 4).setPlainText('8')
        view.confirm.click()
        self.wait(lambda: not view.busy)
        first = view.current['id']
        view.run.click()
        self.consent()
        self.wait(lambda: not view.busy)
        self.assertIn('通过 1/1', view.status.text())
        view.copy.click()
        self.assertFalse(view.cases.cellWidget(0, 4).isReadOnly())
        view.cases.cellWidget(0, 4).setPlainText('9')
        view.confirm.click()
        self.wait(lambda: not view.busy)
        self.assertNotEqual(first, view.current['id'])
        self.assertEqual(0, view.results.rowCount())
        view.selector.setCurrentIndex(2)
        self.assertEqual(first, view.current['id'])
        self.assertIn('通过 1/1', view.status.text())
