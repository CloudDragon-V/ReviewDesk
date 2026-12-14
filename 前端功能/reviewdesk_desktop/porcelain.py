"""Welcome typography and a glass composer whose edges react to focus and typing."""

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QCheckBox, QSizePolicy, QWidget

from .motion import motion_enabled


class Headline(QWidget):
    """Keep a stable text layout. Only the painted glyphs move during entrance."""

    def __init__(self):
        super().__init__()
        self.setObjectName("welcomeTitle")
        self.setAccessibleName("用中文写 Python")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(68)
        self.setMaximumHeight(88)
        self.phase = 1.

    def set_phase(self, amount: float):
        phase = min(1., amount * 3.35)
        if self.phase != phase:
            self.phase = phase
            self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(min(64, int(self.height()*.73), int(self.width()*.128)))
            font.setWeight(QFont.Weight.Bold)
            p.setFont(font)
            metrics = p.fontMetrics()
            x = metrics.horizontalAdvance("用中文写")+12
            ink = QLinearGradient(x, 0, x+metrics.horizontalAdvance("Python"), self.height()*.55)
            for at, color in ((0., "#276495"), (.35, "#5364bd"), (.7, "#8c53bd"), (1., "#bf608c")):
                ink.setColorAt(at, QColor(color))
            pos = 0
            base = .5*(self.height() + metrics.ascent()-metrics.descent())
            for i, text in enumerate(["用", "中", "文", "写", "Python"]):
                lag = min(1., max(0., (self.phase-.088*i)/.648))
                rise = 1-(1-lag)**3
                p.setOpacity(rise)
                p.setPen(QPen(ink, 1) if i == 4 else QPen(QColor("#182950")))
                p.drawText(QPointF(x if i == 4 else pos, base+14*(1-rise)), text)
                pos += metrics.horizontalAdvance(text)


class Composer(QWidget):
    """Draw the light chasing the rounded border outside the native input controls."""

    def __init__(self):
        super().__init__()
        self.setObjectName("welcomeCard")
        self.phase = 1.
        self.focused = False
        self._glass = QPixmap()
        self.flare = QVariantAnimation(self)
        self.flare.setDuration(870)
        self.flare.setStartValue(0.)
        self.flare.setEndValue(1.)
        self.flare.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.flare.valueChanged.connect(self._advance)

    def _advance(self, phase):
        if not motion_enabled():
            self.flare.stop()
            phase = 1.
        self.phase = phase
        self.update()

    def eventFilter(self, widget, event):
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.focused = event.type() == QEvent.Type.FocusIn
            if self.focused and motion_enabled():
                self.flare.stop()
                self.flare.start()
            self.update()
        return False

    def hideEvent(self, event):
        self.flare.stop()
        self.phase = 1.
        super().hideEvent(event)

    def _surface(self, ratio, box):
        self._glass = QPixmap(round(self.width()*ratio), round(self.height()*ratio))
        self._glass.setDevicePixelRatio(ratio)
        self._glass.fill(Qt.GlobalColor.transparent)
        with QPainter(self._glass) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(9, 0, -1):
                p.setBrush(QColor(47, 54, 127, 2 if i > 3 else 4))
                p.drawRoundedRect(box.adjusted(-i, -i*.4, i, 5+i), 20+i, 20+i)
            fill = QLinearGradient(box.topLeft(), box.bottomRight())
            fill.setColorAt(0, QColor(255, 255, 255, 250))
            fill.setColorAt(.6, QColor(255, 255, 255, 228))
            fill.setColorAt(1., QColor(245, 248, 255, 219))
            p.setBrush(fill)
            p.drawRoundedRect(box, 20, 20)

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        box = QRectF(self.rect()).adjusted(9, 7, -9, -14)
        if (self._glass.devicePixelRatio() != ratio or self._glass.size() != self.size()*ratio):
            self._surface(ratio, box)
        with QPainter(self) as p:
            p.drawPixmap(0, 0, self._glass)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rim = QLinearGradient(box.topLeft(), box.bottomRight())
            for fraction, shade in [(0., "#6fc5cf"), (.35, "#869ce9"), (.6, "#ba97ef"), (1., "#e8a2cd")]:
                c = QColor(shade)
                c.setAlpha(216 if self.focused else 119)
                rim.setColorAt(fraction, c)
            p.setPen(QPen(rim, 1.5 if self.focused else 1.))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box, 20, 20)
            if self.phase < 1 and motion_enabled():
                path = QPainterPath()
                path.addRoundedRect(box, 20, 20)
                p.setPen(Qt.PenStyle.NoPen)
                for i in range(20):
                    spot = path.pointAtPercent((self.phase - .004*i) % 1)
                    p.setOpacity((1-i/20)*(1-self.phase**4))
                    p.setBrush(QColor("#886fe9") if i > 1 else QColor("#58d6e8"))
                    p.drawEllipse(spot, 2.8-.08*i, 2.8-.08*i)


class MotionSwitch(QCheckBox):
    """Use a native checkbox so keyboard actions and state remain accessible."""

    def __init__(self):
        super().__init__("界面动效")
        self.setObjectName("homeEffects")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(105, 32)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#5264b7" if self.isChecked() else "#969fba"))
            p.drawRoundedRect(QRectF(1, 7, 32, 18), 9, 9)
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(24 if self.isChecked() else 10, 16), 6, 6)
            p.setPen(QColor("#30436d"))
            p.drawText(QRectF(42, 0, 63, 32), Qt.AlignmentFlag.AlignVCenter, self.text())
            if self.hasFocus() and not QApplication.mouseButtons():
                p.setPen(QColor("#7069d6"))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(0, 5, 35, 22), 10, 10)
