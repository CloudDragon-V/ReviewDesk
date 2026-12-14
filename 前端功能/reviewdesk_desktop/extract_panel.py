"""Select a local Python literal and preview its dataset before applying a revision."""

from functools import partial
from pathlib import PurePosixPath

from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget
from reviewdesk import data_extraction, generation_workflow

from .generation_widgets import button, label, reader


class ExtractPanel(QWidget):
    """Build only a preview. The review dialog owns explicit write consent."""

    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        self.heading = label('', 'muted')
        body.addWidget(self.heading)
        fields = QHBoxLayout()
        self.variable = QComboBox()
        self.variable.setObjectName('extractVariable')
        self.variable.setMinimumContentsLength(10)
        self.variable.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.filename = QLineEdit()
        self.filename.setObjectName('extractFilename')
        self.filename.setMaxLength(180)
        self.format = QComboBox()
        self.format.setObjectName('extractFormat')
        for ext in ('.json', '.csv', '.tsv', '.jsonl', '.yaml', '.yml', '.toml'):
            self.format.addItem(ext[1:].upper(), ext)
        for caption, widget, stretch in [('数据变量', self.variable, 3), ('新文件名', self.filename, 4),
                                         ('格式', self.format, 1)]:
            fields.addWidget(label(caption))
            widget.setAccessibleName(caption)
            fields.addWidget(widget, stretch)
        body.addLayout(fields)
        self.info = label('')
        body.addWidget(self.info)
        self.code = reader('extractSource', code=True)
        body.addWidget(self.code, 1)
        body.addWidget(label('只提取源码中已有的数据。原来的 .py 会改为读取同目录的新文件，其他模块仍可按原方式导入。'
                             '联网补充的记录需要由程序另行保存。', 'muted'))
        row = QHBoxLayout()
        row.addWidget(button('返回编辑器', 'extractCancel', dialog.reject))
        row.addStretch()
        self.preview = button('预览文件与代码', 'extractPreview', self.prepare, 'primary')
        row.addWidget(self.preview)
        body.addLayout(row)
        self.variable.currentIndexChanged.connect(self.selected)
        self.format.currentIndexChanged.connect(self.rename)
        self.preview.setEnabled(False)

    def load(self) -> None:
        """Read the selected in-memory editor buffer without importing it."""
        host = self.dialog.host
        snapshot = self.dialog.snapshot = host.context()
        path = snapshot['active_path']
        self.heading.setText(f'{path}    ·    仅在本机分析，不调用模型，不运行项目')
        if not path or path not in host.editors:
            self.dialog.status.setText('请先打开包含数据的 Python 文件，例如 items.py。')
            return
        source = host.editors[path].source_text()
        self.code.setPlainText(source)
        self.filename.setText(PurePosixPath(path).stem + self.format.currentData())

        def show(rows):
            with QSignalBlocker(self.variable):
                self.variable.clear()
                for row in rows:
                    self.variable.addItem(row['name'], row)
                if rows:
                    self.variable.setCurrentIndex(max(0, self.variable.findText(PurePosixPath(path).stem)))
            self.selected()
            self.dialog.status.setText('尚未写入。请先核对源数据和新文件名。' if rows else
                                       '未找到可提取的静态列表或字典。函数返回、网络结果和动态表达式请用需求生成处理。')

        self.dialog.invoke(partial(data_extraction.candidates, path, source), show, '正在识别静态数据…')

    def rename(self) -> None:
        name = self.filename.text().strip()
        if name.lower().endswith(tuple(self.format.itemData(i) for i in range(self.format.count()))):
            name = name.rsplit('.', 1)[0]
        self.filename.setText(name + self.format.currentData())
        self.selected()

    def selected(self) -> None:
        row = self.variable.currentData()
        suffix = self.format.currentData()
        possible = bool(row) and suffix in row['formats']
        self.preview.setEnabled(possible)
        if row:
            line = row['line']
            note = ''
            if not possible:
                note = '    ·    这种数据结构无法按所选格式完整还原，请使用 JSON。'
            elif suffix in ('.yml', '.yaml'):
                note = '    ·    使用兼容 JSON 的 YAML 写法。'
            elif suffix == '.toml':
                note = '    ·    读取代码需要 Python 3.11 或以上。'
            self.info.setText(f"第 {line} 行    ·    共 {row['count']} 项{note}")
            self.code.setTextCursor(QTextCursor(self.code.document().findBlockByNumber(line - 1)))
            self.code.centerCursor()

    def prepare(self) -> None:
        dialog = self.dialog
        if dialog.snapshot != dialog.host.context():
            dialog.status.setText('代码已变化，请重新打开提取窗口。')
            return
        task = partial(generation_workflow.start_extraction, dialog.host.work, **dialog.snapshot,
                       name=self.variable.currentText(), suffix=self.format.currentData(),
                       filename=self.filename.text().strip())
        dialog.invoke(task, dialog._show_proposal, '正在核对数据格式、代码和文件路径…', job=True)
