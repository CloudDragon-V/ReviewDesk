"""Pointer interaction in real Qt widgets, with the Windows audio backend silenced."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton, QWidget
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.click_feedback import ClickFeedback
from reviewdesk_desktop.click_sounds import DEFAULT_VOLUME, TONE_NAMES
from reviewdesk_desktop.window import DesktopWindow

LEFT = Qt.MouseButton.LeftButton


class PointerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.play = self.enterContext(patch("reviewdesk_desktop.click_sounds.ClickSounds.play"))
        self.work = Workbench(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.addCleanup(self.work.close)
        self.host = DesktopWindow(self.work)
        self.addCleanup(self.close_window)
        self.host.effects.setChecked(True)
        self.feedback = self.host.feedback
        self.host.show()
        end = time.monotonic() + 12
        while self.host.bridge.callbacks:
            self.app.processEvents()
            time.sleep(.01)
            self.assertLess(time.monotonic(), end)
        self.app.processEvents()

    def close_window(self):
        for dialog in list(self.host.dialogs):
            dialog.reject()
        self.host.bridge.shutdown()
        self.host.close()
        self.app.processEvents()

    def test_feedback_follows_pointer_without_intercepting_or_firing_on_keys(self):
        editor = self.host.new_name
        QTest.mouseClick(editor, LEFT, pos=QPoint(20, 9))
        self.play.assert_called_once_with(0, DEFAULT_VOLUME)
        self.assertEqual(1, len(self.feedback.rings))
        ring = self.feedback.rings[0]
        self.assertTrue(ring.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertLess((ring.geometry().center()-editor.mapTo(self.host, QPoint(20, 9))).manhattanLength(), 3)
        ring.flow.setCurrentTime(120)
        self.assertFalse(ring.grab().isNull())
        QTest.keyClicks(editor, "abcd")
        self.assertEqual("abcd", editor.text())
        self.assertEqual(1, self.play.call_count)
        ring.flow.setCurrentTime(ring.flow.duration())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(self.feedback.rings)

    def test_multiple_rapid_presses_motion_and_mute_are_independent(self):
        for _ in range(12):
            QTest.mouseClick(self.host.new_name, LEFT)
        self.assertEqual(5, len(self.feedback.rings))
        self.assertEqual(12, self.play.call_count)
        self.host.effects.setChecked(False)
        self.assertFalse(self.feedback.rings)
        self.feedback.save(True, True, 5, 18)
        QTest.mouseClick(self.host.new_name, LEFT)
        self.play.assert_called_with(5, 18)
        self.assertFalse(self.feedback.rings)
        self.host.effects.setChecked(True)
        self.feedback.save(True, False, 1, 44)
        self.play.reset_mock()
        QTest.mouseClick(self.host.new_name, LEFT)
        self.assertEqual(1, len(self.feedback.rings))
        self.play.assert_not_called()

    def test_preview_does_not_double_play_and_selection_persists(self):
        self.host.open_feedback()
        dialog = next(iter(self.host.dialogs))
        self.app.processEvents()
        self.assertEqual(-1, self.feedback.tone)
        self.assertEqual(10, len(TONE_NAMES))
        dialog.volume.setValue(24)
        for i in range(10):
            tile = dialog.findChild(QPushButton, f"tone{i}")
            QTest.mouseClick(tile, LEFT)
            self.play.assert_called_with(i, 24)
        self.assertEqual(10, self.play.call_count)
        self.assertIs(self.feedback.rings[-1].parentWidget(), dialog)
        dialog.ripple.setChecked(False)
        dialog.findChild(QPushButton, "feedbackSave").click()
        self.assertEqual(9, self.feedback.tone)
        self.assertFalse(self.feedback.ripple)
        restored = ClickFeedback(self.host)
        self.assertEqual((9, 24, False), (restored.tone, restored.volume, restored.ripple))
        restored.close()
        self.host.open_feedback()
        next(iter(self.host.dialogs)).auto.click()
        next(iter(self.host.dialogs)).reject()
        self.assertEqual(9, self.feedback.tone)

    def test_only_visible_owned_non_secret_left_presses_count(self):
        other = QWidget()
        self.addCleanup(other.close)
        other.show()
        QTest.mouseClick(other, LEFT)
        QTest.mouseClick(self.host.new_name, Qt.MouseButton.RightButton)
        dialog = QDialog(self.host)
        password = QLineEdit(dialog)
        password.setEchoMode(QLineEdit.EchoMode.Password)
        self.host.show_dialog(dialog)
        self.app.processEvents()
        QTest.mouseClick(password, LEFT)
        self.play.assert_not_called()
        self.assertFalse(self.feedback.rings)
        QTest.mouseClick(dialog, LEFT, pos=QPoint(5, 5))
        self.assertEqual(1, self.play.call_count)
        dialog.reject()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(self.feedback.rings)
