"""Compact project-scoped options for the editor's embedded run console."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QToolButton,
    QWidget,
)

from .generation_widgets import label
from .navigation import icon


def recommended_entry(paths: list[str], program: dict) -> str:
    """Prefer a root script or an unambiguous, statically identified main guard."""
    names = {path.casefold(): path for path in paths}
    for name in ('main.py', '__main__.py', 'main.pyw', '__main__.pyw'):
        if name in names:
            return names[name]
    entries = {item['path'] for item in program.get('entry_points', []) if item.get('path') in paths}
    if len(entries) == 1:
        return next(iter(entries))
    return paths[0] if len(paths) == 1 else ''


def tool(title, name, action, glyph='', color='#bacbef'):
    widget = QToolButton()
    widget.setText(title)
    widget.setObjectName(name)
    if glyph:
        widget.setIcon(icon(glyph, color))
        widget.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    widget.clicked.connect(action)
    return widget


class RunConfig(QWidget):
    """Keep arguments and input only for the open project, never in desktop.ini."""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setObjectName('runOptions')
        form = QGridLayout(self)
        form.setContentsMargins(9, 1, 9, 3)
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(3)
        self.recommended = ''
        self.manual = False
        self.file = QComboBox()
        self.file.currentIndexChanged.connect(self._remember)
        self.file.activated.connect(self._remember)
        self.file.setObjectName('runEntry')
        self.file.setAccessibleName('入口文件')
        self.file.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.interpreter = QLineEdit()
        self.interpreter.setObjectName('runInterpreter')
        self.interpreter.setAccessibleName('项目解释器')
        self.interpreter.setPlaceholderText('内置 Python · 标准库')
        self.interpreter.setToolTip('指定 python.exe 完整路径，清空即用内置解释器。与模块管理共用。')
        self.interpreter.setClearButtonEnabled(True)
        self.interpreter.editingFinished.connect(self.commit)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 1800)
        self.timeout.setValue(120)
        self.timeout.setObjectName('runTimeout')
        self.timeout.setAccessibleName('运行时限')
        self.timeout.setSuffix(' 秒')
        form.addWidget(label('入口'), 0, 0)
        form.addWidget(self.file, 0, 1)
        form.addWidget(label('解释器'), 0, 2)
        form.addWidget(self.interpreter, 0, 3)
        form.addWidget(tool('配置…', 'runBrowse', self._choose), 0, 4)
        form.addWidget(self.timeout, 0, 5)
        self.args = QPlainTextEdit()
        self.stdin = QPlainTextEdit()
        for index, (field, name, title, hint) in enumerate((
            (self.args, 'runArgs', '运行参数', '参数 · 每行一个，最多 32 项'),
            (self.stdin, 'runStdin', '标准输入', '标准输入 · 按行预填，最多 64 KiB'),
        )):
            field.setObjectName(name)
            field.setAccessibleName(title)
            field.setPlaceholderText(hint)
            field.setTabChangesFocus(True)
            field.setMinimumHeight(29)
            form.addWidget(field, 1, index*3, 1, 3)
        form.setColumnStretch(1, 2)
        form.setColumnStretch(3, 3)

    def _remember(self, index):
        # Even re-selecting "current file" explicitly must survive a new recommendation.
        self.manual = not self.recommended or index > 0

    def sync(self, paths, changed):
        previous = self.file.currentData() if not changed and self.manual else None
        self.recommended = recommended_entry(paths, self.host.revision.get('program') or {})
        with QSignalBlocker(self.file):
            self.file.clear()
            if self.recommended:
                self.file.addItem(f'推荐 · {self.recommended}', self.recommended)
            self.file.addItem('当前文件', '')
            for path in paths:
                self.file.addItem(path, path)
            self.manual = previous == '' or previous in paths
            if self.manual:
                self.file.setCurrentText(previous or '当前文件')
        if changed:
            self.args.clear()
            self.stdin.clear()
            self.interpreter.setText(self.host.run_settings['python_executable'])
            self.timeout.setValue(120)
            if paths:
                runtime = self.host.work.execution().runtime_info()
                self.timeout.setRange(1, runtime.get('desktop_max_timeout_seconds', runtime['max_timeout_seconds']))
                self.timeout.setToolTip(f"运行时限。语法检查使用 Python {runtime['compile_python_version']}。")

    def commit(self):
        value = self.interpreter.text().strip()
        if self.host.revision and value != self.host.run_settings['python_executable']:
            self.host.set_project_python(value)

    def _choose(self):
        self.host.open_interpreters()

    def parameters(self):
        return (self.interpreter.text().strip(),
                [line for line in self.args.toPlainText().split('\n') if line],
                self.stdin.toPlainText(), self.timeout.value())
