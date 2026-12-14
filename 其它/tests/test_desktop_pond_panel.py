"""Desktop integration with an isolated journal, no real music, projects or network."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImageReader
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QPushButton
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.pond_assets import asset
from reviewdesk_desktop.pond_rules import CATALOG
from reviewdesk_desktop.window import DesktopWindow

SAVED = {"records": {"crucian": {"count": 2, "best": 20.3}},
         "biteAt": 1, "lastCatch": {"id": "crucian", "size": 15.1}}


class PondWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.enterContext(patch("reviewdesk_desktop.pond_music._Playback.set_level"))
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.work = Workbench(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.addCleanup(self.work.close)
        self.work.store.fishing_save(0, SAVED)
        self.host = DesktopWindow(self.work)
        self.addCleanup(self.shutdown)
        self.host.show()
        self.host.effects.setChecked(False)
        self.dock = self.host.pond
        self.wait()

    def shutdown(self):
        self.host.bridge.shutdown()
        self.host.close()
        self.app.processEvents()

    def wait(self, check=lambda: True):
        end = time.monotonic()+10
        while time.monotonic() < end:
            self.app.processEvents()
            if not self.host.bridge.callbacks and not self.dock.busy and check():
                return
            time.sleep(.01)
        self.fail(self.dock.message or "Pond timed out")

    def pond(self):
        self.dock.dock.click()
        self.wait()
        self.assertIsNotNone(self.dock.panel)
        return self.dock.panel

    def test_native_assets_and_saved_catch_no_implicit_writes(self):
        for name in ("pond-dawn.png", "held-rod.png", *(f"catalog/{entry['id']}.png" for entry in CATALOG)):
            self.assertTrue(QImageReader(str(asset(name))).canRead(), name)
        self.assertTrue(asset('creek-reverie.wav').is_file())
        self.assertIsNone(self.dock.panel)
        self.assertIn("鱼咬钩了", self.dock.dock.text())
        panel = self.pond()
        self.assertFalse(panel.isModal())
        self.assertEqual("收竿", panel.rod.text())
        self.assertIn("河鲫", panel.last.title.text())
        panel.volume.setValue(10)
        panel.mute.click()
        self.assertEqual(10, self.host.settings.value("pond/volume", type=int))
        self.assertTrue(self.host.settings.value("pond/muted", type=bool))
        QTest.keyClick(panel, Qt.Key.Key_Escape)
        self.assertFalse(panel.isVisible())
        self.assertFalse(panel.scene.timer.isActive())
        self.assertEqual(1, self.work.store.fishing_save()["revision"])

    def test_save_before_feedback_collapse_then_bite_and_single_reel(self):
        panel = self.pond()
        panel.rod.click()
        panel.rod.click()
        self.wait()
        self.assertEqual(2, self.dock.revision)
        self.assertEqual(3, sum(v["count"] for v in self.dock.state["records"].values()))
        panel.rod.click()
        self.wait()
        self.assertEqual("waiting", self.dock.stage)
        self.assertFalse(panel.rod.isEnabled())
        self.assertTrue(self.dock.timer.isActive())
        panel.hide()
        deadline = self.dock.state["biteAt"]
        with patch("reviewdesk_desktop.pond._now", return_value=deadline):
            self.dock.tick()
            self.assertIn("鱼咬钩了", self.dock.dock.text())
            self.assertFalse(self.dock.timer.isActive())
            self.assertIs(panel, self.pond())
            self.assertTrue(panel.rod.isEnabled())
            panel.rod.click()
            self.wait()
        self.assertEqual(4, self.dock.revision)
        self.assertEqual(4, sum(v["count"] for v in self.dock.state["records"].values()))

    def test_stale_action_and_failed_save_reload_without_inventing_a_catch(self):
        panel = self.pond()
        other = self.work.store.fishing_save(1, {**SAVED, "biteAt": None})
        panel.rod.click()
        self.wait()
        self.assertEqual(self.dock.state, other["state"])
        self.assertIn("进度已变化", panel.notice.text())
        with patch.object(self.work.store, "fishing_save", side_effect=OSError("error")):
            panel.rod.click()
            self.wait()
        self.assertEqual("重新读取", panel.rod.text())
        panel.rod.click()
        self.wait()
        self.assertEqual(2, self.dock.revision)
        self.assertEqual(self.dock.state, other["state"])

    def test_gallery_pauses_open_pond_and_blocks_shortcuts_until_escape(self):
        host, dock = self.host, self.dock
        panel = self.pond()
        host.effects.setChecked(True)
        self.assertTrue(panel.music._active and panel.scene.timer.isActive())
        self.assertTrue(any(dock.action in menu.actions() for menu in host.menuBar().findChildren(QMenu)))
        self.assertEqual("Ctrl+Alt+F", dock.action.shortcut().toString())
        gallery = host.findChild(QPushButton, "viewArt")
        back = host.findChild(QPushButton, "leaveArt")
        assert gallery is not None and back is not None
        gallery.click()
        self.assertTrue(host.sky.field.expanded)
        self.assertFalse(dock.action.isVisible() or dock.dock.isVisible() or panel.isVisible())
        self.assertFalse(panel.music._active or panel.scene.timer.isActive())
        QTest.keyClick(back, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier |
                       Qt.KeyboardModifier.AltModifier)
        dock.action.trigger()
        self.assertFalse(panel.isVisible())
        host.showMinimized()
        self.app.processEvents()
        host.showNormal()
        self.app.processEvents()
        self.assertTrue(host.sky.field.expanded)
        self.assertFalse(dock.dock.isVisible() or panel.isVisible())
        QTest.keyClick(back, Qt.Key.Key_Escape)
        self.assertTrue(dock.dock.isVisible() and dock.action.isVisible() and panel.isVisible())
        self.assertTrue(panel.music._active and panel.scene.timer.isActive())
        self.assertEqual(1, self.work.store.fishing_save()["revision"])

    def test_gallery_keeps_folded_pond_hidden_and_displays_due_bite_on_return(self):
        panel = self.pond()
        panel.rod.click()
        self.wait()
        panel.rod.click()
        self.wait()
        self.assertTrue(self.dock.timer.isActive())
        panel.hide()
        self.host.sky.gallery(True)
        with patch("reviewdesk_desktop.pond._now", return_value=self.dock.state["biteAt"]), \
                patch.object(panel, "render_state") as render:
            self.dock.tick()
            self.assertFalse(self.dock.dock.isVisible() or panel.isVisible())
            back = self.host.findChild(QPushButton, "leaveArt")
            assert back is not None
            back.click()
            self.assertTrue(self.dock.dock.isVisible())
            self.assertIn("鱼咬钩了", self.dock.dock.text())
            self.assertFalse(panel.isVisible())
            render.assert_not_called()
        self.assertEqual(3, self.work.store.fishing_save()["revision"])

    def test_leaving_gallery_by_switching_page_restores_journal_filter(self):
        panel = self.pond()
        panel.journal.click()
        panel.book.found.click()
        self.host.sky.gallery(True)
        self.host.ensure_workspace()
        self.host.stack.setCurrentIndex(1)
        self.wait()
        self.assertFalse(self.host.sky.field.expanded)
        self.assertTrue(self.dock.dock.isVisible() and self.dock.action.isVisible())
        self.assertTrue(panel.book.isVisible() and panel.book.found.isChecked())
        self.assertEqual(1, panel.book.grid.count())

    def test_book_filters_reduced_motion_and_minimize(self):
        panel = self.pond()
        self.host.effects.setChecked(True)
        self.assertTrue(panel.scene.timer.isActive())
        panel.journal.click()
        book = panel.book
        self.assertFalse(panel.scene.timer.isActive())
        self.assertEqual(120, book.grid.count())
        book.found.click()
        self.assertEqual(1, book.grid.count())
        self.wait(lambda: not book.slip.icon.pixmap().isNull())
        self.assertIn("20.3", book.slip.title.text())
        self.assertEqual(CATALOG[0]["note"], book.slip.note.text())
        book.findChild(QPushButton, "grade_legendary").click()
        self.assertTrue(book.empty.isVisible())
        book.found.click()
        self.assertEqual(10, book.grid.count())
        self.assertIn("尚未发现", book.slip.title.text())
        panel.bank.click()
        self.dock.minimize(True)
        self.assertFalse(panel.isVisible())
        self.assertFalse(panel.scene.timer.isActive())
        self.dock.minimize(False)
        self.assertTrue(panel.isVisible())
        self.host.effects.setChecked(False)
        self.assertFalse(panel.scene.timer.isActive())
