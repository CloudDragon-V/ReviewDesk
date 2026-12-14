"""Small pre-rendered glass sprites and bounded, frame-rate independent particle paths."""

from dataclasses import dataclass
from math import atan2, cos, exp, pi, sin, tau
from random import Random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)

_TINTS = ("#fff4c5", "#affff6", "#e0c6ff", "#ffd2dc")


def _sprite(kind: str, tone: str) -> QPixmap:
    """Rasterize only once. Use white cores and colored edges for bright and dark areas."""
    dim = {"mist": 112, "spark": 88, "prism": 84, "dust": 28}[kind]
    half = dim / 2
    pix = QPixmap(dim, dim)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(half, half)
        p.scale(half, half)
        p.setPen(Qt.PenStyle.NoPen)
        glow = QRadialGradient(0, 0, 1.)
        c = QColor(tone)
        for fraction, alpha in ((0., 242), (.15, 188), (.43, 66), (.78, 18), (1., 0)):
            c.setAlpha(alpha)
            glow.setColorAt(fraction, c)
        p.setBrush(glow)
        p.drawEllipse(QPointF(), 1., 1.)
        if kind == "prism":
            corners = [QPointF(-.23, -.01), QPointF(.16, -.94), QPointF(.27, -.05), QPointF(-.13, .8)]
            for i, tint in enumerate(("#8d91e1", "#ffe5cb", "#77efd8", "#b094fd")):
                g = QLinearGradient(corners[i], corners[(i+1) % 4])
                g.setColorAt(0, QColor(tint))
                g.setColorAt(.5, QColor(tone))
                g.setColorAt(1, QColor("#ffffff"))
                p.setBrush(g)
                p.drawPolygon(QPolygonF([corners[i], corners[(i+1) % 4], QPointF(.05, .07)]))
            p.setPen(QPen(QColor("#eaffffff"), .025))
            p.drawPolyline(QPolygonF(corners + [corners[0]]))
        elif kind == "spark":
            p.setBrush(QColor("#fffefe"))
            tips = QPainterPath()
            tips.moveTo(0, -.99)
            for x, y, a, b in ((.015, -.06, .73, 0.), (.02, .055, 0., .99),
                               (-.02, .055, -.73, 0.), (-.015, -.06, 0., -.99)):
                tips.quadTo(x, y, a, b)
            p.drawPath(tips)
            p.drawEllipse(QPointF(), .088, .088)
        elif kind == "dust":
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(), .24, .24)
    return pix


@dataclass(slots=True)
class Splinter:
    """One transient shard emitted in logical coordinates, with an initial impulse."""
    start: float
    life: float
    x: float
    y: float
    vx: float
    vy: float
    spin: float
    size: float
    kind: str
    tone: int


class PrismField:
    """Depth-based drift, a travelling caustic and short, inertial pointer wakes."""

    def __init__(self):
        self.sprites = {kind: [_sprite(kind, c) for c in _TINTS]
                        for kind in ("prism", "spark", "mist", "dust")}
        self._fixed = {}
        self._ratio = 1.
        self.rng = Random(12092)
        self.stars = [(self.rng.random(), self.rng.random(), self.rng.random(),
                       self.rng.uniform(0, tau)) for _ in range(124)]
        self.pieces: list[Splinter] = []
        self.waves: list[tuple[float, float, float]] = []
        self.anchor = QPointF()
        self.level = 2
        self.expanded = False
        self.dx = self.dy = 0.

    def reset(self):
        self.waves.clear()
        self.pieces.clear()
        self.dx = self.dy = 0.

    def emit(self, now: float, point: QPointF, burst: bool) -> None:
        """Limit the live population even with a high polling-rate mouse."""
        if not self.level:
            return
        x, y = point.x(), point.y()
        if burst:
            self.waves = [*self.waves[-2:], (now, x, y)]
        count = (19 if burst else 2) * self.level
        for i in range(count):
            spin = self.rng.uniform(-4, 4)
            angle = (i + self.rng.random()) * tau / count
            speed = self.rng.uniform(65, 500) if burst else self.rng.uniform(24, 108)
            kind = "prism" if i % 6 == 0 and burst else ("spark" if i % 3 == 0 else "dust")
            self.pieces.append(Splinter(now, self.rng.uniform(.65, 1.45) * (1 if burst else .54),
                                         x, y, cos(angle)*speed, sin(angle)*speed-48, spin,
                                         self.rng.uniform(10, 29) if burst else self.rng.uniform(6, 16),
                                         kind, (i + len(self.waves)) % 4))
        del self.pieces[:-112]

    def _stamp(self, p, x, y, size, kind, tone, opacity, angle=0.):
        if opacity <= .02 or size <= .45:
            return
        pix = self.sprites[kind][tone]
        p.setOpacity(min(opacity, 1.))
        # Stationary orientations share device-size rasters. A direct blit avoids
        # paying for an affine resample for every fleck on a 4K display.
        if kind in ("dust", "mist") or (kind == "spark" and size < 54):
            pixels = max(2, round(size*self._ratio/2)*2)
            key = (kind, tone, pixels)
            tile = self._fixed.get(key)
            if tile is None:
                tile = pix.scaled(pixels, pixels, Qt.AspectRatioMode.IgnoreAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
                tile.setDevicePixelRatio(self._ratio)
                if len(self._fixed) >= 256:
                    self._fixed.clear()
                self._fixed[key] = tile
            p.drawPixmap(QPointF(x-size*.5, y-size*.5), tile)
        elif angle:
            p.save()
            p.translate(x, y)
            p.rotate(angle)
            p.drawPixmap(QRectF(-size*.5, -size*.5, size, size), pix, QRectF(pix.rect()))
            p.restore()
        else:
            p.drawPixmap(QRectF(x-size*.5, y-size*.5, size, size), pix, QRectF(pix.rect()))

    def _spindrift(self, p, w, h, t, scale):
        """Silk-thin moving light filaments just above the waterline."""
        path = QPainterPath(QPointF(.27*w, h*1.04))
        path.cubicTo(.52*w, h*(.79+.035*sin(t*.91)), .82*w, h*(.99+.035*cos(t*.72)),
                     1.06*w, h*(.48+.04*sin(t*.61)))
        fade = QLinearGradient(.32*w, h, w, h*.5)
        for pos, color in ((0., "#00adfaff"), (.27, "#98a3cffd"), (.51, "#ccffffff"),
                           (.75, "#b6fbeedc"), (1., "#00ffffff")):
            fade.setColorAt(pos, QColor(color))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for size, opacity in ((3.4, .2), (0., .86)):
            p.setOpacity(opacity)
            p.setPen(QPen(fade, size*scale))
            p.drawPath(path)
        for i in range(14*self.level):
            u = (t*(.054+.025*(i % 3))+i*.618) % 1.
            point = path.pointAtPercent(u)
            x = point.x()
            y = point.y() + scale * (i % 6) * 2.8 * sin(t*1.3+i)
            size = 22 if i % 6 == 0 else 8
            self._stamp(p, x, y, size*scale, "spark" if i % 6 == 0 else "dust", i % 4,
                        sin(u*pi) * (.62+.36*sin(t*2+i)))

    def _aurora(self, p, w, h, t, scale):
        """Sweep translucent silk across the vacant left side of the gallery only."""
        pulse = sin(t*.62)
        wave = sin(t*.47+.24)
        strands = ["#8678e7", "#3bc5ce", "#8595eb", "#e799db"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        last = None
        for i in (0, 2, 4, 6):
            d = (i-3)*.019
            air = QPainterPath(QPointF(-.03*w, (.65+.09*pulse+d)*h))
            air.cubicTo(.11*w, (.34+.075*wave-d)*h, .33*w, (.95-.17*wave+2*d)*h, .68*w, (.55+.09*pulse-d)*h)
            if i == 6:
                surface = QPainterPath(last)
                surface.connectPath(air.toReversed())
                p.setOpacity(.055)
                p.fillPath(surface, QColor("#8098ea"))
            # A hairline is much cheaper to rasterize than stroking wide gradient paths.
            p.setPen(QPen(QColor(strands[i//2]), 0.))
            p.setOpacity(.52 if i in (0, 2, 6) else .28)
            p.drawPath(air)
            if i == 0:
                last = air
            for j in range(5*self.level):
                progress = (.061*t*(1+.043*i)+i*.074+j*.38196) % 1.
                center = air.pointAtPercent(progress)
                along = center.y() + 7*scale*sin(j+t+i)
                opacity = min(1., abs(sin(progress*pi)) * 1.55)
                self._stamp(p, center.x(), along, (35 if j % 4 == 0 else 13)*scale,
                            "prism" if j % 4 == 0 else "spark", (j+i) % 4,
                            opacity*(.65+.35*cos(t*2.+j)), 38*sin(t*.8+j))
        for i in range(12*self.level):
            u, v, depth, phase = self.stars[i]
            y = (v+.056*t) % 1.
            self._stamp(p, .58*w*u+37*cos(phase+t*.74), (1.-y)*h, (12+depth*34)*scale,
                        "prism" if i % 4 == 0 else "spark", i % 4, .82*sin(y*pi), 50*sin(phase+t*.74))

    def paint(self, p: QPainter, w: int, h: int, t: float, entry: float) -> None:
        if not self.level:
            return
        ratio = min(3., p.device().devicePixelRatioF())
        if self._ratio != ratio:
            self._fixed.clear()
            self._ratio = ratio
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        scale = min(1.55, max(.72, min(w/1320, h/740)))
        self._spindrift(p, w, h, t, scale)
        if self.expanded:
            self._aurora(p, w, h, t, scale)
        # Oscillate on a torus. A fade at the wrap point prevents a visible respawn.
        for i in range(50 * self.level):
            u, v, depth, phase = self.stars[i]
            speed = .35 + depth*.9
            life = (v + t * .048 * speed + .064*entry) % 1.
            x = (.395+.66*u) * w + (27*sin(t*.6+phase)+self.dx*depth*40 - 89*entry) * scale
            y = (1-life)*h + (9*cos(t*.9+phase)+self.dy*depth*27)*scale
            alpha = min(1., life*7., (1.-life)*8.) * (.72+.26*sin(phase+2.3*t))
            if .55*w < x < .73*w and .28*h < y < .66*h:
                alpha *= .22
            if i % 15 == 0:
                self._stamp(p, x, y, (42+depth*68)*scale, "mist", i % 4, alpha*.29)
            elif i % 8 == 0:
                self._stamp(p, x, y, (19+depth*32)*scale, "prism", i % 4, alpha*.89,
                            27+49*sin(t*speed+phase))
            elif i % 5 == 0:
                self._stamp(p, x, y, (16+depth*25)*scale, "spark", i % 4, alpha, 14*sin(t+phase))
            else:
                self._stamp(p, x, y, (6+depth*12)*scale, "dust", i % 4, alpha*.97)
        # Shimmer on the illustrated prism. Its center follows the artwork's crop.
        strength = (.5+.5*cos(2.08*t-2))**5
        self._stamp(p, self.anchor.x(), self.anchor.y(), (54+49*strength)*scale, "spark", 0,
                    .2+.8*strength, 21*sin(.76*t))
        if t < 2.3:
            light = sin(t*pi/2.3)
            for i in range(11*self.level):
                u, v, depth, phase = self.stars[i]
                r = (1-exp(-1.9*t))*(40+170*depth)*scale
                x = self.anchor.x()+cos(phase+.2*t)*r
                y = self.anchor.y()+sin(phase+.2*t)*r*.78 - t*20*scale
                self._stamp(p, x, y, scale*(11+v*23), "prism" if i % 4 == 0 else "spark",
                            i % 4, light, 29*sin(phase+t))
        self.waves = [v for v in self.waves if t - v[0] < .8]
        for start, x, y in self.waves:
            age = (t - start) / .8
            r = scale*(1-(1-age)**3)*122
            p.setOpacity((1-age)**2*.88)
            g = QLinearGradient(x-r, y, x+r, y)
            g.setColorAt(0, QColor("#9782ff"))
            g.setColorAt(.45, QColor("#ffffff"))
            g.setColorAt(1, QColor("#8ffff7"))
            p.setPen(QPen(g, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(x, y), r, r)
            self._stamp(p, x, y, (1-age)*145, "spark", 2, (1-age)**3, age*40)
        self.pieces = [s for s in self.pieces if t-s.start < s.life]
        for s in self.pieces:
            dt = t - s.start
            decay = 1. - dt / s.life
            drag = (1 - exp(-2.2*dt)) / 2.2
            x, y = s.x + drag*s.vx, s.y + drag*s.vy + 55*dt*dt
            rotation = 0 if s.kind == "dust" else 57*s.spin*dt + atan2(s.vy, s.vx)*57
            self._stamp(p, x, y, s.size*(.3+.7*decay), s.kind, s.tone, decay**.8, rotation)
        p.restore()
