"""Inspect the exact binary image or tabular values approved for publication."""

import json
from pathlib import PurePosixPath

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLabel,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.action_checks import supports_reuse
from reviewdesk.generation_resources import IMAGE_SUFFIXES
from reviewdesk.generation_workflow import preview_bytes

from .generation_widgets import label


class ArtifactPreview(QWidget):
    """Keep drawing specifications available in the diff without showing JSON as an image."""

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.note = label()
        layout.addWidget(self.note)
        self.pages = QStackedWidget()
        self.image = QLabel()
        self.image.setObjectName('generatedImage')
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(1, 1)
        self.table = QTableWidget()
        self.table.setObjectName('generatedTable')
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet('QTableWidget {background: #0c152a; color: #e0edff; gridline-color: #293957;}'
                                 'QHeaderView::section {background:#172745;color:#9cece6;padding:5px;}')
        self.pages.addWidget(self.image)
        self.pages.addWidget(self.table)
        layout.addWidget(self.pages, 1)
        self.original = QPixmap()

    def show_file(self, work, proposal: dict, edit: dict) -> None:
        path = edit['path']
        self.original = QPixmap()
        self.image.clear()
        self.table.clear()
        self.pages.setCurrentWidget(self.image)
        self.note.setText(path)
        try:
            raw = preview_bytes(work, proposal['proposal_id'], path)
        except ValueError as exc:
            self.image.setText(str(exc))
            return
        if PurePosixPath(path).suffix.lower() in IMAGE_SUFFIXES:
            if not self.original.loadFromData(raw):
                self.image.setText('图片预览不可用，请重新生成。')
                return
            self.note.setText(f'{path}    ·    {self.original.width()} × {self.original.height()} px'
                              f'    ·    {len(raw):,} 字节')
            self._fit()
        else:
            rows = json.loads(edit['after'])
            fields = list(rows[0])
            limit = min(200, 5000 // len(fields))
            self.table.setColumnCount(len(fields))
            self.table.setRowCount(min(len(rows), limit))
            self.table.setHorizontalHeaderLabels(fields)
            for r, row in enumerate(rows[:limit]):
                for c, key in enumerate(fields):
                    value = row[key]
                    self.table.setItem(r, c, QTableWidgetItem('' if value is None else str(value)))
            self.pages.setCurrentWidget(self.table)
            self.table.resizeColumnsToContents()
            for column in range(len(fields)):
                self.table.setColumnWidth(column, max(90, min(360, self.table.columnWidth(column))))
            self.note.setText(f'{path}    ·    {len(rows)} 行 × {len(fields)} 列    ·    {len(raw):,} 字节'
                              + (f'    ·    仅预览前 {limit} 行' if len(rows) > limit else ''))

    def _fit(self) -> None:
        if not self.original.isNull():
            size = self.image.size().boundedTo(self.original.size())
            self.image.setPixmap(self.original.scaled(size, Qt.AspectRatioMode.KeepAspectRatio,
                                                      Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


def describe_actions(plan: dict) -> str:
    """Describe requested actions without granting authority or relying on the model's summary."""
    intro = '确认执行后将按顺序安装依赖、运行程序、检查输出文件。'
    if supports_reuse(plan):
        if plan.get('reuse', True):
            intro = ('默认先检查本地数据。文件条数与指定的唯一字段均达标时，跳过安装和整个脚本。'
                     '未全部达标时按计划执行。需要重新采集时可在确认窗口取消勾选。')
        else:
            intro += '默认不复用本地结果，可在确认窗口切换。'
    lines = [intro, '',
             '运行入口    ' + plan['entry'], '安装依赖    ' + ('、'.join(plan['packages']) or '无'),
             '', '声明的数据来源', *(plan['urls'] or ['未声明']), '', '输出验收']
    for check in plan['checks']:
        line = check['path']
        if check.get('count') is not None:
            line += f"    ·    {check['count']} 条"
        if check.get('unique'):
            line += f"    ·    {check['unique']} 唯一"
        lines.append(line)
    if not plan['checks']:
        lines.append('检查进程是否正常退出，未指定文件验收条件。')
    lines.extend(['', '执行程序将使用当前用户权限，实际网络访问不受声明网址限制。',
                  '只点「应用修改」就只保存文件。安装依赖与运行需另行确认。'])
    return '\n'.join(lines)
