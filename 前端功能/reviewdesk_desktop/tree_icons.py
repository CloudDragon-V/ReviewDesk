"""Cached folder badges and secondary labels for the native project view."""

from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

HINT = Qt.ItemDataRole.UserRole + 2


@lru_cache(maxsize=8)
def folder_icon(kind: str) -> QIcon:
    """Small outline folders with project, package, library or test marks."""
    image = QPixmap(80, 80)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as p:
        p.scale(4, 4)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        line = QPen(QColor('#b7c4d9'), 1.25)
        line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(line)
        p.setBrush(QColor(174, 189, 214, 46))
        path = QPainterPath()
        path.moveTo(3, 3.5)
        path.lineTo(7.6, 3.5)
        path.lineTo(10.1, 6)
        path.lineTo(17, 6)
        path.quadTo(18.5, 6, 18.5, 7.5)
        path.lineTo(18.5, 15.5)
        path.quadTo(18.5, 17, 17, 17)
        path.lineTo(3, 17)
        path.quadTo(1.5, 17, 1.5, 15.5)
        path.lineTo(1.5, 5)
        path.quadTo(1.5, 3.5, 3, 3.5)
        p.drawPath(path)
        if kind == 'project':
            p.setPen(QPen(QColor('#7ba9ff'), 1.35))
            p.setBrush(QColor('#163871'))
            p.drawRoundedRect(QRectF(12, 11.5, 7, 7), 1.6, 1.6)
        elif kind == 'package':
            p.setPen(Qt.PenStyle.NoPen)
            for y, ink in ((11, '#76b2ff'), (15, '#ffd36e')):
                p.setBrush(QColor(ink))
                p.drawRoundedRect(QRectF(y-1, y, 6, 4), 1.4, 1.4)
                p.fillRect(QRectF(y+1, y+1.4, 1.2, 1.2), QColor('#142338'))
        elif kind == 'tests':
            p.setPen(QPen(QColor('#88daba'), 1.3))
            p.drawEllipse(QRectF(5, 9, 4.5, 4.5))
        elif kind == 'library':
            p.setPen(QPen(QColor('#efb773'), 1.2))
            p.drawLine(6, 9, 6, 14)
            p.drawLine(9, 9, 9, 14)
            p.drawLine(12, 9, 14, 14)
    icon = QIcon(image)
    icon.addPixmap(image, QIcon.Mode.Selected)
    return icon


class TreeLabels(QStyledItemDelegate):
    """Keep the actual file name intact and trim only the optional annotation."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        hint = index.data(HINT)
        if not hint:
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        rect = opt.widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        rect.setLeft(rect.left() + opt.fontMetrics.horizontalAdvance(opt.text) + 10)
        if rect.width() > 16:
            painter.save()
            painter.setPen(QColor('#8698b3'))
            text = opt.fontMetrics.elidedText(hint, Qt.TextElideMode.ElideRight, rect.width())
            painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            painter.restore()
