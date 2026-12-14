"""The native painting, interaction and settings work with no credentials or user data."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QPushButton
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.skyline import NeonSky
from reviewdesk_desktop.window import DesktopWindow


class AuroraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.app.setProperty("neonMotion", True)

    def window(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        work = Workbench(Path(data))
        self.addCleanup(work.close)
        host = DesktopWindow(work)
        self.addCleanup(host.close)
        self.addCleanup(host.prompt.clear)
        host.effects.setChecked(True)
        host.resize(1024, 640)
        host.show()
        self.app.processEvents()
        host.sky.flight.setCurrentTime(host.sky.flight.duration())
        return host

    def test_gallery_is_interruptible_and_preserves_input_and_navigation(self):
        host = self.window()
        host.new_name.setText("测试")
        host.prompt.setPlainText("统计行数 🌌")
        sky = host.sky
        self.assertFalse(sky.art.isNull())
        self.assertGreater(sky.field.anchor.x(), sky.width()*.60)
        host.findChild(QPushButton, "viewArt").click()
        self.assertTrue(sky.field.expanded)
        self.assertTrue(sky.content.isHidden())
        self.assertTrue(sky.back.isVisible())
        sky.shimmer.timeline.setCurrentTime(170)
        self.assertFalse(sky.grab().isNull())
        QTest.keyClick(sky.back, Qt.Key.Key_Escape)
        self.assertFalse(sky.field.expanded)
        self.assertTrue(sky.content.isVisible())
        self.assertEqual("统计行数 🌌", host.prompt.toPlainText())
        self.assertEqual("测试", host.new_name.text())
        sky.gallery(True)
        host.go_home()
        self.assertFalse(sky.field.expanded)
        host.effects.setChecked(False)
        self.assertTrue(sky.shimmer.frame.isNull())

    def test_bursts_have_bounds_expire_and_do_not_contaminate_the_painting(self):
        sky = NeonSky()
        self.addCleanup(sky.close)
        sky.resize(900, 540)
        sky.show()
        sky.flight.setCurrentTime(sky.flight.duration())
        cached = sky.image.cacheKey()
        before = sky.grab().toImage()
        for _ in range(70):
            sky.excite(QPointF(463, 255), True)
        self.assertEqual(len(sky.field.waves), 3)
        self.assertLessEqual(len(sky.field.pieces), 112)
        sky.step(.19)
        self.assertNotEqual(sky.grab().toImage(), before)
        sky.step(2)
        sky.grab()
        self.assertFalse(sky.field.pieces or sky.field.waves)
        self.assertEqual(sky.image.cacheKey(), cached)
        self.assertLessEqual(len(sky.field._fixed), 256)

    def test_density_is_independent_of_motion_and_persisted(self):
        host = self.window()
        sky = host.sky
        actions = sky.findChild(QMenu, "particleMenu").actions()
        for value in (0, 2, 1):
            actions[value].trigger()
            sky.excite(QPointF(835, 335), True)
            self.assertEqual(value * 19, len(sky.field.pieces))
        self.assertEqual(1, int(host.settings.value("interface/particles")))
        host.effects.setChecked(False)
        self.assertFalse(host.particle_button.isEnabled())
        sky.excite(QPointF(101, 300), True)
        self.assertFalse(sky.field.pieces or sky.field.waves or sky.timer.isActive())
        host.effects.setChecked(True)
        self.assertEqual(1, sky.field.level)

    def test_pauses_on_deactivation_and_never_leaves_a_hidden_clock(self):
        host = self.window()
        sky = host.sky
        with patch.object(sky, "_active", return_value=True):
            sky._sync_timer()
            self.assertTrue(sky.timer.isActive())
            sky.eventFilter(host, QEvent(QEvent.Type.WindowDeactivate))
            self.assertFalse(sky.timer.isActive())
            sky.eventFilter(host, QEvent(QEvent.Type.WindowActivate))
            self.assertTrue(sky.timer.isActive())
            sky.hide()
            self.assertFalse(sky.timer.isActive() or sky.pending.isActive() or sky.arriving())

