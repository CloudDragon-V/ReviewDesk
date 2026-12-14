"""Edit opt-in project context and reuse applied requests from the native workbench."""

from functools import partial

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QListWidget,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.project_memory import FIELD_LIMIT, get_memory, save_memory

from .generation_widgets import OperationDialog, button, label, reader


class MemoryDialog(OperationDialog):
    """Persist settings only on Save, using the version read with the history."""

    def __init__(self, host):
        super().__init__(host, 'memoryDialog', '项目记忆')
        screen = self.screen().availableGeometry()
        self.resize(min(850, int(screen.width() * .94)), min(590, int(screen.height() * .91)))
        self.revision_id = host.context()['revision_id']
        self.saved = False
        self.memory = None
        self.on_continue = host.append_requirement
        self.body.addWidget(label('项目记忆', 'heading'))
        self.body.addWidget(label('设置保存在本机，属于当前项目。请勿填写密钥、个人资料或真实账号。', 'muted'))
        split = QSplitter()
        left, right = QWidget(), QWidget()
        form, history = QVBoxLayout(left), QVBoxLayout(right)
        self.requirements = QPlainTextEdit()
        self.requirements.setObjectName('memoryRequirements')
        self.requirements.setPlaceholderText('例如，金额计算以分为单位，展示时保留两位小数。')
        self.conventions = QPlainTextEdit()
        self.conventions.setObjectName('memoryConventions')
        self.conventions.setPlaceholderText('例如，保持公共接口兼容，使用标准库。')
        for title, field in [('业务要求', self.requirements), ('开发约定', self.conventions)]:
            form.addWidget(label(title))
            form.addWidget(field, 1)
            field.textChanged.connect(self._changed)
        self.counter = label('', 'muted')
        form.addWidget(self.counter)
        self.enabled = QCheckBox('生成时附带项目记忆')
        self.enabled.setObjectName('memoryEnabled')
        self.enabled.toggled.connect(self._changed)
        form.addWidget(self.enabled)
        form.addWidget(label('启用后，以上内容和最近三条已应用需求的摘要会进入预览。确认生成后随上下文发送给所选模型。', 'muted'))
        history.addWidget(label('最近已应用的需求'))
        self.list = QListWidget()
        self.list.setObjectName('memoryHistory')
        self.detail = reader('memoryHistoryDetail')
        self.detail.setPlaceholderText('应用生成的修改后，可在这里查看并继续修改。')
        self.list.currentRowChanged.connect(self._select)
        self.continue_button = button('基于这条需求继续修改', 'memoryContinue', self._continue)
        history.addWidget(self.list, 1)
        history.addWidget(self.detail, 1)
        history.addWidget(self.continue_button)
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([470, 350])
        split.setChildrenCollapsible(False)
        self.body.addWidget(split, 1)
        row = QHBoxLayout()
        row.addWidget(button('重新读取', 'memoryReload', self._reload))
        row.addStretch()
        row.addWidget(button('关闭', 'memoryClose', self.reject))
        self.save_button = button('保存项目记忆', 'memorySave', self._save, 'primary')
        row.addWidget(self.save_button)
        self.body.addLayout(row)
        self._changed()
        self.content.setEnabled(False)
        QTimer.singleShot(0, self._load)

    def _load(self):
        self.invoke(partial(get_memory, self.host.work, self.revision_id), self._display, '正在读取项目记忆…')

    def _display(self, memory):
        self.memory = memory
        self.requirements.setPlainText(memory['requirements'])
        self.conventions.setPlainText(memory['conventions'])
        self.enabled.setChecked(memory['enabled'])
        self.list.clear()
        for item in memory['history']:
            self.list.addItem(' '.join(item['text'].split())[:100])
        self.list.setCurrentRow(0)
        self._select(self.list.currentRow())
        self._changed()
        self.status.setText('已读取此项目的本机设置和最近记录。')

    def _values(self):
        return {'requirements': self.requirements.toPlainText(), 'conventions': self.conventions.toPlainText(),
                'enabled': self.enabled.isChecked()}

    def _changed(self):
        values = self._values()
        a, b = len(values['requirements']), len(values['conventions'])
        self.dirty = bool(self.memory and any(self.memory[k] != v for k, v in values.items()))
        self.counter.setText(f'业务要求 {a} / {FIELD_LIMIT} 字    开发约定 {b} / {FIELD_LIMIT} 字')
        self.save_button.setEnabled(self.dirty and max(a, b) <= FIELD_LIMIT)
        self.continue_button.setEnabled(self.list.currentRow() >= 0 and not self.dirty)
        if self.dirty:
            self.status.setText('有未保存的更改。请保存后再继续修改需求。')

    def _select(self, index):
        self.detail.clear()
        if index >= 0:
            item = self.memory['history'][index]
            self.detail.setPlainText(f"{item['text']}\n\n版本 {item['revision_id'][:8]}\n" + '\n'.join(item['paths']))
        self.continue_button.setEnabled(index >= 0 and not self.dirty)

    def _continue(self):
        item = self.memory['history'][self.list.currentRow()]
        available = {s['path'] for s in self.host.revision['sources']}
        path = next((p for p in item['paths'] if p in available), '')
        self.accept()
        self.on_continue(item['text'], path)

    def _save(self):
        def saved(memory):
            self.saved = True
            self._display(memory)
            self.status.setText('已保存到本机。已识别的敏感值会自动脱敏。')

        task = partial(save_memory, self.host.work, revision_id=self.revision_id,
                       version=self.memory['version'], **self._values())
        self.invoke(task, saved, '正在保存项目记忆…')

    def _reload(self):
        if self.dirty:
            self.confirm('重新读取', '放弃尚未保存的内容并重新读取？', '重新读取', 'memoryDiscardReload', self._load)
        else:
            self._load()

    def reject(self):
        if self.dirty and not self.busy:
            self.confirm('关闭项目记忆', '放弃尚未保存的内容？', '放弃更改', 'memoryDiscard',
                         lambda: self.done(QDialog.DialogCode.Rejected))
        else:
            super().reject()
