"""Qt-native transitions. Layout, keyboard focus and business state change immediately."""

import math
import sys

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
)
from PySide6.QtWidgets import QApplication, QPushButton, QStackedWidget, QWidget

from .motion_ribbon import Ribbon


def motion_enabled() -> bool:
    """Read the shared preference without querying disk on every hover."""
    app = QApplication.instance()
    return app is not None and app.property("neonMotion") is not False


def system_motion() -> bool:
    """Default to the Windows client-area animation preference, when available."""
    if sys.platform == "win32":
        import ctypes
        enabled = ctypes.c_int()
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    return True


def animate_dialog(dialog) -> None:
    """Let the compositor fade the native window. Only paint a two-pixel glint in Qt."""
    if not motion_enabled() or not dialog.isVisible() or QApplication.platformName() != "windows":
        return
    _Arrival(dialog)


def _edge_light(painter, rect, phase, reverse=False):
    width = rect.width()
    x = width * (-.14 + 1.28 * (1-phase if reverse else phase))
    span = min(180., .34*width)
    beam = QLinearGradient(x-span, 0, x+span, 0)
    beam.setColorAt(0, QColor(168, 153, 255, 0))
    beam.setColorAt(.35, QColor("#b9a8ff"))
    beam.setColorAt(.53, QColor("#ffefce"))
    beam.setColorAt(.67, QColor("#bafbea"))
    beam.setColorAt(1, QColor(255, 193, 220, 0))
    painter.setOpacity(math.sin(phase * math.pi))
    painter.fillRect(rect, beam)


class EdgeLight(QWidget):
    """One brief highlight, contained in the border of the associated input or pane."""

    def __init__(self, parent, inset=0):
        super().__init__(parent)
        self.inset = inset
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.phase = 0.
        self.reverse = False
        self.flow = QVariantAnimation(self)
        self.flow.setDuration(355)
        self.flow.setStartValue(0.)
        self.flow.setEndValue(1.)
        self.flow.valueChanged.connect(self._advance)
        self.flow.finished.connect(self.stop)
        self.hide()

    def play(self, reverse=False):
        self.stop()
        if motion_enabled() and self.parentWidget().isVisible():
            self.reverse = reverse
            self.phase = 0.
            self.parentWidget().installEventFilter(self)
            self.setGeometry(self.inset, 0, max(1, self.parentWidget().width()-2*self.inset), 2)
            self.show()
            self.raise_()
            self.flow.start()

    def stop(self):
        self.flow.stop()
        self.parentWidget().removeEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.resize(max(1, watched.width()-2*self.inset), 2)
        elif event.type() == QEvent.Type.Hide:
            self.stop()
        return False

    def _advance(self, phase):
        if not self.isVisible() or not motion_enabled():
            self.stop()
            return
        self.phase = phase
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            _edge_light(painter, self.rect(), self.phase, self.reverse)


class _Arrival(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.setObjectName("dialogGlint")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.phase = 0.
        self.fade = QVariantAnimation(self)
        self.fade.setDuration(245)
        self.fade.setStartValue(0.)
        self.fade.setEndValue(1.)
        self.fade.valueChanged.connect(self._tick)
        self.fade.finished.connect(self._end)
        dialog.installEventFilter(self)
        self.setGeometry(0, 0, dialog.width(), 2)
        dialog.setWindowOpacity(.78)
        self.show()
        self.raise_()
        self.fade.start()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Hide:
            self._end()
        elif event.type() == QEvent.Type.Resize:
            self.resize(watched.width(), 2)
        return False

    def _tick(self, phase):
        if not motion_enabled():
            self._end()
            return
        self.phase = phase
        self.parentWidget().setWindowOpacity(1. - .22 * max(0., 1. - phase * 1.45)**3)
        self.update()

    def _end(self):
        self.fade.stop()
        dialog = self.parentWidget()
        dialog.removeEventFilter(self)
        dialog.setWindowOpacity(1.)
        self.hide()
        self.deleteLater()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            _edge_light(painter, self.rect(), self.phase)


class NeonButton(QPushButton):
    """Tint the native control on entry and echo mouse or keyboard presses in place."""

    def __init__(self, title):
        super().__init__(title)
        self.light = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hover = None
        self.pulse = None
        self.origin = QPointF()
        self._pointer = None
        self.ripple = 1.
        self.pressed.connect(self._press)

    def _glow(self, amount):
        if not motion_enabled():
            self._stop()
            return
        self.light = amount
        self.update()

    def _animate(self, end):
        if not motion_enabled() or not self.isVisible() or not self.isEnabled():
            self._stop()
            return
        if self.hover is None:
            self.hover = QVariantAnimation(self)
            self.hover.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.hover.valueChanged.connect(self._glow)
        self.hover.stop()
        if self.light == end:
            return
        self.hover.setDuration(205 if end else 165)
        self.hover.setStartValue(self.light)
        self.hover.setEndValue(end)
        self.hover.start()

    def mousePressEvent(self, event):
        self._pointer = event.position()
        try:
            super().mousePressEvent(event)
        finally:
            self._pointer = None

    def _press(self):
        if self._pointer is not None and self.window().property("pointerFeedback"):
            return  # The window already handles this gesture, even when the user chose silence.
        if not motion_enabled() or not self.isVisible():
            return
        self.origin = self._pointer if self._pointer is not None else QPointF(self.rect().center())
        if self.pulse is None:
            self.pulse = QVariantAnimation(self)
            self.pulse.setStartValue(0.)
            self.pulse.setEndValue(1.)
            self.pulse.setDuration(310)
            self.pulse.valueChanged.connect(self._spread)
        self.pulse.stop()
        self.ripple = 0.
        self.pulse.start()
        self.update()

    def _spread(self, phase):
        if not motion_enabled():
            self._stop()
            return
        self.ripple = phase
        self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._animate(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._animate(0.0)

    def _stop(self):
        for animation in (self.hover, self.pulse):
            if animation is not None:
                animation.stop()
        self.light = 0.0
        self.ripple = 1.
        self.update()

    def hideEvent(self, event):
        self._stop()
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._stop()
        super().changeEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if (self.light < .01 and self.ripple >= 1.) or not self.isEnabled() or not motion_enabled():
            return
        pale = self.objectName().startswith("porcelain") or self.property("lightSurface") is True
        border = QPainterPath()
        radius = min(self.height() / 2 - 1, 12 if pale else 7)
        border.addRoundedRect(QRectF(self.rect()).adjusted(.9, .9, -.9, -.9), radius, radius)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.light > .01:
                gradient = QLinearGradient(0, 0, self.width(), self.height())
                gradient.setColorAt(0, QColor("#7761cf" if pale else "#87fbe4"))
                gradient.setColorAt(.55, QColor("#849afb" if pale else "#8daeff"))
                gradient.setColorAt(1, QColor("#d775a2" if pale else "#ffafdc"))
                painter.setOpacity(self.light * .85)
                painter.setPen(QPen(gradient, 1.2))
                painter.setBrush(QColor(140, 148, 255, 18))
                painter.drawPath(border)
                if self.light < 1.:
                    x = (-.32 + self.light * 1.64) * self.width()
                    span = self.height() * .9
                    shine = QLinearGradient(x-span, 0, x+span, span*.8)
                    shine.setColorAt(0, QColor(255,255,255,0))
                    shine.setColorAt(.55, QColor(255,250,235,46))
                    shine.setColorAt(1, QColor(255,255,255,0))
                    painter.setOpacity(math.sin(math.pi * self.light) * .85)
                    painter.fillPath(border, shine)
            if self.ripple < 1.:
                reach = max(self.width() - self.origin.x(), self.origin.x()) + self.height()
                ring = QRadialGradient(self.origin, max(1., reach * (1-(1-self.ripple)**2)))
                ring.setColorAt(0., QColor(152, 169, 255, 42))
                ring.setColorAt(.74, QColor(135, 103, 227, 64) if pale else QColor(166, 248, 255, 70))
                ring.setColorAt(.8, QColor(255, 234, 199, 96))
                ring.setColorAt(1., QColor(237, 210, 255, 0))
                painter.setOpacity((1. - self.ripple)**1.35)
                painter.fillPath(border, ring)


class Reveal(QWidget):
    """Reveal a live layout with a clipped, in-memory snapshot of the outgoing pane."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("neonReveal")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.frame = QPixmap()
        self.ribbon = None
        self.progress = 0.
        self.timeline = QVariantAnimation(self)
        self.timeline.setStartValue(0.)
        self.timeline.setEndValue(1.)
        self.timeline.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.timeline.valueChanged.connect(self._advance)
        self.timeline.finished.connect(self.finish)
        self.setVisible(False)

    def finish(self):
        self.timeline.stop()
        self.parentWidget().removeEventFilter(self)
        self.hide()
        self.frame = QPixmap()
        self.ribbon = None

    def hideEvent(self, event):
        self.timeline.stop()
        self.parentWidget().removeEventFilter(self)
        self.frame = QPixmap()
        self.ribbon = None
        if not self.isHidden():
            self.hide()  # Ancestor hidden mid-transition. Do not reopen an empty overlay later.
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Hide):
            self.finish()
        return False

    def capture(self, area, forward=True, page=False):
        """At most one bounded capture. Never take a snapshot of a dialog or credential form."""
        self.finish()
        widget = self.parentWidget()
        area = widget.rect().intersected(area)
        pixels = area.width() * area.height() * widget.devicePixelRatioF() ** 2
        if (not motion_enabled() or not widget.isVisible() or widget.window().isMinimized()
                or area.isEmpty() or pixels > 12_000_000):
            return
        self.page = page
        self.forward = forward
        self.setGeometry(area)
        # Rendering directly into the bounded pixmap avoids a full 2x/3x grab followed
        # by a copy and downscale. The incoming page always paints at native DPI.
        budget = 1_350_000 if page else 420_000
        if pixels <= budget:
            self.frame = widget.grab(area)
        else:
            scale = math.sqrt(budget / (area.width() * area.height()))
            self.frame = QPixmap(math.ceil(area.width()*scale), math.ceil(area.height()*scale))
            self.frame.setDevicePixelRatio(scale)
            self.frame.fill(Qt.GlobalColor.transparent)
            widget.render(self.frame, QPoint(), QRegion(area))
        self.progress = 0.
        self.ribbon = Ribbon(self.width(), self.height(), 0., forward, page)

    def play(self):
        if self.frame.isNull() or not motion_enabled() or not self.parentWidget().isVisible():
            self.finish()
            return
        self.raise_()
        self.parentWidget().installEventFilter(self)
        self.show()
        self.timeline.setDuration(330 if self.page else 220)
        self.timeline.start()

    def _advance(self, value):
        if not motion_enabled() or self.window().isMinimized() or self.ribbon is None:
            self.finish()
            return
        previous = self.ribbon.bounds()
        self.progress = value
        self.ribbon = Ribbon(self.width(), self.height(), value, self.forward, self.page)
        self.update(previous.united(self.ribbon.bounds()).intersected(self.rect()))

    def paintEvent(self, event):
        if self.frame.isNull() or self.ribbon is None:
            return
        with QPainter(self) as painter:
            self.ribbon.paint(painter, self.frame)


class MotionStack(QStackedWidget):
    """One reversible home-to-workspace transition, independent of database callbacks."""

    def __init__(self):
        super().__init__()
        self.overlay = Reveal(self)

    def setCurrentIndex(self, index):
        if index == self.currentIndex() or index < 0 or index >= self.count():
            return
        self.overlay.capture(self.rect(), forward=index > self.currentIndex(), page=True)
        super().setCurrentIndex(index)
        self.overlay.play()

    def resizeEvent(self, event):
        self.overlay.finish()
        super().resizeEvent(event)


class ActivityLight(QWidget):
    """A small task indicator driven by actual queue activity."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(32, 18)
        self.animation = QVariantAnimation(self)
        self.animation.setStartValue(0.)
        self.animation.setEndValue(2*math.pi)
        self.animation.setLoopCount(-1)
        self.animation.setDuration(1450)
        self.animation.valueChanged.connect(self.update_frame)
        self.phase = 0.
        self.count = 0

    def update_frame(self, phase):
        if not motion_enabled() or self.window().isMinimized() or not self.count:
            self.animation.stop()
            phase = 0.
        self.phase = phase
        self.update()

    def set_count(self, count):
        self.count = count
        self.setAccessibleName(f"后台任务 {count}" if count else "后台空闲")
        if count and motion_enabled() and self.isVisible() and not self.window().isMinimized():
            if self.animation.state() != QAbstractAnimation.State.Running:
                self.animation.start()
        else:
            self.animation.stop()
            self.phase = 0.
        self.update()

    def showEvent(self, event):
        self.set_count(self.count)
        super().showEvent(event)

    def hideEvent(self, event):
        self.animation.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            orbit = QPainterPath(QPointF(4, 9))
            orbit.cubicTo(4, -9, 28, 27, 28, 9)
            orbit.cubicTo(28, -9, 4, 27, 4, 9)
            light = QLinearGradient(4, 0, 28, 0)
            for at, color in ((0, "#91f7e1"), (.5, "#9faeff"), (1., "#ffb1d1")):
                light.setColorAt(at, QColor(color))
            painter.setOpacity(.66 if self.count else .37)
            painter.setPen(QPen(light, 1.45))
            painter.drawPath(orbit)
            if not self.count:
                return
            painter.setPen(Qt.PenStyle.NoPen)
            for i, ink in enumerate(("#9ffde3", "#ffe4b5")):
                painter.setBrush(QColor(ink))
                for step, radius, opacity in ((.05, 1.3, .32), (.024, 1.6, .53), (0, 3.8, .21), (0, 2.1, 1.)):
                    point = orbit.pointAtPercent((self.phase/math.tau + i*.5 - step) % 1)
                    painter.setOpacity(opacity)
                    painter.drawEllipse(point, radius, radius)
