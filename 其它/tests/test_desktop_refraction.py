"""Native painting and lifecycle checks with synthetic surfaces only."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QAbstractAnimation, QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QWidget
from reviewdesk_desktop.motion import (
    ActivityLight,
    MotionStack,
    NeonButton,
    Reveal,
    _Arrival,
)


class RefractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.setProperty, "neonMotion", self.app.property("neonMotion"))
        self.app.setProperty("neonMotion", True)

    def show(self, widget):
        self.addCleanup(widget.close)
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        widget.show()
        self.app.processEvents()

    def test_large_capture_preserves_offset_and_caps_pixel_work(self):
        pane = QWidget()
        pane.resize(1250, 700)
        pane.setStyleSheet("background:#080c27")
        block = QWidget(pane)
        block.setGeometry(375, 0, 875, 700)
        block.setStyleSheet("background:#c4fbfa")
        self.show(pane)
        reveal = Reveal(pane)
        reveal.capture(QRect(250, 0, 1000, 700), forward=False)
        image = reveal.frame.toImage()
        self.assertLess(image.width()*image.height(), 423000)
        self.assertEqual("#080c27", image.pixelColor(14, 14).name())
        self.assertEqual("#c4fbfa", image.pixelColor(image.width()-15, 14).name())
        reveal.play()
        reveal.timeline.setCurrentTime(100)
        reveal.grab()
        self.app.setProperty("neonMotion", False)
        reveal.timeline.setCurrentTime(127)
        self.assertTrue(reveal.isHidden())
        self.assertTrue(reveal.frame.isNull())
        self.assertEqual(QAbstractAnimation.State.Stopped, reveal.timeline.state())
        self.app.setProperty("neonMotion", True)
        reveal.capture(QRect(20, 0, 300, 500), forward=True)
        reveal.play()
        pane.resize(990, 600)
        self.app.processEvents()
        self.assertTrue(reveal.isHidden())
        self.assertTrue(reveal.frame.isNull())

    def test_reveal_reverses_without_flipping_text_or_reappearing(self):
        stack = MotionStack()
        stack.resize(600, 280)
        for color in ("#0d1734", "#edebff"):
            child = QWidget()
            child.setStyleSheet(f"background:{color}")
            inset = QWidget(child)
            inset.setGeometry(4, 8, 40, 50)
            inset.setStyleSheet("background:#fdd29c")
            stack.addWidget(child)
        self.show(stack)
        stack.setCurrentIndex(1)
        stack.overlay.timeline.setCurrentTime(75)
        stack.setCurrentIndex(0)
        stack.overlay.timeline.setCurrentTime(165)
        image = stack.grab().toImage()
        ratio = image.devicePixelRatio()
        self.assertEqual("#fdd29c", image.pixelColor(int(15*ratio), int(24*ratio)).name())
        self.assertEqual("#0d1734", image.pixelColor(image.width()-10, int(24*ratio)).name())
        stack.hide()
        stack.show()
        self.assertTrue(stack.overlay.frame.isNull())
        self.assertTrue(stack.overlay.isHidden())

    def test_press_origin_and_disable_while_running(self):
        button = NeonButton("预览")
        button.resize(150, 46)
        button.setProperty("lightSurface", True)
        self.show(button)
        button._animate(1.)
        button.hover.setCurrentTime(95)
        self.assertGreater(button.light, 0)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=QPoint(19, 13))
        self.assertEqual(button.origin.toPoint(), QPoint(19, 13))
        button.pulse.setCurrentTime(70)
        button.grab()
        button.click()
        self.assertEqual(button.origin.toPoint(), button.rect().center())
        self.app.setProperty("neonMotion", False)
        button.pulse.setCurrentTime(75)
        self.assertEqual(button.pulse.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(button.hover.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(0., button.light)
        self.assertEqual(1., button.ripple)

    def test_cancel_dialog_and_pending_light(self):
        class TestDialog(QDialog):
            def setWindowOpacity(self, opacity):
                self.alpha = opacity

        dialog = TestDialog()
        self.show(dialog)
        edge = _Arrival(dialog)
        self.assertTrue(edge.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        edge.fade.setCurrentTime(95)
        self.assertLess(dialog.alpha, 1.)
        edge.grab()
        dialog.reject()
        self.assertEqual(1., dialog.alpha)
        self.assertEqual(QAbstractAnimation.State.Stopped, edge.fade.state())
        indicator = ActivityLight()
        self.show(indicator)
        indicator.set_count(2)
        indicator.animation.setCurrentTime(80)
        indicator.grab()
        self.app.setProperty("neonMotion", False)
        indicator.animation.setCurrentTime(140)
        self.assertEqual(QAbstractAnimation.State.Stopped, indicator.animation.state())
