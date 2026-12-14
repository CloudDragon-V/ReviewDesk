"""Native read-only data views used by the review and analysis windows."""

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .generation_widgets import OperationDialog, button, label


def row(*items: QWidget | None) -> QHBoxLayout:
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for widget in items:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return layout


def choices(name: str) -> QComboBox:
    combo = QComboBox()
    combo.setObjectName(name)
    combo.setMinimumContentsLength(8)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return combo


class Rows(QAbstractTableModel):
    """Qt requests only the visible cells of a potentially large report."""

    def __init__(self, headers, render, parent):
        super().__init__(parent)
        self.headers, self.render, self.records = headers, render, []

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.records)

    def columnCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.headers)

    def headerData(self, index, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headers[index]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role == Qt.ItemDataRole.DisplayRole:
            value = self.render(self.records[index.row()])[index.column()]
            return '—' if value is None else str(value)


class Table(QTableView):
    """Select one native report row without creating a widget for every cell."""

    def __init__(self, name, headers, render, stretch=0):
        super().__init__()
        self.setObjectName(name)
        self.setModel(Rows(headers, render, self))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(max(self.fontMetrics().height() + 16, 34))
        header = self.horizontalHeader()
        header.setDefaultSectionSize(112)
        header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)

    def fill(self, rows: list[dict], index: int = 0) -> None:
        model = self.model()
        model.beginResetModel()
        model.records = rows
        model.endResetModel()
        if rows:
            self.selectRow(min(index, len(rows) - 1))

    def selected(self) -> dict | None:
        index = self.currentIndex().row()
        if 0 <= index < self.model().rowCount():
            return self.model().records[index]


class InsightsDialog(OperationDialog):
    """Bind all tabs to the same saved revision and check that identity before locating."""

    def __init__(self, host, name, title):
        super().__init__(host, name + 'Dialog', title)
        self.work = host.work
        self.context = host.context()
        self.revision_id = self.context['revision_id']
        self.paths = [source['path'] for source in host.revision['sources']]
        area = host.screen().availableGeometry()
        self.resize(min(1060, int(area.width() * .92)), min(740, int(area.height() * .9)))
        heading = label(title, 'heading')
        version = label(f"已保存版本 {self.revision_id[:8]}  ·  {len(self.paths)} 个文件", 'muted')
        self.body.addLayout(row(heading, None, version, button('关闭', 'insightsClose', self.reject)))
        if self.context['drafts']:
            self.body.addWidget(label('当前有未保存草稿。以下数据来自已保存的版本，保存后请重新打开。', 'muted'))
        self.tabs = QTabWidget()
        self.tabs.setObjectName(name + 'Tabs')
        self.body.addWidget(self.tabs, 1)
        self.started = False

    def page(self, title: str) -> QVBoxLayout:
        widget = QWidget()
        page = QVBoxLayout(widget)
        page.setSpacing(10)
        self.tabs.addTab(widget, title)
        return page

    def showEvent(self, event):
        super().showEvent(event)
        if not self.started:
            self.started = True
            QTimer.singleShot(0, self, self.initial_load)

    def locate(self, path: str, line: int = 1) -> None:
        if self.busy or path not in self.paths:
            return
        if self.host.context()['revision_id'] != self.revision_id:
            self.status.setText('版本已切换，请重新打开。')
            return
        if any(d['path'] == path for d in self.host.context()['drafts']):
            self.status.setText('目标文件有未保存的修改，行号可能已偏移，请保存后再定位。')
            return
        self.accept()
        self.host.locate(path, max(1, int(line or 1)))

    def export(self, name, producer):
        ext = Path(name).suffix
        types = {'.md': 'Markdown', '.json': 'JSON', '.zip': 'ZIP'}
        target, _ = QFileDialog.getSaveFileName(self, '导出到本机', name, f'{types[ext]} (*{ext})')
        if not target:
            return

        def write():
            payload = producer()
            Path(target).write_bytes(payload if isinstance(payload, bytes) else payload.encode('utf-8'))
            return target

        self.invoke(write, lambda path: self.status.setText('已导出到 ' + path), '正在导出…')
