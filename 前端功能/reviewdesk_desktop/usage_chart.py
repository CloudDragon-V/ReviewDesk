"""Local-calendar usage bars, rendered entirely by Qt at the current display scale."""

from datetime import date
from decimal import Decimal

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .motion import motion_enabled

WEEKDAYS = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
METRICS = {
    'cny': ('预估费用', '人民币 · 元', '#70ebd9', '#497bdd'),
    'tokens': ('Token 用量', 'Token', '#83cfff', '#6b72ea'),
    'count': ('调用次数', '次', '#c6adff', '#8374ed'),
}
_CENTER = Qt.AlignmentFlag.AlignCenter
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def amount(value, *, compact=False) -> str:
    """Preserve nonzero micro-costs and never present an absent receipt as free."""
    if value is None:
        return '未知'
    number = Decimal(value)
    text = format(number, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    if compact and len(text) > 10:
        return format(number, '.3e') if number < Decimal('.00001') else format(number, '.6g')
    return text


def _number(value) -> str:
    return '未知' if value is None else f'{value:,}'


def _step(peak: Decimal, whole: bool) -> Decimal:
    """Choose four readable intervals without converting currency to float."""
    if not peak:
        return Decimal(1) if whole else Decimal('.25')
    raw = peak / 4
    if whole and raw <= 10:
        return raw.to_integral_value(rounding='ROUND_CEILING')
    unit = Decimal(1).scaleb(raw.adjusted())
    factors = (1, 2, 5, 10) if whole else (1, 2, Decimal('2.5'), 5, 10)
    return next(unit * factor for factor in factors if unit * factor >= raw)


def missing(day: dict) -> str:
    issues = []
    if day['unknown_usage']:
        issues.append(f"{day['unknown_usage']} 次用量未知")
    if day['unknown_price']:
        issues.append(f"{day['unknown_price']} 次缺少单价")
    return '  ·  '.join(issues)


def details(day: dict) -> list[str]:
    stamp = date.fromisoformat(day['date'])
    lines = [f"{stamp:%Y-%m-%d}    {WEEKDAYS[stamp.weekday()]}    ·    {day['count']:,} 次调用"]
    if not day['count']:
        return [*lines, '没有云端调用记录']
    lines.append('预估费用    ' + ('未知' if day['cny'] is None else '¥ ' + amount(day['cny'])))
    if day['usd'] is not None:
        lines.append('含美元报价的部分    $ ' + amount(day['usd']))
    lines.extend([f"Token    {_number(day['tokens'])}",
                  f"输入  {_number(day['input'])}    ·    输出  {_number(day['output'])}"])
    if note := missing(day):
        lines.append(note)
    return lines


class UsageChart(QWidget):
    """Use the entire day column for pointing, including unknown and empty days."""

    def __init__(self):
        super().__init__()
        self.setObjectName('usageChart')
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName('每日模型用量，使用左右方向键查看每天明细')
        self.setMinimumHeight(216)
        self.days = []
        self.measure = 'cny'
        self.active = -1
        self.progress = 1.
        self.notice = ''
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(320)
        self.animation.setStartValue(0.)
        self.animation.setEndValue(1.)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._advance)

    def set_data(self, days, metric, notice=''):
        self.animation.stop()
        self.measure, self.days = metric, days
        self.active = -1
        self.setAccessibleDescription('')
        self.values = [Decimal(day[metric]) if day[metric] is not None else None for day in days]
        maximum = max((v for v in self.values if v is not None), default=Decimal(0))
        self.tick = _step(maximum, metric != 'cny')
        self.notice = notice
        if days and not any(d['count'] for d in days):
            self.notice = '这一周没有云端调用记录'
        self.progress = 1.
        if maximum and self.isVisible() and motion_enabled():
            self.progress = 0.
            self.animation.start()
        self.update()

    def _advance(self, value):
        if not motion_enabled():
            self.animation.stop()
            value = 1.
        self.progress = value
        self.update()

    def hideEvent(self, event):
        self.animation.stop()
        self.progress = 1.
        self.active = -1
        super().hideEvent(event)

    def _plot(self):
        return QRectF(92, 51, self.width() - 112, self.height() - 106)

    def _select(self, index):
        if index != self.active:
            self.active = index
            self.setAccessibleDescription('\n'.join(details(self.days[index])) if index >= 0 else '')
            self.update()

    def mouseMoveEvent(self, event):
        rect = self._plot()
        pos = event.position()
        if self.days and rect.adjusted(0, -16, 0, 48).contains(pos):
            self._select(min(6, int((pos.x() - rect.left()) * 7 / rect.width())))
        else:
            self._select(-1)

    def leaveEvent(self, event):
        self._select(-1)
        super().leaveEvent(event)

    def focusOutEvent(self, event):
        self._select(-1)
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if self.days and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            delta = 1 if event.key() == Qt.Key.Key_Right else -1
            self._select((max(self.active, 0 if delta < 0 else -1) + delta) % 7)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        title, unit, top, base = METRICS[self.measure]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            frame = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.setBrush(QColor('#0b142a'))
            painter.setPen(QColor('#537ca7' if self.hasFocus() else '#243658'))
            painter.drawRoundedRect(frame, 12, 12)
            font = self.font()
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor('#ccd9f6'))
            painter.drawText(frame.adjusted(18, 0, 0, -frame.height()+38), _LEFT, f'每日{title}   /   {unit}')
            painter.setPen(QColor('#98add1'))
            painter.drawText(QRectF(0, 0, self.width()-18, 38), _RIGHT, '悬停或按 ← → 查看明细')
            plot = self._plot()
            if self.days:
                self._draw_days(painter, plot, top, base)
            if self.notice:
                painter.setPen(QColor('#c0cfea'))
                painter.drawText(plot, _CENTER, self.notice)
            if self.active >= 0:
                self._tooltip(painter, plot)

    def _draw_days(self, painter, plot, top, base):
        width = plot.width() / 7
        today = date.today().isoformat()
        for index in range(1 if self.notice else 5):
            y = plot.bottom() - plot.height() * index / 4
            painter.setPen(QPen(QColor('#243655'), 1, Qt.PenStyle.DashLine if index else Qt.PenStyle.SolidLine))
            painter.drawLine(int(plot.left()), int(y), int(plot.right()), int(y))
            painter.setPen(QColor('#95accf'))
            painter.drawText(QRectF(0, y-10, plot.left()-12, 20), _RIGHT, amount(self.tick * index, compact=True))
        for i, day in enumerate(self.days):
            left = plot.left() + i * width
            center = left + width / 2
            if i == self.active:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor('#172947'))
                painter.drawRoundedRect(QRectF(left+4, plot.top()-6, width-8, plot.height()+6), 7, 7)
            value = self.values[i]
            partial = ((self.measure == 'tokens' and day['unknown_usage'])
                       or (self.measure == 'cny' and missing(day)))
            height = 0
            if value:
                height = max(2., plot.height() * float(value / (self.tick*4)) * self.progress)
                w = min(52., width * .49)
                bar = QRectF(center-w/2, plot.bottom()-height, w, height)
                ink = QLinearGradient(bar.topLeft(), bar.bottomLeft())
                ink.setColorAt(0, QColor(top))
                ink.setColorAt(1, QColor(base))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ink)
                radius = min(height/2, 6.)
                painter.drawRoundedRect(bar, radius, radius)
            if day['count']:
                painter.setPen(QColor('#ffcf91' if partial or value is None else '#dce8ff'))
                mark = ' *' if partial and value is not None else ''
                text = amount(value, compact=True) + mark
                if value is not None and painter.fontMetrics().horizontalAdvance(text) >= width-2:
                    text = f'{value:.2e}' + mark
                painter.drawText(QRectF(left, plot.bottom()-height-21, width, 19), _CENTER, text)
            painter.setPen(QColor(top if day['date'] == today else '#d6e1f8'))
            painter.drawText(QRectF(left, plot.bottom()+6, width, 21), _CENTER, WEEKDAYS[i])
            painter.setPen(QColor('#9fb2d5'))
            painter.drawText(QRectF(left, plot.bottom()+25, width, 19), _CENTER, day['date'][5:].replace('-', '/'))

    def _tooltip(self, painter, plot):
        lines = details(self.days[self.active])
        width = max(238, max(painter.fontMetrics().horizontalAdvance(line) for line in lines) + 32)
        x = plot.left() + plot.width() * (self.active+.5) / 7
        x = max(8., x-26-width) if self.active > 3 else min(self.width()-width-8., x+26)
        rect = QRectF(x, 41, width, 20 * len(lines) + 22)
        painter.setBrush(QColor('#141f3b'))
        painter.setPen(QColor('#577297'))
        painter.drawRoundedRect(rect, 10, 10)
        for i, line in enumerate(lines):
            painter.setPen(QColor('#8ae9e1' if not i else '#edf4ff'))
            painter.drawText(QRectF(x+15, rect.y()+10+i*20, width-28, 20), _LEFT, line)
