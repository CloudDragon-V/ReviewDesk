"""Main window coordinating native tools with the existing Python workflows."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
    QWidget,
)

from . import VERSION
from .appearance import home_screen, plain
from .click_feedback import ClickFeedback
from .editing import Editing
from .editor import CodeEditor, requirement_block
from .generation_widgets import button
from .motion import (
    ActivityLight,
    MotionStack,
    Reveal,
    animate_dialog,
    motion_enabled,
    system_motion,
)
from .pond import PondDock
from .preferences import Activity, Preferences, load_settings
from .projects import Projects
from .tasks import TaskBridge
from .workspace import build_workspace, install_commands, update_permissions

if TYPE_CHECKING:
    from .assistant_panel import AssistantPanel
    from .bottom_panel import BottomPanel
    from .navigation import ProjectTree
    from .skyline import NeonSky


class DesktopWindow(QMainWindow, Projects, Editing):
    """Keep a single active snapshot and one draft buffer per open path."""

    settings: QSettings
    bottom: BottomPanel
    assistant: AssistantPanel
    sky: NeonSky
    explorer: QWidget
    search_bar: QWidget
    search_input: QLineEdit
    sources: dict[str, dict]
    editors: dict[str, CodeEditor]
    tabs: QTabWidget
    prompt: QPlainTextEdit
    intent_label: QLabel
    intents: QListWidget
    files: ProjectTree
    file_search: QLineEdit
    versions: QComboBox
    resource_root: Path | None

    def __init__(self, work):
        super().__init__()
        self.setObjectName("desktopWindow")
        self.setWindowTitle("ReviewDesk  ·  Python 桌面工作台")
        self.work = work
        self.bridge = TaskBridge(self, work)
        self.revision = {}
        self.editable = False
        self.sources = {}
        self.resources = {}
        self.project_directories: list[str] = []
        self.resource_root = None
        self.resource_serial = 0
        self.editors = {}
        self.dialogs = set()
        self.busy = False
        self.intent_serial = self.open_serial = 0
        self.intent_timer = QTimer(self)
        self.intent_timer.setSingleShot(True)
        self.intent_timer.timeout.connect(self.scan_intents)
        load_settings(self)
        self.run_settings = {"python_executable": ""}
        self.effects = QAction("界面动效", self)
        self.effects.setCheckable(True)
        self.effects.setObjectName("motionPreference")
        enabled = bool(self.settings.value("interface/motion", system_motion(), type=bool))
        self.effects.setChecked(enabled)
        cast(QApplication, QApplication.instance()).setProperty("neonMotion", enabled)
        self.effects.toggled.connect(self.set_motion)
        self.stack = MotionStack()
        self.setCentralWidget(self.stack)
        self.stack.addWidget(home_screen(self))
        self.workspace_ready = False
        self.drawer = Reveal(self.stack)
        self.feedback = ClickFeedback(self)
        self.pond = PondDock(self)
        install_commands(self)
        update_permissions(self)
        self.activity = plain("", "taskCount")
        self.indicator = ActivityLight()
        self.statusBar().addPermanentWidget(self.indicator)
        self.bridge.activity.connect(self.indicator.set_count)
        self.position = plain("")
        self.statusBar().addPermanentWidget(self.activity)
        self.statusBar().addPermanentWidget(self.position)
        self.python_button = button("", "projectPython", self.open_interpreters)
        self.python_button.setAccessibleName("配置项目解释器")
        self.python_button.hide()
        self.statusBar().addPermanentWidget(self.python_button)
        self.statusBar().addPermanentWidget(self.pond.dock)
        self.bridge.activity.connect(lambda count: self.activity.setText(f"后台任务  {count}   " if count else ""))
        self.statusBar().showMessage("本地工作台   ·   发送模型请求和运行代码前均需确认")
        area = self.screen().availableGeometry()
        self.resize(min(1470, int(area.width() * .95)), min(920, int(area.height() * .92)))
        self.stack.currentChanged.connect(self._sync_chrome)
        self._sync_chrome(0)
        self.load_recent()

    def ensure_workspace(self) -> None:
        """Construct the editor once, when the first project starts loading."""
        if self.workspace_ready:
            return
        from .file_manager import FileActions

        self.stack.addWidget(build_workspace(self))
        self.file_actions = FileActions(self)
        self.bottom.body.setMaximumHeight(max(96, min(168, self.height() - 526)))
        self.workspace_ready = True
        update_permissions(self)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "pond"):
            self.pond.minimize(self.isMinimized())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "bottom"):
            # Keep the editor and assistant usable on compact, high-DPI displays.
            self.bottom.body.setMaximumHeight(max(96, min(168, self.height() - 526)))

    def _sync_chrome(self, index):
        self.python_button.setVisible(index == 1)
        for bar in (self.menuBar(), self.statusBar()):
            bar.setProperty("day", index == 0)
            bar.style().unpolish(bar)
            bar.style().polish(bar)
            bar.update()

    def async_call(self, fn, success, failure=None):
        self.bridge.submit(fn, success, failure or self.error)

    def job(self, fn, success, failure=None):
        self.async_call(lambda: self.bridge.job_result(fn()), success, failure)

    def lock_ui(self, locked, message=""):
        self.busy = locked
        self.stack.setEnabled(not locked)
        self.menuBar().setEnabled(not locked)
        self.statusBar().showMessage(message)

    def unlock_error(self, text):
        self.lock_ui(False)
        self.error(text)

    def error(self, text):
        box = QMessageBox(self)
        box.setWindowTitle("ReviewDesk")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(str(text)[:900])
        self.show_dialog(box)

    def show_dialog(self, dialog):
        active = QApplication.activeModalWidget()
        if active and active is not dialog and active.isVisible() and self.isAncestorOf(active):
            dialog.setParent(active, dialog.windowFlags())
        self.dialogs.add(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda _: self.dialogs.discard(dialog))
        dialog.open()
        animate_dialog(dialog)

    def set_motion(self, enabled):
        """Apply in the current workspace and save only the preference."""
        cast(QApplication, QApplication.instance()).setProperty("neonMotion", enabled)
        self.settings.setValue("interface/motion", enabled)
        self.settings.sync()
        self.stack.overlay.finish()
        self.drawer.finish()
        self.indicator.set_count(len(self.bridge.callbacks))
        if not enabled:
            self.feedback.clear()
        self.sky.set_motion(enabled)
        self.statusBar().showMessage("已开启动效" if enabled else "已关闭动效", 2600)

    def _toggle_panel(self, panel, left):
        visible = panel.isHidden()
        if not motion_enabled() or self.stack.currentIndex() != 1:
            panel.setVisible(visible)
            return
        self.stack.overlay.finish()
        origin = panel.mapTo(self.stack, QPoint(0, 0))
        if visible and not left:
            origin.setX(self.stack.width() - panel.width())
        self.drawer.capture(QRect(origin, panel.size()), forward=left == visible)
        panel.setVisible(visible)
        self.drawer.play()

    def toggle_tree(self):
        self._toggle_panel(self.explorer, True)

    def toggle_assistant(self):
        visible = self.assistant.isHidden()
        self._toggle_panel(self.assistant, False)
        self.intents.setVisible(not visible)
        self.intent_label.setVisible(not visible)

    def show_assistant(self, chat=False):
        if self.assistant.isHidden():
            self.toggle_assistant()
        self.assistant.focus_input(chat)

    def insert_intent(self, text):
        editor = self._current_editor()
        if self.busy or not self.editable or not editor or editor.isReadOnly() or editor.path not in self.sources:
            self.statusBar().showMessage("请先打开可编辑的 Python 文件。", 4000)
            return False
        try:
            block = requirement_block(text)
        except ValueError as exc:
            self.error(str(exc))
            return False
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(("\n\n" if not editor.document().isEmpty() else "") + block)
        editor.setTextCursor(cursor)
        editor.ensureCursorVisible()
        return True

    def open_feedback(self) -> None:
        """Change click sounds and animation without opening the model selector."""
        from .feedback_panel import FeedbackDialog
        self.show_dialog(FeedbackDialog(self))

    def open_settings(self):
        dialog = Preferences(self)
        if self.workspace_ready:
            dialog.accepted.connect(self.assistant.sync)
        self.show_dialog(dialog)

    def open_cloud_tools(self) -> None:
        """Keep hosted sessions and async batch operations separate from local execution."""
        from .cloud_tools import CloudTools
        if not self.busy:
            self.show_dialog(CloudTools(self))

    def open_activity(self, history=False):
        self.show_dialog(Activity(self, history=history))

    def open_actions(self) -> None:
        """Reopen the current revision's execution plan without granting consent."""
        from reviewdesk.action_checks import parse_plan

        from .action_panel import ActionDialog
        if not self.require_latest() or self.busy or self.bottom.runner.busy:
            return
        if self.drafts():
            self.statusBar().showMessage("请先处理草稿。执行计划只适用于生成时保存的版本。", 6000)
            return
        try:
            source = (self.revision["program"].get("generation") or {}).get("actions")
            plan = parse_plan(source, set(self.sources))
        except ValueError as exc:
            self.error(str(exc))
            return
        if not plan:
            self.statusBar().showMessage("该版本没有执行计划。可在需求中说明依赖、数据源和验收标准后生成。", 7000)
            return
        self.show_dialog(ActionDialog(self, plan))

    def open_conversion(self) -> None:
        """Convert the current editor document to a new project file."""
        from .conversion import ConversionDialog
        if self.require_latest() and not self.busy:
            if self.active_path() not in self.editors:
                self.statusBar().showMessage("请先打开需要转换的文本或 Python 文件。", 5000)
                return
            self.ensure_saved(lambda: self.show_dialog(ConversionDialog(self)))

    def open_generation(self, guided=False, mode="ai"):
        from .generation import GenerationDialog
        if self.require_latest():
            def preview():
                self.show_dialog(GenerationDialog(self, mode=mode, guided=guided))
            if any(draft.get("resource") for draft in self.drafts()):
                self.ensure_saved(preview)
            else:
                preview()

    def generation_applied(self, result, go_run=False):
        from .revision_changes import first_change
        self.bottom.runner.revoke()
        active = self.active_path()
        paths = result["changed_paths"]
        resources = result.get("resource_paths") or []
        # Keep the explicit "current file" run target intact when opening run options.
        target = active if active in paths or not paths else paths[0]
        if go_run and active:
            target = active
        elif resources:
            target = resources[0]
        previous = self.sources.get(target, {}).get("content", "")

        def ready():
            if target in paths and target in self.sources and target == self.active_path():
                self.locate(target, first_change(previous, self.sources[target]["content"]))
            saved = "已写回本机目录" if self.revision.get("source_path") else "已保存至工作台副本"
            names = "、".join([*resources, *(p for p in paths if p not in resources)][:3])
            self.statusBar().showMessage(f"{saved}   ·   {names}   共 {len(paths)} 个文件   ·   左侧「版本差异」查看源码", 12000)
            if go_run and result.get("actions"):
                self.open_actions()
            elif go_run:
                self.bottom.runner.configure(entry=self.active_path())
        self.load_revision(result["revision_id"], target, ready)

    def open_revision_changes(self) -> None:
        """Compare the selected saved revision with its direct predecessor."""
        from .revision_changes import RevisionChanges
        if self.busy or not self.revision:
            return
        index = self.versions.findData(self.revision["revision_id"])
        if index < 0 or index + 1 >= self.versions.count():
            self.statusBar().showMessage("这是首个版本。再次保存源码后即可比较版本差异。", 4500)
            return
        self.show_dialog(RevisionChanges(self, index))

    def open_memory(self):
        from .memory import MemoryDialog
        if self.require_latest():
            self.show_dialog(MemoryDialog(self))

    def load_project_python(self):
        """Load only the interpreter. Never persist inputs, arguments or session trust."""
        project = self.revision.get("project_id")
        key = f"python/{project}"
        path = str(self.settings.value(key, "", type=str)) if project else ""
        self.run_settings["python_executable"] = path
        self._python_label(path)

    def _python_label(self, path: str) -> None:
        """Show the project choice without executing an interpreter during project load."""
        folder = Path(path).parent
        name = folder.parent.name if folder.name.lower() == "scripts" else folder.name
        if name == self.revision.get("project_id"):
            name = "项目环境"
        if len(name) > 20:
            name = name[:17] + "…"
        self.python_button.setText(f"Python  ·  {name or '内置'}  ▾")
        self.python_button.setToolTip("配置解释器    Ctrl+Alt+Y\n" + (path or "内置 Python · 标准库"))

    def open_interpreters(self, *, on_change=None) -> None:
        """Keep interpreter changes scoped to this project across all three entry points."""
        if not self.busy and self.require_latest():
            from .interpreter_panel import InterpreterDialog
            dialog = InterpreterDialog(self)
            if on_change:
                dialog.applied.connect(on_change)
            self.show_dialog(dialog)

    def set_project_python(self, path: str):
        """Share one interpreter selection with module management and the run panel."""
        project = self.revision.get("project_id")
        if not project or self.bottom.runner.busy:
            return
        path = path.strip()
        if path != self.run_settings["python_executable"]:
            self.bottom.runner.revoke()
            self.run_settings["python_executable"] = path
            self.settings.setValue(f"python/{project}", path)
            self.settings.sync()
        self.bottom.runner.config.interpreter.setText(path)
        self._python_label(path)

    def leave(self, then):
        if self.workspace_ready and self.bottom.runner.busy:
            self.statusBar().showMessage("请先停止运行，再切换项目或版本。", 4500)
            return
        super().leave(then)

    def require_latest(self):
        if self.workspace_ready and self.bottom.runner.busy:
            self.statusBar().showMessage("请先完成或停止当前运行。", 4500)
            return False
        return super().require_latest()

    def open_run(self):
        if self.bottom.runner.busy:
            self.bottom._select(1)
        elif self.require_latest():
            self.bottom.runner.start()

    def open_modules(self):
        if self.require_latest():
            from .module_manager import ModuleDialog
            self.bottom.runner.config.commit()
            self.show_dialog(ModuleDialog(self))

    def open_pycharm(self):
        from .pycharm_link import open_project
        if self.require_latest():
            if not self.revision.get("source_path"):
                self.error("当前项目是工作台副本。请使用“打开项目文件夹”加载本机目录后再用 PyCharm 打开。")
                return
            self.ensure_saved(lambda: open_project(self))

    def open_acceptance(self):
        from .acceptance import AcceptanceDialog
        if self.require_latest():
            self.ensure_saved(lambda: self.show_dialog(AcceptanceDialog(self)))

    def open_review(self):
        from .review import ReviewDialog
        self.ensure_saved(lambda: self.show_dialog(ReviewDialog(self)))

    def open_lab(self, tab=0):
        from .lab import LabDialog
        self.ensure_saved(lambda: self.show_dialog(LabDialog(self, tab)))

    def about(self):
        QMessageBox.about(self, "关于 ReviewDesk", f"ReviewDesk 桌面端 {VERSION}\nPython 自然语言编程与代码审查\n\n"
                          "Ctrl+Alt+I 写需求    Ctrl+Enter 生成    F5 或 Shift+F10 运行\n"
                          "数据保存在当前 Windows 用户的 ReviewDesk 目录。")

    def closeEvent(self, event):
        if self.workspace_ready and self.bottom.runner.busy:
            event.ignore()
            self.statusBar().showMessage("程序仍在运行，请先停止（Ctrl+F2）再退出。", 4000)
            return
        if self.pond.saving and not self.bridge.stopped:
            event.ignore()
            self.statusBar().showMessage("鱼塘正在保存，请稍候再退出。", 3000)
            return
        if (self.busy or self.dialogs or (self.workspace_ready and self.assistant.sending)
                or self.work.pending or self.work.execution_active()):
            event.ignore()
            self.statusBar().showMessage("请等待任务完成并关闭工具窗口后退出。", 4000)
            return
        if self.drafts():
            buttons = QMessageBox.StandardButton
            answer = self.ask_leave()
            if answer != buttons.Discard:
                event.ignore()
                if answer == buttons.Save:
                    self.save_all(self.close)
                return
        if (self.prompt.toPlainText().strip() and
                QMessageBox.question(self, "需求尚未创建", "关闭会放弃首页的需求文字，确定退出？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes):
            event.ignore()
            return
        self.intent_timer.stop()
        self.drawer.finish()
        self.stack.overlay.finish()
        self.pond.close()
        self.feedback.close()
        self.bridge.shutdown()
        event.accept()
