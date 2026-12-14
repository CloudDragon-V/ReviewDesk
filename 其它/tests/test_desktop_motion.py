"""Transition safety and bounded work in isolated Qt windows."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractAnimation, Qt
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QToolButton, QWidget
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.generation import _show_edits
from reviewdesk_desktop.motion import ActivityLight, MotionStack, motion_enabled
from reviewdesk_desktop.skyline import NeonSky
from reviewdesk_desktop.window import DesktopWindow


class DesktopMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.app.setProperty("neonMotion", True)

    def test_reveal_keeps_active_pane_interactive_and_drops_old_pixels(self):
        stack = MotionStack()
        self.addCleanup(stack.close)
        for color in ("#130031", "#00bb44"):
            child = QWidget()
            child.setStyleSheet(f"background:{color}")
            stack.addWidget(child)
        stack.resize(620, 305)
        stack.show()
        self.app.processEvents()
        stack.setCurrentIndex(1)
        overlay = stack.overlay
        self.assertEqual(1, stack.currentIndex())
        self.assertTrue(overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertTrue(overlay.isVisible())
        overlay.timeline.setCurrentTime(170)
        mid = stack.grab().toImage()
        self.assertEqual(mid.pixelColor(10, 30).name(), "#00bb44")
        self.assertEqual(mid.pixelColor(mid.width()-10, 30).name(), "#130031")
        stack.setCurrentIndex(0)
        overlay.timeline.setCurrentTime(170)
        self.assertTrue(overlay.isVisible())
        self.assertFalse(overlay.forward)
        self.assertEqual(0, stack.currentIndex())
        stack.resize(625, 308)
        self.app.processEvents()
        self.assertTrue(overlay.frame.isNull())
        self.assertTrue(overlay.isHidden())
        self.app.setProperty("neonMotion", False)
        stack.setCurrentIndex(1)
        self.assertEqual(1, stack.currentIndex())
        self.assertTrue(overlay.frame.isNull())

    def test_sky_is_cached_and_idle_has_no_running_animation(self):
        sky = NeonSky()
        self.addCleanup(sky.close)
        sky.resize(790, 530)
        sky.show()
        self.app.processEvents()
        original = sky.image.cacheKey()
        self.assertFalse(sky.image.isNull())
        self.assertTrue(sky.arriving())
        sky.flight.setCurrentTime(460)
        sky.grab()
        self.assertEqual(original, sky.image.cacheKey())
        sky.flight.setCurrentTime(sky.flight.duration())
        self.assertFalse(sky.arriving())
        self.assertFalse(sky.pending.isActive())
        sky.set_motion(True)
        sky.hide()
        self.assertEqual(sky.flight.state(), QAbstractAnimation.State.Stopped)
        sky.show()
        self.assertEqual(original, sky.image.cacheKey())
        sky.hide()
        sky.resize(900, 570)
        sky.show()
        self.assertNotEqual(original, sky.image.cacheKey())

    def test_activity_follows_pending_work_and_visibility(self):
        light = ActivityLight()
        self.addCleanup(light.close)
        light.show()
        light.set_count(1)
        self.assertEqual(light.animation.state(), QAbstractAnimation.State.Running)
        light.hide()
        self.assertEqual(light.animation.state(), QAbstractAnimation.State.Stopped)
        light.show()
        light.set_count(0)
        self.assertEqual(light.animation.state(), QAbstractAnimation.State.Stopped)
        self.app.setProperty("neonMotion", False)
        light.set_count(2)
        self.assertEqual(light.animation.state(), QAbstractAnimation.State.Stopped)

    def test_diff_highlights_hunks_without_changing_text(self):
        old = QPlainTextEdit("A\nB\nD\nE\n")
        new = QPlainTextEdit("A\nC\nD\nF\n")
        _show_edits(old, new, "--- before\n+++ after\n@@ -1,2 +1,2 @@\n A\n-B\n+C\n@@ -4 +4 @@\n-E\n+F\n")
        for reader in (old, new):
            self.assertEqual([s.cursor.blockNumber() for s in reader.extraSelections()], [1, 3])
        _show_edits(old, new, "x"*120001)
        self.assertFalse(old.extraSelections())
        self.assertFalse(new.extraSelections())
        self.assertEqual(new.toPlainText(), "A\nC\nD\nF\n")

    def test_interrupted_drawers_and_persistent_preference(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        work = Workbench(Path(data))
        self.addCleanup(work.close)
        window = DesktopWindow(work)
        self.addCleanup(window.close)
        window.effects.setChecked(True)
        window.resize(1200, 730)
        window.show()
        window.create_project()
        deadline = time.monotonic()+10
        while window.busy or not window.editors:
            self.app.processEvents()
            if time.monotonic() >= deadline:
                self.fail("Main editor activation did not finish")
            time.sleep(.01)
        editor = window.tabs.currentWidget()
        for _ in range(4):
            window.toggle_assistant()
            window.drawer.timeline.setCurrentTime(100)
        self.assertTrue(window.assistant.isVisible())
        self.assertIs(editor, window.tabs.currentWidget())
        window.toggle_tree()
        self.assertTrue(window.explorer.isHidden())
        window.effects.setChecked(False)
        self.assertFalse(motion_enabled())
        self.assertFalse(window.motion_switch.isChecked())
        self.assertTrue(window.drawer.frame.isNull())
        window.toggle_tree()
        self.assertTrue(window.explorer.isVisible())
        self.assertTrue(window.drawer.frame.isNull())
        window.findChild(QToolButton, "tabDismiss").click()
        self.assertEqual(0, window.tabs.count())
        self.assertTrue(window.close())
        second = DesktopWindow(work)
        try:
            self.assertFalse(second.effects.isChecked())
            self.assertFalse(motion_enabled())
        finally:
            second.close()
            second.bridge.shutdown()
