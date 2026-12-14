"""First-person casting, line tension and water effects over the original pond artwork."""

import math

from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QSizePolicy, QWidget

from .motion import motion_enabled
from .pond_assets import asset

_WIDTH, _HEIGHT = 160., 160. / 1.5
_ROD = QRectF(56., 8., 108., 108.)
# The eyelet is at (364, 143) in the 1254 px transparent rod painting.
_TIP = _ROD.topLeft() + QPointF(364., 143.) * (_ROD.width() / 1254.)
_WATER = QPointF(77., 66.)
_DURATIONS = {"casting": 1., "reeling": .7}
_DESCRIPTION = {"idle": "握竿待抛", "waiting": "等待鱼咬钩", "ready": "鱼咬钩了，可以收竿"}


def _ease(value: float) -> float:
    u = max(0., min(1., value))
    return u * u * (3 - 2 * u)


def _angle(phase: str, motion: str, progress: float) -> float:
    """A backswing, forward snap and a small rebound around the wrist."""
    t = progress
    if motion == "casting":
        return (7 + 15*_ease(t/.23) - 30*_ease((t-.23)/.28)
                + 9.2*_ease((t-.51)/.25) - 1.2*_ease((t-.76)/.24))
    if motion == "reeling":
        return 20 * _ease(t/.44) - 13 * _ease((t-.44)/.56)
    return 7. if phase == "idle" else 0.


def _wrist(offset: float, angle: float) -> QTransform:
    transform = QTransform()
    transform.translate(147. + offset, 108.)
    transform.rotate(angle)
    transform.translate(-147., -108.)
    return transform


def _line(p: QPainter, start: QPointF, end: QPointF, slack: float, hook: bool = False) -> None:
    curve = QPainterPath(start)
    curve.quadTo((start + end)*.5 + QPointF(slack*.5, abs(slack)), end)
    if hook:
        curve.lineTo(end + QPointF(0., 1.5))
        curve.quadTo(end + QPointF(-1., 3.), end + QPointF(-1.8, 1.25))
    p.setPen(QPen(QColor(38, 66, 57, 102), .61))
    p.drawPath(curve)
    p.setPen(QPen(QColor(255, 248, 209, 235), .32))
    p.drawPath(curve)


def _splash(p: QPainter, t: float) -> None:
    """Droplets follow short ballistic arcs, while the surface wave grows and fades."""
    if not 0. < t < 1.:
        return
    p.setPen(QPen(QColor(230, 248, 222, round(200*(1-t))), .45))
    p.drawEllipse(_WATER, 4.+t*11., 1.+t*2.6)
    for i in (-3, -2, -1, 1, 2, 3):
        height = 3 + (i*5) % 6
        position = _WATER + QPointF(i*(.6 + 3.5*t), -4*t*(1-t)*height)
        p.drawLine(position, position + QPointF(-i*.18, (1-2*t)*1.1))


def _sunlight(p: QPainter, seconds: float) -> None:
    """Reflect the low sun in the painted strip of wake below the distant shore."""
    for i in range(25):
        t = seconds*(1.8 + i%5*.24) + i*3.71
        intensity = max(0., math.sin(t))**5
        if intensity < .03:
            continue
        x = 36. + ((i*17) % 23 - 11) * (.34 + .035*i) + math.sin(t*.62)
        y = 43. + i*1.35 + .22*math.cos(t)
        w = (.55 + i*.045)*intensity
        p.setPen(QPen(QColor(255, 251, 210, round(235*intensity)), .36))
        p.drawLine(QPointF(x-w, y), QPointF(x+w, y))
        if i % 4 == 0:
            p.drawLine(QPointF(x, y-w*.75), QPointF(x, y+w*.75))


class PondScene(QWidget):
    """Visual feedback for saved fishing state. No catches or save writes originate here."""

    settled = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("pondScene")
        self.setAccessibleName("林间池塘")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.landscape = QPixmap(str(asset("pond-dawn.png")))
        self.rod = QPixmap(str(asset("held-rod.png")))
        self.bobber = QPixmap(str(asset("catalog/bobber.png"))).scaledToWidth(
            144, Qt.TransformationMode.SmoothTransformation)
        self.phase = self.motion = "idle"
        self.progress = self.seconds = 0.
        self.enabled = motion_enabled()
        self._observed: QWidget | None = None
        self._clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

    def sizeHint(self) -> QSize:
        return QSize(540, 360)

    def is_animating(self) -> bool:
        """Only a cast or retrieval locks the action button, never ambient ripples."""
        return self.motion != "idle"

    def set_motion(self, enabled: bool) -> None:
        """Respect reduced motion immediately, including mid-cast."""
        self.enabled = enabled
        self._sync()
        self.update()

    def set_phase(self, phase: str, motion: str = "idle") -> None:
        """Display the persisted phase and optionally play one confirmed action."""
        if phase not in _DESCRIPTION or motion not in ("idle", *_DURATIONS):
            raise ValueError("未知的鱼塘状态或动作。")
        if phase == self.phase and motion == "idle" and self.is_animating():
            return
        self.phase = phase
        self.setAccessibleDescription(_DESCRIPTION[phase])
        self.motion = motion
        self.progress = 0.
        self._clock.start()
        self._sync()
        self.update()

    def _finish(self) -> None:
        if self.is_animating():
            self.motion = "idle"
            self.progress = 0.
            self.update()
            self.settled.emit()

    def _pause(self) -> None:
        self.timer.stop()
        self._finish()

    def _sync(self) -> None:
        if not self.enabled or not self.isVisible() or self.window().isMinimized():
            self._pause()
            return
        interval = 16 if self.is_animating() else 50 if self.phase == "idle" else 33
        if not self.timer.isActive() or self.timer.interval() != interval:
            self._clock.start()
            self.timer.start(interval)

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if self._observed is not window:
            if self._observed is not None:
                self._observed.removeEventFilter(self)
            self._observed = window
            window.installEventFilter(self)
        self._sync()

    def hideEvent(self, event):
        self._pause()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._observed and event.type() == QEvent.Type.WindowStateChange:
            self._sync()
        return False

    def _tick(self) -> None:
        self._sync()
        if not self.timer.isActive():
            return
        dt = self._clock.restart() / 1000.
        self.seconds += dt
        if self.is_animating():
            self.progress += dt / _DURATIONS[self.motion]
            if self.progress >= 1.:
                self._finish()
                self._sync()
            self.update()
        else:
            # The trees and hand remain still. The moving reflections and tackle
            # occupy only a small part of the canvas while the user edits code.
            w, h = self.width(), self.height()
            scale = max(w/_WIDTH, h/_HEIGHT)
            area = QRectF(w/2 - 62*scale, h/2 - 13*scale, 39*scale, 40*scale)
            if self.phase != "idle":
                unit = min(w/_WIDTH, h/_HEIGHT)
                area = area.united(QRectF(w/2 - 20*unit, h - 91*unit, w/2, 60*unit))
            self.update(area.toAlignedRect())

    def _cast(self, tip: QPointF, offset: float) -> tuple[QPointF, float]:
        t = self.progress
        if self.motion == "casting":
            # Keep the release position fixed in space once the float leaves the rod.
            release = _wrist(offset, 22.).map(_TIP) + QPointF(2., 12.)
            u = max(0., min(1., (t-.23)/.55))
            point = release*(1-u) + _WATER*u - QPointF(0., 71*u*(1-u))
            return point, _ease(u*6.)
        if self.motion == "reeling":
            u = _ease(t/.76)
            point = _WATER*(1-u) + (tip+QPointF(1., 13.))*u - QPointF(0., 28*u*(1-u))
            return point, 1. - _ease((t-.48)/.28)
        return QPointF(_WATER), 1.

    def _tackle(self, p: QPainter, tip: QPointF, offset: float) -> None:
        t = self.progress
        if self.motion == "casting" and t < .23 or self.phase == "idle" and (
                self.motion != "reeling" or t >= .76):
            _line(p, tip, tip + QPointF(1.5, 12.), .9, hook=True)
            return
        point, size = self._cast(tip, offset)
        afloat = self.motion == "idle" or self.motion == "casting" and t >= .78
        ready = self.phase == "ready"
        seconds = self.seconds if self.enabled else 0.
        if afloat:
            cycle = (seconds / (1.5 if ready else 3.6)) % 1.
            dip = 2.4 * max(0., math.sin(math.tau*cycle))**4 if ready else 0.
            point += QPointF(0., .3*math.sin(3.*seconds) + dip)
            p.setPen(QPen(QColor(225, 251, 224, round(185*(1-cycle))), .37))
            p.drawEllipse(_WATER, 4.5+cycle*6., 1.1+cycle*1.35)
            p.setPen(QPen(QColor(245, 246, 193, 205), .3))
            p.drawEllipse(_WATER, 3.5, .83)
        _line(p, tip, point - QPointF(0., 8.4*size), 1.4 if ready else 4.2)
        if size > 0:
            p.save()
            if afloat:
                p.setClipRect(QRectF(60., 0., 35., _WATER.y()+.25))
            p.drawPixmap(QRectF(point.x()-7*size, point.y()-9.2*size, 14*size, 14*size),
                         self.bobber, QRectF(self.bobber.rect()))
            p.restore()
        if ready:
            p.setPen(QPen(QColor("#fff3bf"), .64))
            for i in (-1, 0, 1):
                start = point + QPointF(4.*i, -11. + 2.*abs(i))
                p.drawLine(start, start + QPointF(1.6*i, -2.5))

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if not w or not h:
            return
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            # Cover the viewport with the painting, but always anchor the hand in
            # its lower-right corner and keep the float near the center of the lake.
            scale = max(w/_WIDTH, h/_HEIGHT)
            p.save()
            p.translate((w-_WIDTH*scale)/2, (h-_HEIGHT*scale)/2)
            p.scale(scale, scale)
            if self.landscape.isNull():
                p.fillRect(QRectF(0., 0., _WIDTH, _HEIGHT), QColor("#326966"))
            else:
                p.drawPixmap(QRectF(0., 0., _WIDTH, _HEIGHT), self.landscape, QRectF(self.landscape.rect()))
            if self.enabled:
                _sunlight(p, self.seconds)
            p.restore()
            unit = min(w/_WIDTH, h/_HEIGHT)
            offset = (w/unit - _WIDTH)/2
            p.translate(offset*unit, h-_HEIGHT*unit)
            p.scale(unit, unit)
            wrist = _wrist(offset, _angle(self.phase, self.motion, self.progress))
            self._tackle(p, wrist.map(_TIP), offset)
            if self.is_animating():
                landing = (self.progress-.78)/.22 if self.motion == "casting" else self.progress/.44
                _splash(p, landing)
            p.setWorldTransform(wrist, True)
            p.drawPixmap(_ROD, self.rod, QRectF(self.rod.rect()))
