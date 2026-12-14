"""Small, deterministic optical effects confined to a moving pane boundary."""

import math
from random import Random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)


def _seeds():
    rng = Random(921)
    return tuple((rng.uniform(.035, .965), rng.random(), rng.uniform(.65, 1.45), rng.uniform(-.12, .12),
                  rng.uniform(.65, 2.9), QColor(rng.choice(("#fafaff", "#a2fcec", "#ffdca1", "#ffacd4"))))
                 for _ in range(32))


_SHARDS = _seeds()


def _stream(x, h, amplitude, wave, spread):
    """Two joined cubic arcs. Opposite offsets make the thin filaments cross."""
    path = QPainterPath(QPointF(x - amplitude * .46 + spread, -1))
    path.cubicTo(x + amplitude * (.52 + wave) - spread * 1.3, .16*h,
                 x + amplitude * (.98 - wave) - spread, .30*h,
                 x + amplitude * .19 + spread * .48, .50*h)
    path.cubicTo(x - amplitude * (.60 - wave) + spread * 1.96, .70*h,
                 x - amplitude * .80 - spread * 1.5, .76*h,
                 x + amplitude * .54 - spread, h+1)
    return path


def _between(edge, other):
    shape = QPainterPath(edge)
    shape.connectPath(other.toReversed())
    shape.closeSubpath()
    return shape


def _dust(painter, edge, progress, strength, page, fade):
    """Taper a mix of small flecks and asymmetric facets behind the bright crest."""
    painter.setPen(Qt.PenStyle.NoPen)
    for i, (height, offset, speed, drift, size, ink) in enumerate(_SHARDS):
        if not page and i >= 13:
            break
        age = (progress * speed + offset) % 1.
        pulse = math.sin(math.pi * age)
        anchor = edge.pointAtPercent(height)
        reach = strength * (.66 + speed * .46)
        x = anchor.x() - reach * ((age + .08) ** 1.45) * (-.36 if i % 6 == 0 else 1)
        y = anchor.y() + reach * age * drift * 2
        radius = size * pulse * (1.35 if page else .77)
        painter.setOpacity(pulse * .92 * fade)
        painter.setBrush(ink)
        if i % 4:
            painter.drawEllipse(QPointF(x, y), radius * .63, radius * .63)
        else:
            s = radius * 1.55
            painter.drawPolygon(QPolygonF([QPointF(x - s, y + s*.72), QPointF(x, y - s*.54),
                                           QPointF(x + s*1.4, y - s), QPointF(x + s*.25, y + s*.4)]))


class Ribbon:
    """Geometry shared by the clipping pass, highlight and partial repaint bounds."""

    def __init__(self, w: int, h: int, progress: float, forward: bool, page: bool):
        self.progress = progress
        self.page = page
        self.forward = forward
        self.w, self.h = w, h
        self.x = progress * w
        self.fade = min(1., progress * 9., (1. - progress) * 9.)
        self.wave = math.sin(progress * math.tau) * .26
        self.strength = min(w * .14, h * .18, 104 if page else 42) * math.sin(math.pi * progress)
        self.edge = _stream(self.x, h, self.strength, self.wave, 0.)
        self.mirror = QTransform() if forward else QTransform(-1, 0, 0, 1, w, 0)

    def bounds(self):
        x = self.x if self.forward else self.w - self.x
        pad = 1.9 * self.strength + 22
        return QRectF(x-pad, 0, 2*pad, self.h).toAlignedRect()

    def paint(self, painter: QPainter, frame) -> None:
        """Draw the outgoing pixels upright in both directions, including a refracted sliver."""
        clip = QPainterPath(self.edge)
        clip.lineTo(self.w+1, self.h+1)
        clip.lineTo(self.w+1, -1)
        clip.closeSubpath()
        painter.setClipPath(self.mirror.map(clip))
        painter.drawPixmap(0, 0, frame)
        painter.setClipping(False)
        if self.fade <= 0:
            return

        gap = self.strength * .22
        trail = _stream(self.x-gap*.68, self.h, self.strength, self.wave, gap*.54)
        facet = _between(trail, self.edge)
        painter.setClipPath(self.mirror.map(facet))
        painter.setOpacity(.45 * self.fade)
        painter.drawPixmap(QPointF(gap * (.33 if self.forward else -.33), 0), frame)
        painter.setClipping(False)

        painter.setWorldTransform(self.mirror, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light = QLinearGradient(0, 0, 0, self.h)
        for at, color in ((0, "#828aff"), (.26, "#c1afff"), (.46, "#85ffe3"), (.63, "#d7efff"),
                          (.83, "#ffafd7"), (1., "#ffdfa4")):
            light.setColorAt(at, QColor(color))
        painter.setOpacity(.29 * self.fade)
        painter.fillPath(facet, light)
        secondary = _stream(self.x+gap*.25, self.h, self.strength, self.wave, -gap*.97)
        painter.setOpacity(.17 * self.fade)
        painter.fillPath(_between(self.edge, secondary), light)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for curve, width, opacity in (
            (self.edge, 24 if self.page else 15, .085), (self.edge, 9, .17), (self.edge, 3.4, .62),
            (trail, 1.05, .84), (secondary, .85, .70),
        ):
            painter.setOpacity(self.fade * opacity)
            painter.setPen(QPen(light, width))
            painter.drawPath(curve)
        painter.setOpacity(self.fade * .97)
        painter.setPen(QPen(QColor("#fcfcff"), 1.25))
        painter.drawPath(self.edge)
        if self.fade > .06:
            # A moving highlight follows the bend without a permanent particle timer.
            point = self.edge.pointAtPercent(.11 + self.progress * .76)
            painter.setPen(Qt.PenStyle.NoPen)
            for radius, opacity in ((13, .09), (6.5, .29), (2.4, .96)):
                painter.setOpacity(self.fade * opacity)
                painter.setBrush(QColor("#fff8eb"))
                painter.drawEllipse(point, radius, radius)
            _dust(painter, self.edge, self.progress, self.strength, self.page, self.fade)
