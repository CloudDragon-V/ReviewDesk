"""Run the project-tree menu and its real dialogs only on disposable projects."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QPushButton
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.file_manager import DestinationDialog
from reviewdesk_desktop.new_entry import CreateEntryDialog
from reviewdesk_desktop.window import DesktopWindow


class FileManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.work = Workbench(self.root / "library")
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.addCleanup(self.shutdown)
        self.errors = []
        self.enterContext(patch.object(self.host, "error", side_effect=self.errors.append))
        self.host.effects.setChecked(False)
        self.host.show()
        self.host.ensure_workspace()
        self.actions = self.host.file_actions
        self.tree = self.host.files
        self.wait()

    def shutdown(self):
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.bridge.shutdown()
        self.host.clear_editors()
        self.host.prompt.clear()
        self.host.close()
        self.app.processEvents()

    def wait(self, *, expect_error=False):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            self.app.processEvents()
            if not self.host.busy and not self.host.bridge.callbacks:
                self.assertEqual(bool(self.errors), expect_error, self.errors)
                return
            time.sleep(.01)
        self.fail(f"Timed out: {self.host.statusBar().currentMessage()} {self.errors}")

    def project(self):
        sources = [{"path": "main.py", "content": "print(1)\n"}, {"path": "calc.py", "content": "value = 2\n"}]
        self.host.import_job(lambda: self.work.import_files("练习", sources, new_project=True), "main.py")
        self.wait()
        self.assertTrue(self.host.editable)
        self.assertEqual(self.host.active_path(), "main.py")
        return self.host.revision["revision_id"]

    def menu_action(self, path, action):
        menu = self.actions.menu(path)
        self.addCleanup(menu.deleteLater)
        return next(item for item in menu.actions() if item.objectName() == "tree_" + action)

    def command(self, path, action):
        choice = self.menu_action(path, action)
        self.assertTrue(choice.isEnabled(), (path, action))
        choice.trigger()
        self.app.processEvents()
        return next(iter(self.host.dialogs))

    def create(self, parent, kind, name, search=""):
        view = self.command(parent, kind)
        self.assertIsInstance(view, CreateEntryDialog)
        if search:
            view.search.setText(search)
        view.name.setText(name)
        self.assertTrue(view.create_button.isEnabled(), view.error.text())
        chosen = view.preview.text()
        view.create_button.click()
        self.wait()
        return chosen

    def change(self, path, action, name, folder=None):
        view = self.command(path, action)
        self.assertIsInstance(view, DestinationDialog)
        if folder is not None:
            view.folder.setEditText(folder)
        view.name.setText(name)
        self.assertTrue(view.submit.isEnabled(), view.preview.text())
        view.submit.click()
        self.wait()

    def test_detached_nested_entries_and_reopen_empty_directory(self):
        initial = self.project()
        self.create("", "directory", "src/保留空目录")
        self.assertEqual(self.actions.selected(), "src/保留空目录/")
        self.tree.reveal_folder("src/")
        self.host.file_actions.command("package")
        package = next(iter(self.host.dialogs))
        self.assertIsInstance(package, CreateEntryDialog)
        package.name.setText("shopping/models")
        self.assertEqual(package.preview.text(), "src/shopping/models/__init__.py")
        package.create_button.click()
        self.wait()
        self.assertIn("src/shopping/models/__init__.py", self.host.sources)
        self.assertNotEqual(initial, self.host.revision["revision_id"])
        second = self.host.revision["revision_id"]
        path = self.create("src/shopping/models/", "python", "items", "json")
        self.assertEqual(path, "src/shopping/models/items.json")
        self.assertEqual(self.host.active_path(), path)
        assert self.host.resource_root is not None
        self.assertEqual((self.host.resource_root / path).read_text(encoding="utf8"), "{}\n")
        self.assertEqual(self.host.revision["revision_id"], second)
        self.host.go_home()
        self.wait()
        self.host.load_revision(second)
        self.wait()
        self.assertIn("src/保留空目录/", self.tree.folders)
        self.assertIn(path, self.tree.nodes)
        self.assertIn("src/shopping/models/__init__.py", self.tree.nodes)

    def test_source_operations_preserve_draft_and_old_menu_cannot_edit_history(self):
        host = self.host
        first = self.project()
        draft = host.editors["main.py"]
        draft.insertPlainText("# 仍是草稿\n")
        stale = self.menu_action("calc.py", "rename")
        self.change("calc.py", "copy", "calc_copy.py")
        self.change("calc_copy.py", "rename", "other.py")
        self.change("other.py", "move", "other.py", "helpers")
        self.assertEqual(host.active_path(), "helpers/other.py")
        self.assertEqual(host.sources["helpers/other.py"]["content"], "value = 2\n")
        self.assertNotIn("other.py", host.editors)
        self.assertIs(host.editors["main.py"], draft)
        self.assertEqual(host.drafts()[0]["content"], "# 仍是草稿\nprint(1)\n")
        self.assertEqual(host.sources["main.py"]["content"], "print(1)\n")
        self.command("helpers/other.py", "delete").reject()
        self.wait()
        self.assertIn("helpers/other.py", host.sources)
        box = self.command("helpers/other.py", "delete")
        box.findChild(QPushButton, "fileDeleteConfirm").click()
        self.wait()
        self.assertNotIn("helpers/other.py", host.sources)
        self.assertTrue(draft.document().isModified())
        stale.trigger()
        self.assertFalse(host.dialogs)
        host.save_all()
        self.wait()
        self.assertEqual(host.sources["main.py"]["content"], "# 仍是草稿\nprint(1)\n")
        host.switch_revision(host.versions.findData(first))
        self.wait()
        self.assertFalse(host.editable)
        self.assertEqual(set(host.sources), {"main.py", "calc.py"})
        self.assertEqual(host.sources["main.py"]["content"], "print(1)\n")
        for action in ("python", "directory", "package", "move", "rename", "delete"):
            self.assertFalse(self.menu_action("calc.py", action).isEnabled())

    def test_detached_resource_copy_paste_move_and_empty_folder_delete(self):
        self.project()
        host = self.host
        self.create("", "python", "data/price.json")
        self.create("", "directory", "results")
        self.menu_action("data/price.json", "store").trigger()
        paste = self.command("results/", "paste")
        self.assertIsInstance(paste, DestinationDialog)
        self.assertEqual(paste.folder.currentText(), "results")
        paste.submit.click()
        self.wait()
        self.change("results/price.json", "rename", "archive.json")
        self.change("results/archive.json", "move", "archive.json", "data")
        self.assertEqual(host.active_path(), "data/archive.json")
        assert host.resource_root is not None
        self.assertEqual((host.resource_root / "data/archive.json").read_bytes(), b"{}\n")
        self.assertIn("data/price.json", host.resources)
        box = self.command("results/", "delete")
        box.findChild(QPushButton, "fileDeleteConfirm").click()
        self.wait()
        self.assertFalse((host.resource_root / "results").exists())
        self.assertNotIn("results/", self.tree.folders)

    def test_file_created_after_dialog_opens_does_not_get_overwritten(self):
        self.project()
        host = self.host
        assert host.resource_root is not None
        draft = host.editors["main.py"]
        draft.insertPlainText("# local draft\n")
        view = self.command("", "python")
        self.assertIsInstance(view, CreateEntryDialog)
        view.name.setText("prices.json")
        self.assertTrue(view.create_button.isEnabled())
        outside = host.resource_root / "prices.json"
        outside.write_bytes(b'{"external":true}')
        view.create_button.click()
        self.wait(expect_error=True)
        self.assertEqual(outside.read_bytes(), b'{"external":true}')
        self.assertTrue(host.stack.isEnabled())
        self.assertTrue(draft.document().isModified())
        self.assertFalse(host.dialogs)

    @unittest.skipUnless(os.name == "nt", "Linked file moves use Windows directory handles")
    def test_linked_mixed_tree_move_and_cancel_recycle(self):
        folder = self.root / "本地项目"
        folder.mkdir()
        (folder / "main.py").write_text("print(1)\n", encoding="utf8")
        host = self.host
        host.import_job(lambda: self.work.import_folder("本地项目", str(folder)))
        self.wait()
        self.create("", "package", "shop")
        self.create("shop/", "python", "items.json")
        self.create("shop/", "python", "utils")
        self.assertTrue((folder / "shop/__init__.py").is_file())
        self.change("shop/utils.py", "copy", "more.py")
        self.change("shop/more.py", "rename", "helper.py")
        active = host.editors["shop/helper.py"]
        active.selectAll()
        self.change("shop/", "move", "store", "src")
        self.assertEqual(host.active_path(), "src/store/helper.py")
        self.assertIs(host.editors["src/store/helper.py"], active)
        self.assertEqual(host.tabs.tabToolTip(host.tabs.indexOf(active)), "src/store/helper.py")
        self.assertEqual(active.opened["path"], "src/store/helper.py")
        self.assertIn("src/store/items.json", host.editors)
        self.assertFalse((folder / "shop").exists())
        for name in ("items.json", "utils.py", "helper.py", "__init__.py"):
            path = "src/store/" + name
            self.assertIn(path, self.tree.nodes)
            self.assertTrue((folder / path).is_file())
        self.command("src/store/helper.py", "delete").reject()
        self.wait()
        self.assertTrue((folder / "src/store/helper.py").exists())
        self.assertIn("src/store/helper.py", host.sources)
        self.assertFalse(host.drafts())
        host.select_file("src/store/helper.py")
        active.insertPlainText("x = 1\n")
        host.save_all()
        self.wait()
        self.assertEqual((folder / "src/store/helper.py").read_text("utf8"), "x = 1\n")
