"""Render a closed JSON shape vocabulary into a bounded local raster, without file I/O."""

import json
import math
import ntpath
import re
from pathlib import PurePosixPath

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QImageWriter,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import QApplication

IMAGE_INSTRUCTIONS = (
    '新建 .png/.jpg/.jpeg/.webp/.bmp 图片时，new 是以下格式的 JSON 字符串（在外层正确转义），'
    '只用图元，禁止代码、路径引用、网址和 Base64。示例 '
    '{"width":512,"height":320,"background":["#091729","#512B9A"],"shapes":['
    '{"type":"rect","x":20,"y":20,"w":220,"h":140,"radius":16,"fill":"#405999"},'
    '{"type":"circle","cx":100,"cy":90,"r":38,"fill":"#37ECF7"},'
    '{"type":"text","x":50,"y":235,"text":"你好","size":32,"fill":"#FFFFFF"}]}。'
    '宽高各 1–4096 整数，总像素不超过 8388608。最多 256 个图元，坐标从左上起，完全放入画布。'
    '颜色 #RRGGBB 或 #RRGGBBAA，background、fill 可为双色数组（左上到右下渐变）。'
    'rect 可省 radius；另支持 ellipse(cx,cy,rx,ry)、polygon(points 为 3–64 对 [x,y])，'
    '均需 fill，可加 stroke、strokeWidth(1–64)。line(x1,y1,x2,y2) 与 polyline(points) 需 stroke。'
    'text 的 x,y 为左上角，单行最多 160 字，size 为 6–256 整数，可加 bold 布尔值。'
)

_OUTPUTS = {"png", "jpg", "jpeg", "webp", "bmp"}
_FIELDS = {
    "rect": {"x", "y", "w", "h", "radius"},
    "circle": {"cx", "cy", "r"},
    "ellipse": {"cx", "cy", "rx", "ry"},
    "line": {"x1", "y1", "x2", "y2"},
    "polygon": {"points"},
    "polyline": {"points"},
    "text": {"x", "y", "size", "text", "bold", "fill"},
}


def _unique(pairs: list[tuple]) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("图片描述存在重复字段。")
    return dict(pairs)


def _number(value: object, low: float, high: float) -> float:
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not low <= value <= high or not math.isfinite(value)):
        raise ValueError("绘图坐标或尺寸无效，请检查是否超出画布范围。")
    return float(value)


def _integer(value: object, high: int, low: int = 1) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"尺寸需要是 {low} 到 {high} 的整数。")
    return value


def _color(value: object) -> QColor:
    if not isinstance(value, str) or not re.fullmatch(r"#[\da-fA-F]{6}(?:[\da-fA-F]{2})?", value, re.ASCII):
        raise ValueError("颜色需要是 #RRGGBB 或 #RRGGBBAA。")
    color = QColor(value[:7])
    if len(value) == 9:
        color.setAlpha(int(value[7:], 16))
    return color


def _brush(value: object, bounds: QRectF) -> QBrush:
    if isinstance(value, list) and len(value) == 2:
        gradient = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        gradient.setColorAt(0, _color(value[0]))
        gradient.setColorAt(1, _color(value[1]))
        return QBrush(gradient)
    return QBrush(_color(value))


def _shape(painter: QPainter, data: dict, width: int, height: int) -> None:
    kind = data.get("type") if isinstance(data, dict) else None
    if not isinstance(kind, str) or kind not in _FIELDS:
        raise ValueError("未支持的图元类型。")
    allowed = _FIELDS[kind] | {"type"}
    if kind != "text":
        allowed.update(("stroke", "strokeWidth"))
        if kind not in ("line", "polyline"):
            allowed.add("fill")
    if data.keys() - allowed:
        raise ValueError("图元包含未支持的字段。")

    def point(x: object, y: object) -> QPointF:
        return QPointF(_number(x, 0, width), _number(y, 0, height))

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if kind in ("line", "polyline") or "stroke" in data or "strokeWidth" in data:
        pen = QPen(_color(data.get("stroke")))
        pen.setWidthF(_number(data.get("strokeWidth", 1), 1, 64))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
    fill = data.get("fill")
    if kind == "line":
        painter.drawLine(point(data.get("x1"), data.get("y1")), point(data.get("x2"), data.get("y2")))
    elif kind in ("polygon", "polyline"):
        pairs = data.get("points")
        if (not isinstance(pairs, list) or not (3 if kind == "polygon" else 2) <= len(pairs) <= 64
                or any(not isinstance(p, list) or len(p) != 2 for p in pairs)):
            raise ValueError("请提供 2 至 64 个坐标对，多边形至少需要 3 个。")
        polygon = QPolygonF([point(x, y) for x, y in pairs])
        if kind == "polygon":
            painter.setBrush(_brush(fill, polygon.boundingRect()))
            painter.drawPolygon(polygon)
        else:
            painter.drawPolyline(polygon)
    elif kind in ("circle", "ellipse"):
        center = point(data.get("cx"), data.get("cy"))
        rx = _number(data.get("r" if kind == "circle" else "rx"), .01, min(center.x(), width - center.x()))
        ry = _number(data.get("r" if kind == "circle" else "ry"), .01, min(center.y(), height - center.y()))
        painter.setBrush(_brush(fill, QRectF(center.x() - rx, center.y() - ry, rx * 2, ry * 2)))
        painter.drawEllipse(center, rx, ry)
    elif kind == "rect":
        p = point(data.get("x"), data.get("y"))
        w = _number(data.get("w"), .01, width - p.x())
        h = _number(data.get("h"), .01, height - p.y())
        radius = _number(data.get("radius", 0), 0, min(w, h) / 2)
        rect = QRectF(p.x(), p.y(), w, h)
        painter.setBrush(_brush(fill, rect))
        painter.drawRoundedRect(rect, radius, radius)
    else:
        p = point(data.get("x"), data.get("y"))
        text, bold = data.get("text"), data.get("bold", False)
        if (not isinstance(text, str) or not 1 <= len(text) <= 160 or not text.isprintable()
                or not isinstance(bold, bool)):
            raise ValueError("文字需要是单行可打印文本，最多 160 个字符。")
        font = QFont(["Microsoft YaHei UI", "Segoe UI", "Arial"])
        font.setBold(bold)
        font.setPixelSize(_integer(data.get("size"), 256, 6))
        painter.setFont(font)
        metrics = QFontMetricsF(font, painter.device())
        rect = QRectF(p.x(), p.y(), metrics.horizontalAdvance(text), metrics.height())
        if rect.right() > width or rect.bottom() > height:
            raise ValueError("文字超出画布，请缩小字号或移动文字。")
        painter.setPen(QPen(_brush(fill, rect), 1))
        painter.drawText(QPointF(p.x(), p.y() + metrics.ascent()), text)


def render_image(path: str, spec: str) -> bytes:
    """Validate model-supplied shapes and return encoded bytes for an explicit later save."""
    application = QApplication.instance()
    if application is None or not isinstance(application, QApplication):
        raise ValueError("请在桌面工作台中生成图片。")
    if (not isinstance(path, str) or len(path) > 1024 or "\\" in path or ":" in path
            or any(not p or p.startswith(".") or ntpath.isreserved(p) for p in path.split("/"))):
        raise ValueError("请使用项目内的图片相对路径。")
    kind = PurePosixPath(path).suffix[1:].lower()
    if kind not in _OUTPUTS:
        raise ValueError("可生成 PNG、JPEG、WebP、BMP 图片。")
    if not isinstance(spec, str) or len(spec) > 131072:
        raise ValueError("图片 JSON 描述过长或无效。")
    try:
        data = json.loads(spec, object_pairs_hook=_unique)
    except (RecursionError, ValueError):
        raise ValueError("图片描述需要是有效 JSON，字段不能重复。") from None
    if not isinstance(data, dict) or set(data) != {"width", "height", "background", "shapes"}:
        raise ValueError("图片描述仅需 width、height、background、shapes。")
    width, height = _integer(data["width"], 4096), _integer(data["height"], 4096)
    shapes = data["shapes"]
    if width * height > 8_388_608 or not isinstance(shapes, list) or len(shapes) > 256:
        raise ValueError("图片最多 8388608 像素、256 个图元。")
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise ValueError("无法分配图片内存，请减小画布。")
    image.fill(Qt.GlobalColor.white if kind in ("jpg", "jpeg", "bmp") else Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, width, height)
        painter.fillRect(rect, _brush(data["background"], rect))
        for index, item in enumerate(shapes, 1):
            try:
                _shape(painter, item, width, height)
            except ValueError as exc:
                raise ValueError(f"第 {index} 个图元无效。{exc}") from None
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(buffer, kind.encode("ascii"))
    if kind in ("jpg", "jpeg", "webp"):
        writer.setQuality(100 if kind == "webp" else 93)
    if not writer.write(image):
        raise ValueError("当前工作台无法编码此图片格式。")
    return bytes(buffer.data().data())
