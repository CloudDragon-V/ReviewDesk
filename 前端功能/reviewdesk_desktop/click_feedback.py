"""Bounded pointer feedback across the desktop and its native child dialogs."""

import math
from typing import cast

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QComboBox,
    QLineEdit,
    QMenu,
    QMenuBar,
    QPlainTextEdit,
    QTabBar,
    QWidget,
)

from .click_sounds import DEFAULT_VOLUME, TONE_NAMES, ClickSounds
from .motion import motion_enabled

# Assign timbres by action, so repeated gestures sound consistent.
_ACTIONS = {
    "saveFile": 1, "createBlank": 3, "openFolder": 3, "importFiles": 3, "addFile": 3,
    "homeSettings": 4, "run": 5, "guided": 5, "actionExecute": 5, "viewArt": 6,
    "generate": 7, "generationSendConfirm": 7, "createPreview": 7, "openDemo": 7,
    "generationApplyConfirm": 8, "toggleAssistant": 9, "revisionChanges": 9,
}
_PRESS = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)


def _tone(widget: QWidget) -> int:
    if widget.objectName() in _ACTIONS:
        return _ACTIONS[widget.objectName()]
    if isinstance(widget, QTabBar):
        return 4
    if isinstance(widget, (QMenu, QMenuBar, QComboBox)):
        return 1
    if isinstance(widget, QAbstractButton):
        return 3 if widget.isCheckable() else 2
    if isinstance(widget.parentWidget(), QAbstractItemView):
        return 1
    return 6 if widget.objectName() == "neonSky" else 0


class _WaterRing(QWidget):
    """A small transparent surface. Qt repaints only the footprint of this click."""

    def __init__(self, parent: QWidget, center: QPointF, light: bool, compact: bool):
        super().__init__(parent)
        self.setObjectName("pointerRipple")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName("")
        self.limit = 39 if compact else 74
        span = self.limit + 6
        self.setGeometry(round(center.x()) - span, round(center.y()) - span, span * 2, span * 2)
        self.light = light
        self.phase = 0.
        self.flow = QVariantAnimation(self)
        self.flow.setDuration(380 if compact else 560)
        self.flow.setStartValue(0.)
        self.flow.setEndValue(1.)
        self.flow.valueChanged.connect(self._frame)
        self.flow.finished.connect(self.finish)
        self.show()
        self.raise_()
        self.flow.start()

    def finish(self) -> None:
        self.flow.stop()
        self.hide()
        self.deleteLater()

    def _frame(self, phase: float) -> None:
        if not motion_enabled() or not self.isVisible() or self.window().isMinimized():
            self.finish()
            return
        self.phase = phase
        self.update()

    def paintEvent(self, event):
        phase = self.phase
        radius = 3 + (self.limit - 3) * (1 - (1 - phase)**2.35)
        center = QPointF(self.width() / 2, self.height() / 2)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setOpacity((1 - phase)**1.55)
            glow = QRadialGradient(center, radius)
            tint = (117, 96, 212) if self.light else (106, 233, 255)
            for at, alpha in ((0., 38), (.45, 0), (.79, 9), (.935, 59), (1., 0)):
                glow.setColorAt(at, QColor(*tint, alpha))
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(center, radius, radius)
            ink = QLinearGradient(center.x()-radius, center.y()-radius, center.x()+radius, center.y()+radius)
            colors = (("#1589b8", "#7255cd", "#c14f90") if self.light else
                      ("#6df6de", "#a9ceff", "#eda5ff"))
            for at, color in zip((0., .48, 1.), colors, strict=True):
                ink.setColorAt(at, QColor(color))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ink, 1.65 - phase * .8))
            p.drawEllipse(center, radius, radius)
            if phase > .11:
                echo = radius * (.38 + phase * .5)
                p.setOpacity(.62 * (1 - phase)**1.65)
                p.setPen(QPen(ink, 1.1))
                p.drawEllipse(center, echo, echo)
            if self.limit > 40:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ink)
                p.setOpacity(min(1., 10 * phase) * (1 - phase)**1.25)
                for i in range(6):
                    angle = math.tau * i / 6 + phase * .25 + .17
                    offset = radius * (.95 if i % 2 else 1.06)
                    pos = center + QPointF(math.cos(angle), math.sin(angle)) * offset
                    p.drawEllipse(pos, 1.7, 1.7)


def _integer(settings, key: str, default: int, low: int, high: int) -> int:
    try:
        value = int(str(settings.value("feedback/" + key, default)))
        return value if low <= value <= high else default
    except ValueError:
        return default


class ClickFeedback(QObject):
    """Listen only to pointer down. Never take the mouse, consume an event or log input."""

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.audio = ClickSounds()
        self.rings: list[_WaterRing] = []
        self.ripple = bool(host.settings.value("feedback/ripple", True, type=bool))
        self.sound = bool(host.settings.value("feedback/sound", True, type=bool))
        self.tone = _integer(host.settings, "tone", -1, -1, len(TONE_NAMES)-1)
        self.volume = _integer(host.settings, "volume", DEFAULT_VOLUME, 0, 100)
        self._last = None
        self.app = cast(QApplication, QApplication.instance())
        self.app.installEventFilter(self)

    def save(self, ripple: bool, sound: bool, tone: int, volume: int) -> None:
        """Commit all controls together. Audio remains independent of reduced motion."""
        self.ripple, self.sound, self.tone, self.volume = ripple, sound, tone, volume
        for key in ("ripple", "sound", "tone", "volume"):
            self.host.settings.setValue("feedback/" + key, getattr(self, key))
        self.host.settings.sync()
        if not sound or not volume:
            self.audio.play(0, 0)
        if not ripple:
            self.clear()

    def clear(self) -> None:
        for ring in self.rings.copy():
            ring.finish()
        self.rings.clear()

    def close(self) -> None:
        self.app.removeEventFilter(self)
        self.clear()
        self.audio.close()

    def _discard(self, ring):
        if ring in self.rings:
            self.rings.remove(ring)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonRelease:
            self._last = None
        if kind not in _PRESS or not isinstance(watched, QWidget) or not isinstance(event, QMouseEvent):
            return False
        if event.button() != Qt.MouseButton.LeftButton or not watched.isVisible():
            return False
        window = watched.window()
        owner = window
        while owner is not None and owner is not self.host:
            owner = owner.parentWidget()
        if owner is None:
            return False
        # Qt may propagate one click from the viewport through several ancestors.
        signature = (event.timestamp(), event.globalPosition())
        if self._last == signature:
            return False
        self._last = signature
        if not watched.isEnabled() or (isinstance(watched, QLineEdit)
                                      and watched.echoMode() != QLineEdit.EchoMode.Normal):
            return False
        if isinstance(watched, QAbstractButton) and not window.property("pointerFeedback"):
            window.setProperty("pointerFeedback", True)
        if self.sound and self.volume and not window.property("soundPreview"):
            index = self.tone if self.tone >= 0 else _tone(watched)
            self.audio.play(index, self.volume)
        if self.ripple and motion_enabled() and not window.isMinimized():
            while len(self.rings) >= 5:
                self.rings.pop(0).finish()
            point = watched.mapTo(window, event.position())
            light = window is self.host and self.host.stack.currentIndex() == 0
            compact = isinstance(watched, QLineEdit) or isinstance(watched.parentWidget(), QPlainTextEdit)
            ring = _WaterRing(window, point, light, compact)
            self.rings.append(ring)
            ring.destroyed.connect(lambda: self._discard(ring))
        return False
