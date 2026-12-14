"""Convert an open document to a new, previewed project file."""

import base64
from functools import partial
from pathlib import PurePosixPath

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit
from reviewdesk import file_conversion, project_files
from reviewdesk.analysis import PYTHON_SUFFIXES
from reviewdesk.generation_resources import (
    IMAGE_SUFFIXES,
    SUPPORTED_NAMES,
    SUPPORTED_SUFFIXES,
    TABLE_SUFFIXES,
)
from reviewdesk.table_exports import export_table

from .editor import utf8_copy
from .generation_widgets import OperationDialog, button, label, reader

POPULAR = ('.json', '.csv', '.xlsx', '.tsv', '.jsonl', '.sqlite', '.py', '.pyw', '.pyi', '.ipynb',
           '.xml', '.toml', '.yaml', '.txt', '.md', '.html')
FORMATS = (*POPULAR, *sorted((SUPPORTED_SUFFIXES | TABLE_SUFFIXES) - set(POPULAR)), *sorted(SUPPORTED_NAMES))


def _prepare(path: str, text: str, target: str) -> tuple[bytes | str, str]:
    if PurePosixPath(target).suffix.lower() in TABLE_SUFFIXES:
        return export_table(path, text, target)
    content = file_conversion.convert_text(path, text, target)
    return content, content


def target_picker(name: str, *, generation: bool = False) -> QComboBox:
    """Share the file-type catalog between local conversion and model instructions."""
    widget = QComboBox()
    widget.setObjectName(name)
    widget.setAccessibleName('目标格式')
    widget.setMaxVisibleItems(16)
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(9)
    if generation:
        widget.addItem('按需求选择', '')
        for suffix in sorted(IMAGE_SUFFIXES):
            widget.addItem(suffix, suffix)
    for suffix in FORMATS:
        widget.addItem(suffix, suffix)
    return widget


class ConversionDialog(OperationDialog):
    """Never overwrite the original or silently change the source's callers."""

    def __init__(self, host):
        super().__init__(host, 'conversionDialog', '转换文件格式')
        self.resize(810, 550)
        self.path = host.active_path()
        self.revision_id = host.revision['revision_id']
        self.source = host.editors[self.path].source_text()
        self.converted: str | bytes | None = None
        self.body.addWidget(label('转换文件格式', 'heading'))
        self.body.addWidget(label(self.path + '    ·    保留原件，确认后创建新文件。', 'muted'))
        fields = QHBoxLayout()
        self.body.addLayout(fields)
        self.format = target_picker('convertFormat')
        self.filename = QLineEdit()
        self.filename.setObjectName('convertFilename')
        self.filename.setAccessibleName('新文件路径')
        self.filename.setMaxLength(512)
        fields.addWidget(label('目标格式'))
        fields.addWidget(self.format)
        fields.addWidget(label('新文件路径'))
        fields.addWidget(self.filename, 1)
        self.kind = label()
        self.body.addWidget(self.kind)
        self.viewer = reader('convertResult', code=True)
        self.viewer.setPlaceholderText('选择目标格式后，点击「预览」查看输出。')
        self.body.addWidget(self.viewer, 1)
        row = QHBoxLayout()
        self.body.addLayout(row)
        row.addWidget(button('取消', 'convertCancel', self.reject))
        if self.path in host.sources:
            row.addWidget(button('提取数据并更新引用…', 'convertExtract', self.extract))
        row.addStretch()
        row.addWidget(button('预览', 'convertPreview', self.preview))
        self.save = button('创建新文件', 'convertSave', self.save_conversion, 'primary')
        row.addWidget(self.save)
        self.format.setCurrentIndex(1 if self.path.lower().endswith('.json') else 0)
        self.format.currentIndexChanged.connect(self.choose)
        self.filename.textChanged.connect(self.invalidate)
        self.choose()

    def extract(self) -> None:
        self.reject()
        self.host.open_generation(mode='extract')

    def choose(self) -> None:
        fmt = self.format.currentData()
        source = PurePosixPath(self.path)
        target = source.with_name(fmt) if fmt in SUPPORTED_NAMES else source.with_suffix(fmt)
        if fmt in PYTHON_SUFFIXES:
            target = PurePosixPath(target.name)
        if str(target).casefold() == self.path.casefold() and fmt not in SUPPORTED_NAMES:
            target = target.with_stem(target.stem + '_copy')
        self.filename.setText(str(target))
        self.invalidate()

    def invalidate(self) -> None:
        self.converted = None
        self.save.setEnabled(False)
        self.viewer.clear()
        suffix = self.format.currentData()
        kind = ('Excel 工作簿' if suffix == '.xlsx' else 'SQLite 数据库') if suffix in TABLE_SUFFIXES else (
            file_conversion.conversion_kind(self.path, self.filename.text()))
        self.kind.setText(kind)
        self.status.setText('如需同步更新原代码的导入方式，请使用「提取数据并更新引用」。'
                            if self.path in self.host.sources else '仅在本机转换，不会把文件发给模型。')

    def preview(self) -> None:
        target = self.filename.text().strip()
        fmt = self.format.currentData()
        if (not target or (fmt in SUPPORTED_NAMES and PurePosixPath(target).name.casefold() != fmt)
                or (fmt not in SUPPORTED_NAMES and PurePosixPath(target).suffix.lower() != fmt)):
            self.status.setText('请核对目标格式与文件名。')
            return
        if fmt in PYTHON_SUFFIXES and '/' in target:
            self.status.setText('新增 Python 文件请使用项目根目录文件名。')
            return
        if target.casefold() in {p.casefold() for p in (*self.host.sources, *self.host.resources)}:
            self.status.setText('项目中已有同名文件，请换一个名称。')
            return

        def ready(result):
            self.converted, display = result
            self.viewer.setPlainText(display)
            self.save.setEnabled(True)
            self.status.setText(f'已生成预览    ·    {target}    ·    还未写入项目。')
        self.invoke(partial(_prepare, self.path, self.source, target), ready, '正在转换…')

    def save_conversion(self) -> None:
        host = self.host
        if (self.converted is None or self.revision_id != host.revision.get('revision_id') or host.drafts()
                or self.path not in host.editors or host.editors[self.path].source_text() != self.source):
            self.status.setText('项目已变化，请重新打开转换窗口。')
            return
        target = self.filename.text().strip()
        data = self.converted
        if isinstance(data, bytes):
            task = partial(project_files.create_binary, host.resource_root, target, data)
        elif self.format.currentData() in PYTHON_SUFFIXES:
            raw = base64.b64encode(utf8_copy(data)).decode('ascii')
            files = [{'path': target, 'content_base64': raw}]
            self.accept()
            host.import_job(partial(host.work.append_files, self.revision_id, files), target)
            return
        else:
            task = partial(project_files.save_file, host.resource_root, target, data, '')
        self.accept()
        host.change_resources(task)
