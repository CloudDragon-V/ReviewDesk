"""Daylight welcome canvas with a cached painting and independent light particles."""

import math
import sys
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QElapsedTimer,
    QEvent,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QWidget

from .motion import motion_enabled
from .prisms import PrismField

ART = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "resources" / "aurora.png"


def _scene(width: int, height: int, ratio: float, art: QPixmap) -> tuple[QPixmap, QPointF]:
    """Fill the canvas while keeping the eye and earring to the right of the composer."""
    ratio = min(ratio, 2., (7_000_000 / (width*height))**.5)
    pixmap = QPixmap(max(1, round(width*ratio)), max(1, round(height*ratio)))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(QColor("#f4fcfb"))
    a = max(1., art.width() / max(1, art.height()))
    w = max(min(width, 2.24*height), a*height)
    h = w/a
    x = max(width-w, min(0., .631*width-.595*w))
    y = (height-h)*.45
    with QPainter(pixmap) as p:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(QRectF(x, y, w, h), art, QRectF(art.rect()))
        opacity = QLinearGradient(x, 0, x+w, 0)
        opacity.setColorAt(0, QColor("#f4fcfb"))
        opacity.setColorAt(.22, QColor("#44f4fcfb"))
        opacity.setColorAt(.52, QColor("#00f4fcfb"))
        p.fillRect(QRectF(x, y, w, h), opacity)
        wash = QLinearGradient(0, 0, width, 0)
        for at, ink in ((0., "#74f7fcff"), (.33, "#67f9fdff"), (.448, "#58effbff"), (.56, "#00faffff")):
            wash.setColorAt(at, QColor(ink))
        p.fillRect(QRectF(0, 0, width, height), wash)
    return pixmap, QPointF(x+w*.793, y+h*.46)


class NeonSky(QWidget):
    """One clock for all particles. Pause while hidden, minimized or in another app."""

    phaseChanged = Signal(float)
    galleryChanged = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setObjectName("neonSky")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self.art = QPixmap(str(ART))
        self.image = QPixmap()
        self.scene_key = None
        self.field = PrismField()
        self.pending = QTimer(self)
        self.pending.setSingleShot(True)
        self.pending.timeout.connect(self._cache)
        self.flight = QVariantAnimation(self)
        self.flight.setDuration(2300)
        self.flight.setStartValue(0.)
        self.flight.setEndValue(1.)
        self.flight.valueChanged.connect(self._tick)
        self.flight.finished.connect(self._sync_timer)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._advance)
        self.clock = QElapsedTimer()
        self.phase = 1.
        self.seconds = 0.
        self.target = QPointF()
        self.last_emit = -1.
        self.pointer = QPointF(-100, -100)
        self._observed = None
        self.content = self.back = self.shimmer = None
        self._full_frame = False
        self.controls = None

    def _cache(self):
        if not self.isVisible() or self.width() <= 0 or self.height() <= 0:
            return
        key = self.width(), self.height(), self.devicePixelRatioF()
        if self.scene_key != key:
            self.image, self.field.anchor = _scene(*key, self.art)
            self.scene_key = key
            self.update()

    def _tick(self, phase):
        self.phase = phase
        self.seconds = phase*self.flight.duration()/1000
        self.phaseChanged.emit(phase)
        self._damage()

    def _control_area(self):
        if self.field.expanded or self.controls is None or self.content is None:
            return QRegion()
        # No moving pixels behind the typing surface, even during a long click trail.
        return QRegion(self.controls.geometry().translated(self.content.pos()))

    def _damage(self):
        if not self.field.level:
            return
        full = bool(self.field.expanded or self.field.pieces or self.field.waves or self.phase < 1.)
        # Repaint the previous full frame once after the last transient has expired.
        area = QRegion(self.rect())
        if not full and not self._full_frame:
            area = QRegion(max(0, int(self.width()*.39)-143), 0, self.width(), self.height())
            area |= QRegion(int(self.width()*.22), int(self.height()*.75), self.width(), self.height())
        self.update(area - self._control_area())
        self._full_frame = full

    def _active(self):
        return self.isVisible() and self.window().isActiveWindow() and not self.window().isMinimized()

    def _sync_timer(self):
        if self._active() and not self.arriving() and motion_enabled() and self.field.level:
            self.clock.start()
            self.timer.start(30)
        else:
            self.timer.stop()

    def _advance(self):
        if not self._active() or not motion_enabled() or not self.field.level:
            self.timer.stop()
            return
        elapsed = min(.08, self.clock.restart() / 1000)
        self.step(elapsed)
        # Quiet ambient drift runs at half rate. Input gets priority.
        interval = 16 if self.field.expanded or self.seconds - self.last_emit < 1.6 else 33
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)

    def step(self, elapsed: float):
        """Use real elapsed time, including when the display misses a frame."""
        self.seconds += elapsed
        follow = 1 - math.exp(-7.5*elapsed)
        self.field.dx += (self.target.x()-self.field.dx)*follow
        self.field.dy += (self.target.y()-self.field.dy)*follow
        self._damage()

    def set_particles(self, level: int) -> None:
        self.field.level = max(0, min(2, level))
        self.field.reset()
        self._sync_timer()
        self.update()

    def _set_gallery(self, expanded: bool) -> None:
        if self.content is None or self.back is None:
            return
        self.field.expanded = expanded
        self.content.setVisible(not expanded)
        self.back.setVisible(expanded)
        self.galleryChanged.emit(expanded)

    def gallery(self, expanded: bool) -> None:
        """Switch between work and art without discarding either field of the draft."""
        if self.content is None or self.back is None or self.shimmer is None or self.field.expanded == expanded:
            return
        self.shimmer.capture(self.rect(), forward=expanded, page=True)
        self._set_gallery(expanded)
        if expanded:
            self.back.adjustSize()
            self.back.setFocus()
            self.excite(self.field.anchor, True)
        else:
            self.content.findChild(QWidget, "viewArt").setFocus()
        self.shimmer.play()
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.field.expanded:
            self.gallery(False)
            event.accept()
            return
        super().keyPressEvent(event)

    def set_motion(self, enabled):
        if self.shimmer:
            self.shimmer.finish()
        self.flight.stop()
        self.timer.stop()
        self.field.reset()
        self.target = QPointF()
        self.pointer = QPointF(-100, -100)
        self.last_emit = -2.
        if enabled and self.isVisible() and not self.window().isMinimized():
            self._tick(0.)
            self.flight.start()
        else:
            self._tick(1.)
        self.update()

    def arriving(self):
        return self.isVisible() and self.flight.state() == QAbstractAnimation.State.Running

    def resizeEvent(self, event):
        if self.shimmer:
            self.shimmer.finish()
        super().resizeEvent(event)
        self.pending.start(100)

    def showEvent(self, event):
        super().showEvent(event)
        if self.window() is not self and self._observed is not self.window():
            self._observed = self.window()
            self._observed.installEventFilter(self)
        self.pending.stop()
        self._cache()
        self.set_motion(motion_enabled())

    def hideEvent(self, event):
        if self.shimmer:
            self.shimmer.finish()
        # Minimize is temporary. A page switch really leaves the gallery.
        if self.field.expanded and not event.spontaneous():
            self._set_gallery(False)
        self.pending.stop()
        self.flight.stop()
        self.timer.stop()
        self.field.reset()
        super().hideEvent(event)

    def eventFilter(self, obj, event):
        if obj is self._observed and self.isVisible():
            kind = event.type()
            if kind in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
                self.timer.stop()
                if self.arriving():
                    self.flight.stop()
                    self._tick(1.)
            elif kind in (QEvent.Type.WindowActivate, QEvent.Type.WindowStateChange):
                self._sync_timer()
            elif kind == QEvent.Type.DevicePixelRatioChange:
                self.pending.start(100)
        return False

    def excite(self, point: QPointF, burst: bool = False) -> None:
        """Only exposed artwork receives pointer responses. Child controls own their events."""
        if not self.field.level or not motion_enabled() or self.window().isMinimized():
            return
        self.target = QPointF(point.x()/max(1, self.width())-.5, point.y()/max(1, self.height())-.5)
        if not burst and ((self.pointer-point).manhattanLength() < 7 or self.seconds-self.last_emit < .024):
            return
        self.last_emit = self.seconds
        self.pointer = QPointF(point)
        self.field.emit(self.seconds, point, burst)
        if not self.timer.isActive():
            self._sync_timer()
        # Coalesce pointer movement with a single animation tick.
        if burst or not self.timer.isActive():
            self._damage()

    def mouseMoveEvent(self, event):
        self.excite(event.position())
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.excite(event.position(), True)
        super().mousePressEvent(event)

    def leaveEvent(self, event):
        self.target = QPointF()
        super().leaveEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            if self.image.isNull():
                p.fillRect(self.rect(), QColor("#f4fcfb"))
                return
            if self.scene_key and self.scene_key[:2] == (self.width(), self.height()):
                p.drawPixmap(0, 0, self.image)
            else:
                p.drawPixmap(self.rect(), self.image)
            if self.field.level and motion_enabled():
                p.setClipRegion(QRegion(self.rect()) - self._control_area())
                self.field.paint(p, self.width(), self.height(), self.seconds, (1-self.phase)**3)
