"""Native fishing animation checks on real Qt surfaces, without an account or a save."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication, QWidget
from reviewdesk_desktop.pond_scene import _TIP, _WATER, PondScene, _angle, _wrist


class PondSceneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.host = QWidget()
        self.addCleanup(self.host.close)
        self.host.resize(550, 350)
        self.scene = PondScene(self.host)
        self.scene.resize(self.host.size())
        self.scene.set_motion(True)
        self.host.show()
        self.app.processEvents()

    def test_pond_and_tackle_are_loaded_and_rescale_with_phase(self):
        for art in (self.scene.landscape, self.scene.rod, self.scene.bobber):
            self.assertFalse(art.isNull())
        self.scene.set_motion(False)
        for width, height in ((550, 350), (300, 160), (290, 300)):
            with self.subTest(width=width, height=height):
                self.scene.resize(width, height)
                frames = []
                for phase in ("idle", "waiting", "ready"):
                    self.scene.set_phase(phase)
                    frames.append(self.scene.grab().toImage())
                self.assertNotEqual(frames[0], frames[1])
                self.assertNotEqual(frames[1], frames[2])
                self.assertEqual(frames[2], self.scene.grab().toImage())
                self.assertFalse(self.scene.timer.isActive())

    def test_cast_and_retrieve_have_continuous_endpoints_and_settle_once(self):
        scene = self.scene
        settled = []
        scene.settled.connect(lambda: settled.append(scene.phase))
        for phase, motion, start, duration in (("waiting", "casting", "idle", 1000),
                                               ("idle", "reeling", "ready", 700)):
            self.assertAlmostEqual(_angle(phase, motion, 0.), _angle(start, "idle", 0.))
            self.assertAlmostEqual(_angle(phase, motion, 1.), _angle(phase, "idle", 0.))
            scene.set_phase(phase, motion)
            scene.set_phase(phase)  # A UI refresh should not cut the gesture short.
            self.assertTrue(scene.is_animating())
            with patch.object(scene, "_clock") as clock:
                clock.restart.return_value = duration//2
                scene._tick()
                mid = scene.grab().toImage()
                self.assertTrue(scene.is_animating())
                scene._tick()
                self.assertFalse(scene.is_animating())
                self.assertNotEqual(mid, scene.grab().toImage())
                scene._tick()
        self.assertEqual(["waiting", "idle"], settled)

    def test_float_lands_and_bobbing_never_moves_the_waterline(self):
        scene = self.scene
        scene.set_phase("waiting", "casting")
        tip = _wrist(0., 22.).map(_TIP)
        scene.progress = .23
        origin, _ = scene._cast(tip, 0.)
        scene.progress = .51
        peak, _ = scene._cast(tip, 0.)
        self.assertLess(peak.y(), (origin.y() + _WATER.y())/2)
        scene.progress = .78
        self.assertEqual((_WATER, 1.), scene._cast(tip, 0.))
        scene.set_phase("ready")
        for moment in (.12, .38, .73, 1.1):
            scene.seconds = moment
            scene.grab()
        self.assertEqual(QPointF(77., 66.), _WATER)

    def test_hidden_and_minimized_can_resume_without_replaying_completed_action(self):
        scene = self.scene
        scene.set_phase("waiting", "casting")
        scene.hide()
        self.assertFalse(scene.timer.isActive() or scene.is_animating())
        scene.show()
        self.assertTrue(scene.timer.isActive())
        self.host.showMinimized()
        self.app.processEvents()
        self.assertFalse(scene.timer.isActive())
        self.host.showNormal()
        self.app.processEvents()
        self.assertTrue(scene.timer.isActive())
        self.assertEqual("waiting", scene.phase)
        self.assertFalse(scene.is_animating())

    def test_reduced_motion_finishes_once_and_does_not_animate_again(self):
        settled = []
        self.scene.settled.connect(lambda: settled.append(self.scene.phase))
        self.scene.set_phase("idle", "reeling")
        self.scene.set_motion(False)
        self.scene.set_motion(False)
        self.assertEqual(["idle"], settled)
        self.assertFalse(self.scene.is_animating() or self.scene.timer.isActive())
        self.scene.set_phase("waiting", "casting")
        self.assertFalse(self.scene.is_animating() or self.scene.timer.isActive())
        self.assertEqual("waiting", self.scene.phase)
        with self.assertRaises(ValueError):
            self.scene.set_phase("broken")
        self.assertEqual("waiting", self.scene.phase)
