"""Small native controls shared by generation and project memory."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from .motion import NeonButton


def label(text='', kind=''):
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setText(text)
    if kind:
        widget.setProperty('kind', kind)
    return widget


def button(title, name, action, role=''):
    widget = NeonButton(title)
    widget.setObjectName(name)
    widget.setAutoDefault(False)
    if role:
        widget.setProperty('role', role)
    widget.clicked.connect(action)
    return widget


def reader(name, code=False):
    widget = QPlainTextEdit()
    widget.setObjectName(name)
    widget.setReadOnly(True)
    if code:
        widget.setFont(QFont("Consolas", 11))
        widget.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    return widget


class OperationDialog(QDialog):
    """Never allow an in-flight save or generation to disappear behind a closed dialog."""

    def __init__(self, host, name, title):
        super().__init__(host)
        self.host = host
        self.setObjectName(name)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.busy = False
        self.content = QWidget()
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.status = label('', 'muted')
        self.status.setObjectName(name + 'Status')
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(self)
        layout.addWidget(self.content, 1)
        layout.addWidget(self.status)

    def invoke(self, task, success, message, *, job=False, failure=None):
        if self.busy or not self.isVisible():
            return
        self.busy = True
        self.content.setEnabled(False)
        self.status.setText(message)

        def finish(callback, result):
            self.busy = False
            if self.isVisible():
                self.content.setEnabled(True)
                callback(result)

        def failed(text):
            self.status.setText(str(text)[:500])
            if failure:
                failure()

        run = self.host.job if job else self.host.async_call
        run(task, lambda result: finish(success, result), lambda text: finish(failed, text))

    def confirm(self, title, text, action, name, callback):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        yes = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
        yes.setObjectName(name)
        cancel = box.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.finished.connect(lambda _: callback() if box.clickedButton() is yes and self.isVisible() else None)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.open()

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)
