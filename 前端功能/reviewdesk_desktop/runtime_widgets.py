"""Modal safeguards shared by the native execution and acceptance windows."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QDialog, QMessageBox

from .generation_widgets import label


def confirm_run(parent, name, text, yes, no, *, allow_trust=False, caption='确认运行'):
    """Only interactive runs can grant temporary trust. Acceptance always asks."""
    box = QMessageBox(parent)
    box.setObjectName(name)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle('确认在本机运行')
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text + '\n\n程序以当前用户权限运行，可读写文件并访问网络。只运行你信任的代码。')
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    accept = box.button(QMessageBox.StandardButton.Yes)
    accept.setText(caption)
    trust = QCheckBox('本次会话信任此项目及当前解释器') if allow_trust else None
    if trust:
        trust.setObjectName('runTrust')
        box.setCheckBox(trust)
    accept.setObjectName(name + 'Yes')
    box.button(QMessageBox.StandardButton.No).setText('取消')
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setEscapeButton(QMessageBox.StandardButton.No)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.finished.connect(lambda _: yes(bool(trust and trust.isChecked())) if box.clickedButton() is accept else no())
    box.open()


class RuntimeDialog(QDialog):
    """Keep the owning dialog alive until the private action has settled."""

    def __init__(self, host, name: str, title: str):
        super().__init__(host)
        self.host = host
        self.setObjectName(name + 'Dialog')
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        area = self.screen().availableGeometry()
        self.resize(min(1080, int(area.width() * .92)), min(745, int(area.height() * .9)))
        context = host.context()
        self.revision_id = context['revision_id']
        self.paths = [file['path'] for file in host.revision['sources'] if file['path'].lower().endswith('.py')]
        self.entry = context.get('active_path') or ('main.py' if 'main.py' in self.paths else next(iter(self.paths), ''))
        self.busy = False
        self.status = label('', 'muted')
        self.status.setObjectName(name + 'Status')
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def consent(self, name, text, yes, no):
        confirm_run(self, name, text, lambda _: yes(), no)

    def handoff(self, action):
        if not self.busy:
            self.accept()
            QTimer.singleShot(0, self.host, action)

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)
