"""Approved desktop runs use real temporary Python programs and simulated package operations."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from reviewdesk import action_checks, bundled_environment, module_manager
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.action_panel import ActionDialog
from reviewdesk_desktop.artifact_preview import describe_actions
from reviewdesk_desktop.window import DesktopWindow

DOWNLOAD: dict = {"checks": [{"path": "items.json", "count": 2, "unique": "id"}],
                  "urls": ["https://example.org/products"]}


class DesktopActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        network = self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline")))
        self.addCleanup(network.assert_not_called)
        self.install = self.enterContext(patch.object(module_manager, "install_package"))
        self.create = self.enterContext(patch.object(module_manager, "create_environment"))
        self.enterContext(patch.object(bundled_environment, "available", return_value=False))
        self.work = Workbench(self.root / "data")
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.host.show()
        self.addCleanup(self.shutdown)
        self.wait()

    def shutdown(self):
        if self.work.execution_active():
            self.work.execution().close()
        self.host.bridge.shutdown()
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.clear_editors()
        self.host.close()
        self.app.processEvents()

    def wait(self, condition=lambda: True):
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.host.busy and not self.host.bridge.callbacks and condition():
                return
            time.sleep(.01)
        self.fail(f"Desktop task timed out: {self.host.statusBar().currentMessage()}")

    def load(self, code="print('done')\n"):
        job = self.work.import_files("运行验收", [{"path": "main.py", "content": code}], new_project=True)
        self.host.load_revision(self.host.bridge.job_result(job)["revision_id"])
        self.wait()

    def dialog(self, **plan):
        checked = action_checks.parse_plan(dict(entry="main.py", **plan), {"main.py"})
        dialog = ActionDialog(self.host, checked)
        self.host.show_dialog(dialog)
        self.wait()
        return dialog

    def test_real_output_count_unique_stderr_and_no_implicit_execution(self):
        self.load("import sys, json\nfrom pathlib import Path\n"
                  "print('100 products')\nprint('sample stderr',file=sys.stderr)\n"
                  "Path('items.json').write_text(json.dumps([{'id':i} for i in range(100)]))\n")
        plan = {"checks": [{"path": "items.json", "count": 100, "unique": "id"}],
                "urls": ["https://example.org/products"]}
        dialog = self.dialog(**plan)
        self.assertIn("https://example.org/products", dialog.details.toPlainText())
        self.assertIn("网络访问不限于", dialog.warning.text())
        self.assertIn("100 条", dialog.details.toPlainText())
        self.assertFalse(self.work.execution().list_runs()["runs"])
        dialog.execute.click()
        dialog.execute.click()
        self.wait(lambda: not dialog.busy)
        self.assertIn("验收通过", dialog.status.text())
        self.assertIn("sample stderr", dialog.output.toPlainText())
        self.assertIn("100 products", dialog.output.toPlainText())
        self.assertIn("items.json", self.host.files.nodes)
        self.assertEqual(1, len(self.work.execution().list_runs()["runs"]))
        self.install.assert_not_called()
        self.create.assert_not_called()

    def test_no_change_fails_check_and_restores_close(self):
        self.load()
        root = self.host.resource_root
        assert root
        (root / "prior.json").write_text('[{"id":1}]')
        dialog = self.dialog(checks=[{"path": "prior.json", "count": 1}])
        self.assertFalse(dialog.reuse.isVisible())
        dialog.execute.click()
        self.wait(lambda: not dialog.busy)
        self.assertIn("失败", dialog.status.text())
        self.assertIn("prior.json", dialog.status.text())
        self.assertTrue(dialog.close_button.isEnabled())
        self.assertIn("prior.json", self.host.resources)

    def test_reuse_after_confirmation_skips_environment_install_and_the_whole_script(self):
        self.load("raise AssertionError('must not run')\n")
        root = self.host.resource_root
        assert root
        target = root / "items.json"
        target.write_text('[{"id":1},{"id":2}]')
        before = action_checks.baseline(root, DOWNLOAD["checks"])
        with patch.object(action_checks, "inspect_local_outputs", wraps=action_checks.inspect_local_outputs) as probe:
            dialog = self.dialog(**DOWNLOAD, packages=["requests"])
            self.assertTrue(dialog.reuse.isVisible() and dialog.reuse.isChecked())
            self.assertIn("整个脚本", describe_actions(dialog.plan))
            probe.assert_not_called()
            dialog.execute.click()
            self.wait(lambda: not dialog.busy)
            probe.assert_called_once()
        self.assertIn("本地数据验收通过", dialog.status.text())
        self.assertIn("未联网", dialog.status.text())
        self.assertIn("id 未重复", dialog.output.toPlainText())
        self.assertEqual(before, action_checks.baseline(root, DOWNLOAD["checks"]))
        self.assertIn("items.json", self.host.resources)
        self.assertFalse(self.work.execution().list_runs()["runs"])
        self.create.assert_not_called()
        self.install.assert_not_called()

    def test_disable_reuse_requires_updated_result_even_if_existing_count_matches(self):
        self.load()
        root = self.host.resource_root
        assert root
        (root / "items.json").write_text('[{"id":1},{"id":2}]')
        dialog = self.dialog(**DOWNLOAD, reuse=False)
        self.assertTrue(dialog.reuse.isVisible())
        self.assertFalse(dialog.reuse.isChecked())
        self.assertIn("默认不复用", describe_actions(dialog.plan))
        dialog.reuse.click()
        self.assertIn("允许复用", dialog.details.toPlainText())
        dialog.reuse.click()
        self.assertIn("新增或更新", dialog.details.toPlainText())
        dialog.execute.click()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(1, len(self.work.execution().list_runs()["runs"]))
        self.assertIn("无法确认", dialog.status.text())

    def test_partial_hit_runs_program_and_verifies_existing_and_new_data(self):
        self.load("from pathlib import Path\nPath('new.csv').write_bytes(b'id\\n1\\n2')\n")
        root = self.host.resource_root
        assert root
        (root / "items.json").write_text('[{"id":1},{"id":2}]')
        checks = [*DOWNLOAD["checks"], {"path": "new.csv", "count": 2, "unique": "id"}]
        dialog = self.dialog(urls=DOWNLOAD["urls"], checks=checks, reuse=True)
        dialog.execute.click()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(1, len(self.work.execution().list_runs()["runs"]))
        self.assertIn("验收通过", dialog.status.text())
        self.assertIn("items.json    复用本地", dialog.output.toPlainText())
        self.assertIn("new.csv", self.host.resources)

    def test_cancellation_while_inspecting_does_not_start_missing_download(self):
        self.load()
        dialog = self.dialog(**DOWNLOAD, packages=["requests"])
        dialog.execute.click()
        dialog.stop_button.click()
        self.wait(lambda: not dialog.busy)
        self.assertIn("已取消", dialog.status.text())
        self.assertFalse(self.work.execution().list_runs()["runs"])
        self.create.assert_not_called()
        self.install.assert_not_called()

    def test_stop_running_script(self):
        self.load("import time\nprint('started')\ntime.sleep(45)\n")
        dialog = self.dialog()
        dialog.execute.click()
        self.wait(lambda: bool(dialog.run_id) and "started" in dialog.output.toPlainText())
        dialog.reject()
        self.assertTrue(dialog.isVisible())
        dialog.stop_button.click()
        self.wait(lambda: not dialog.busy)
        self.assertIn("停止", dialog.status.text())
        self.assertFalse(self.work.execution_active())
        self.assertEqual("cancelled", self.work.execution().list_runs()["runs"][0]["status"])

    def test_project_env_install_order_and_launch(self):
        self.load()
        project = self.host.revision["project_id"]
        target = str(module_manager.project_python(self.work.directory, project))
        self.create.return_value = {"virtual": True, "python": target}
        packages = ["requests==2.32.5", "numpy"]
        with patch.object(self.work.execution(), "start", side_effect=ValueError("模拟启动失败")) as start:
            dialog = self.dialog(packages=packages)
            self.create.assert_not_called()
            self.install.assert_not_called()
            self.assertIn(target, dialog.details.toPlainText())
            dialog.execute.click()
            self.wait(lambda: not dialog.busy)
            self.assertIn("模拟启动失败", dialog.status.text())
            self.assertEqual([c.args[1] for c in self.install.call_args_list], packages)
            self.assertTrue(all(c.args[0] == target and not c.kwargs["allow_shared"]
                                for c in self.install.call_args_list))
            self.assertEqual(target, self.host.run_settings["python_executable"])
            self.assertEqual(target, start.call_args.args[2])
            self.assertTrue(start.call_args.kwargs["desktop"])

    def test_cancel_during_prepare_skips_install_and_run(self):
        self.load()
        target = module_manager.project_python(self.work.directory, self.host.revision["project_id"])
        self.create.return_value = {"virtual": True, "python": str(target)}
        dialog = self.dialog(packages=["requests"])
        dialog.execute.click()
        dialog.stop_button.click()
        self.wait(lambda: not dialog.busy)
        self.install.assert_not_called()
        self.assertFalse(self.work.execution().list_runs()["runs"])
        self.assertIn("取消", dialog.status.text())

    def test_shared_environment_disclosure_and_failed_install_blocks_run(self):
        self.load()
        path = str(self.root / "other" / "python.exe")
        self.host.set_project_python(path)
        self.install.side_effect = ValueError("模拟安装失败")
        dialog = self.dialog(packages=["requests"])
        self.assertIn("共享环境", dialog.warning.text())
        self.assertIn(path, dialog.details.toPlainText())
        dialog.reject()
        self.wait()
        self.install.assert_not_called()
        dialog = self.dialog(packages=["requests"])
        dialog.execute.click()
        self.wait(lambda: not dialog.busy)
        self.install.assert_called_once_with(path, "requests", confirmed=True, allow_shared=True, refresh=False)
        self.assertFalse(self.work.execution().list_runs()["runs"])
        self.assertIn("模拟安装失败", dialog.status.text())

    def test_changed_interpreter_before_confirmation_invalidates_plan(self):
        self.load()
        dialog = self.dialog(packages=["requests"])
        self.host.set_project_python(str(self.root / "changed" / "python.exe"))
        dialog.execute.click()
        self.wait(lambda: not dialog.busy)
        self.create.assert_not_called()
        self.install.assert_not_called()
        self.assertFalse(self.work.execution().list_runs()["runs"])
