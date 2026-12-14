"""Weekly cloud usage, loaded from local receipts without contacting a provider."""

from datetime import date, timedelta
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.usage_chart import weekly_usage
from shiboken6 import isValid

from .generation_widgets import button, label
from .usage_chart import METRICS, UsageChart, amount, missing


def current_week() -> date:
    today = date.today()
    return today - timedelta(days=today.weekday())


class Metric(QPushButton):
    """A keyboard-accessible metric selector with a persistent weekly total."""

    def __init__(self, metric):
        super().__init__()
        title, _, top, _ = METRICS[metric]
        self.setObjectName('usage' + metric.title())
        self.setAutoDefault(False)
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(f"""
            QPushButton {{background:#101c36; border:1px solid #2a3a5e; border-radius:10px; padding:0;}}
            QPushButton:hover, QPushButton:focus {{border-color:#748cb4;}}
            QPushButton:checked {{border-color:{top}; background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                stop:0 #1b3452, stop:1 #121e3c);}}
            QLabel {{color:#a9bfde; font-size:12px; background:transparent;}}
            QLabel#total {{color:{top}; font-size:22px; font-weight:650;}}
        """)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 9, 16, 9)
        box.setSpacing(1)
        self.caption = label(title)
        self.value = label('—')
        self.value.setObjectName('total')
        self.note = label()
        for item in (self.caption, self.value, self.note):
            item.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            item.setWordWrap(False)
            item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            box.addWidget(item)
        self.setMinimumHeight(92)

    def update_value(self, text, note):
        self.value.setText(text)
        self.note.setText(note)
        self.setAccessibleName(f'{self.caption.text()} {text} {note}')


class UsagePanel(QWidget):
    """Only the latest week and model request may update a still-open dialog."""

    def __init__(self, host, *, autoload=True):
        super().__init__()
        self.host = host
        self.monday = current_week()
        self.measure = 'cny'
        self.report = None
        self.serial = 0
        self.setObjectName('usagePanel')
        box = QVBoxLayout(self)
        box.setContentsMargins(17, 15, 17, 11)
        box.setSpacing(12)
        tools = QHBoxLayout()
        self.period = label('', 'heading')
        self.period.setObjectName('usagePeriod')
        self.period.setWordWrap(False)
        self.previous = button('上周', 'usagePrevious', lambda: self.load(self.monday - timedelta(weeks=1)))
        self.today = button('本周', 'usageCurrent', lambda: self.load(current_week()))
        self.next = button('下周', 'usageNext', lambda: self.load(self.monday + timedelta(weeks=1)))
        for field in (self.period, self.previous, self.today, self.next):
            tools.addWidget(field)
        tools.addStretch()
        self.model = QComboBox()
        self.model.setAccessibleName('按模型筛选')
        self.model.setObjectName('usageModel')
        self.model.addItem('全部模型', '')
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumWidth(205)
        self.model.currentIndexChanged.connect(lambda: self.load(self.monday))
        tools.addWidget(self.model)
        box.addLayout(tools)
        group = QButtonGroup(self)
        self.metrics = {}
        line = QHBoxLayout()
        line.setSpacing(10)
        for key in METRICS:
            card = Metric(key)
            self.metrics[key] = card
            card.clicked.connect(partial(self.select, key))
            group.addButton(card)
            line.addWidget(card, 1)
        self.metrics['cny'].setChecked(True)
        box.addLayout(line)
        self.chart = UsageChart()
        box.addWidget(self.chart, 1)
        self.notice = label('', 'muted')
        self.notice.setObjectName('usageNotice')
        box.addWidget(self.notice)
        if autoload:
            self.load(self.monday)

    def load(self, monday):
        current = current_week()
        self.monday = min(current, monday)
        self.next.setEnabled(self.monday < current)
        self.period.setText(f"{self.monday:%Y.%m.%d}  –  {self.monday + timedelta(days=6):%Y.%m.%d}")
        self.serial += 1
        self.report = None
        serial = self.serial
        self._clear('正在汇总本机回执…')
        model = self.model.currentData() or ''

        def show(data):
            if not isValid(self) or serial != self.serial:
                return
            self.report = data
            with QSignalBlocker(self.model):
                self.model.clear()
                self.model.addItem('全部模型', '')
                for name in sorted(set(data['models']) | ({model} if model else set())):
                    self.model.addItem(name, name)
                self.model.setCurrentIndex(max(0, self.model.findData(model)))
            self._summary(data['total'])
            self.select(self.measure)

        def failed(message):
            if isValid(self) and serial == self.serial:
                self._clear('未能读取回执，可重新选择周次重试。')
                self.notice.setText(str(message)[:150])

        self.host.async_call(partial(weekly_usage, self.host.work, self.monday, model), show, failed)

    def _clear(self, message):
        for card in self.metrics.values():
            card.update_value('—', '')
        self.chart.set_data([], self.measure, message)
        self.notice.clear()

    def select(self, metric, *_):
        self.measure = metric
        if self.report:
            self.chart.set_data(self.report['days'], self.measure)

    def _summary(self, total):
        n = total['count']
        cost = '未知' if total['cny'] is None else '¥ ' + amount(total['cny'], compact=True)
        self.metrics['cny'].update_value(cost if n else '—', '仅含已知金额' if missing(total) else '人民币 · 按调用时单价')
        tokens = '未知' if total['tokens'] is None else f"{total['tokens']:,}"
        parts = (f"输入 {total['input']:,}   /   输出 {total['output']:,}"
                 if total['tokens'] is not None else '暂无已知用量')
        self.metrics['tokens'].update_value(tokens if n else '—', parts)
        known = n - total['unknown_usage']
        self.metrics['count'].update_value(f'{n:,}', f'已返回用量 {known:,} 次')
        note = missing(total)
        self.notice.setText(f'* {note}。费用和 Token 仅汇总已知值。' if note
                            else '金额根据已记录的用量与单价估算，实际费用以服务商账单为准。')
        self.notice.setStyleSheet('color:#ffcf91' if note else '')
