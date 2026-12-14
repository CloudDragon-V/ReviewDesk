"""Project-tree commands for the desktop. Source mutations always create a revision."""
from __future__ import annotations

from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QTabBar,
    QVBoxLayout,
)
from reviewdesk import project_files
from reviewdesk.analysis import PYTHON_SUFFIXES

from .appearance import row
from .generation_widgets import button, label
from .navigation import icon
from .new_entry import CreateEntryDialog

if TYPE_CHECKING:
    from .window import DesktopWindow


def _folder(path: str) -> str:
    return path.rpartition("/")[0]


def _allowed(folder: str) -> bool:
    try:
        if folder:
            project_files._relative(folder, directory=True)
        return True
    except ValueError:
        return False


class DestinationDialog(QDialog):
    """Preview one exact destination before copying, renaming or moving anything."""

    requested = Signal(str)

    def __init__(self, host, action: str, path: str, folder: str):
        super().__init__(host)
        self.setObjectName("fileDestination")
        title = {"rename": "重命名", "move": "移动", "copy": "复制"}[action]
        self.setWindowTitle(title)
        self.resize(min(570, int(self.screen().availableGeometry().width()*.92)), 306)
        self.path = path.rstrip("/")
        self.directory = path.endswith("/")
        self.source = self.path in host.sources
        self.open_tabs = {key.casefold() for key in host.editors}
        self.existing = {key.rstrip("/").casefold() for group in
                         (host.files.nodes, host.files.folders, host.files._extras, host.editors) for key in group}
        layout = QVBoxLayout(self)
        layout.setSpacing(11)
        layout.addWidget(label(title + "   " + self.path, "heading"))
        self.folder = QComboBox()
        self.folder.setObjectName("targetFolder")
        self.folder.setEditable(True)
        self.folder.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.folder.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.folder.addItem("")
        field = self.folder.lineEdit()
        if field:
            field.setPlaceholderText("项目根目录")
        for key in sorted(host.files.folders, key=str.casefold):
            if not (self.directory and key.startswith(path)) and _allowed(key[:-1]):
                self.folder.addItem(key[:-1])
        self.folder.setEditText(folder)
        self.folder.setEnabled(action != "rename")
        row(layout, label("目标目录"), self.folder).setStretch(1, 1)
        current = PurePosixPath(self.path)
        name = current.name
        if action == "copy" and folder == _folder(self.path):
            name = current.stem + "_copy" + current.suffix
        self.name = QLineEdit(name)
        self.name.setObjectName("targetName")
        row(layout, label("新的名称"), self.name).setStretch(1, 1)
        self.preview = label("", "tag")
        self.preview.setObjectName("targetPreview")
        layout.addWidget(self.preview)
        layout.addWidget(label("文件管理不会自动改写代码中的 import 或路径引用。", "muted"))
        layout.addStretch()
        self.submit = button(title, "fileConfirm", self._apply, "primary")
        row(layout, None, button("取消", "fileCancel", self.reject), self.submit)
        self.folder.currentTextChanged.connect(self._update)
        self.name.textChanged.connect(self._update)
        self.name.returnPressed.connect(self._apply)
        self.name.setFocus()
        self.name.setSelection(0, len(name if self.directory else PurePosixPath(name).stem))
        self._update()

    def _target(self) -> str:
        folder = self.folder.currentText().replace("\\", "/")
        name = self.name.text()
        if not name.strip() or "/" in name or "\\" in name or name != name.strip():
            raise ValueError("请填写名称，目录请在上方选择。")
        path = folder + "/" + name if folder else name
        if self.directory:
            project_files._relative(path, directory=True)
            if path.casefold().startswith(self.path.casefold() + "/"):
                raise ValueError("不能把目录移入自身。")
        elif self.source:
            project_files._relative(path + ".txt")
            if Path(path).suffix.lower() not in PYTHON_SUFFIXES:
                raise ValueError("Python 源码必须保留 .py 或 .pyw 后缀。")
        else:
            project_files._relative(path)
        if self.directory and any(tab.startswith(path.casefold() + "/") for tab in self.open_tabs):
            raise ValueError("目标目录有已打开的文件，请先核对。")
        if path.casefold() in self.existing:
            raise ValueError("项目中已有该文件或目录，请换一个名称。")
        return path

    def _update(self):
        try:
            self.preview.setText("目标    " + self._target())
        except ValueError as exc:
            self.submit.setEnabled(False)
            self.preview.setText(str(exc))
        else:
            self.submit.setEnabled(True)

    def _apply(self):
        if self.submit.isEnabled():
            self.requested.emit(self._target())
            self.accept()


class FileActions(QObject):
    """Commands keep a path and revision, never a Qt row that might have been deleted."""

    def __init__(self, host: DesktopWindow):
        super().__init__(host)
        self.host = host
        self.tree = host.files
        self.clip: tuple[str, str, str] | None = None
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.moveRequested.connect(self._drop)
        for key, action in (("F2", "rename"), ("Shift+F6", "rename"), ("Ctrl+D", "copy"),
                            ("Ctrl+C", "store"), ("Ctrl+X", "cut"), ("Ctrl+V", "paste"),
                            ("Del", "delete"), ("Ctrl+Shift+C", "relative")):
            shortcut = QShortcut(QKeySequence(key), self.tree)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(partial(self.command, action))

    def selected(self) -> str | None:
        return self.tree.relative(self.tree.currentItem())

    def _menu(self, point):
        path = self.tree.relative(self.tree.itemAt(point))
        menu = self.menu(path)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.tree.viewport().mapToGlobal(point))

    def menu(self, path: str | None) -> QMenu:
        """Expose valid commands for a directory, a file or tree whitespace."""
        host = self.host
        menu = QMenu(self.tree)
        menu.setObjectName("projectFileMenu")
        revision = host.revision.get("revision_id")
        mutable = bool(host.editable and not host.busy and not host.bottom.runner.busy
                       and path is not None and _allowed(_folder(path)))
        if path is None:
            menu.addAction("此条目仅可查看名称").setEnabled(False)
            return menu
        def add(title, action, enabled=True, glyph=""):
            item = menu.addAction(title)
            item.setObjectName("tree_" + action)
            item.setEnabled(bool(enabled))
            if glyph:
                item.setIcon(icon(glyph))
            item.triggered.connect(lambda: self.command(action, path, revision))
        add("新建文件…\tAlt+Insert", "python", mutable, "add")
        add("新建目录…", "directory", mutable, "folder")
        add("新建 Python 包…", "package", mutable, "python")
        menu.addSeparator()
        if path:
            add("重命名…\tF2", "rename", mutable, "write")
            add("移动到…", "move", mutable)
            if not path.endswith("/"):
                add("创建副本…\tCtrl+D", "copy", mutable)
                add("复制\tCtrl+C", "store", mutable)
            add("剪切\tCtrl+X", "cut", mutable)
        add("粘贴到此处…\tCtrl+V", "paste", mutable and self.clip and self.clip[0] == revision)
        if path:
            add("删除空目录…\tDel" if path.endswith("/") else "删除…\tDel", "delete", mutable)
            menu.addSeparator()
            add("复制相对路径\tCtrl+Shift+C", "relative")
        add("在资源管理器中打开目录", "reveal", host.resource_root is not None, "folder")
        add("刷新项目\tCtrl+R", "refresh", mutable)
        return menu

    def _drop(self, path, folder):
        if _allowed(folder.rstrip("/")):
            self.command("move", path, destination=folder.rstrip("/"))

    def command(self, action: str, path: str | None = None, revision=None, *, destination=None):
        host = self.host
        identifier = host.revision.get("revision_id")
        if not identifier or host.busy or (revision and identifier != revision):
            return
        path = self.selected() if path is None else path
        if path is None:
            host.statusBar().showMessage("此条目仅可查看名称，请先选择项目目录。", 4000)
            return
        if host.bottom.runner.busy and action not in ("relative", "reveal"):
            host.statusBar().showMessage("请先停止运行再操作项目文件。", 4000)
            return
        folder = _folder(path)
        if action == "relative":
            QApplication.clipboard().setText(path.rstrip("/"))
            host.statusBar().showMessage("相对路径已复制", 2500)
            return
        if action == "reveal":
            self._reveal(folder)
            return
        if not host.require_latest() or not _allowed(folder):
            return
        if action in ("python", "directory", "package"):
            view = CreateEntryDialog(host, folder, action)
            view.requested.connect(partial(self._request, identifier))
            host.show_dialog(view)
            return
        if action == "refresh":
            host.refresh()
            return
        if action == "paste":
            if not self.clip or self.clip[0] != identifier:
                host.statusBar().showMessage("请先在当前项目树中复制或剪切文件。", 3500)
                return
            _, path, action = self.clip
            destination = folder
        if not path or (path.endswith("/") and action in ("store", "copy")):
            return
        if action in ("cut", "store"):
            self.clip = identifier, path, "copy" if action == "store" else "move"
            host.statusBar().showMessage("已选中 " + path + "，在目标目录按 Ctrl+V 预览。", 5000)
        elif action == "delete":
            self._confirm_delete(identifier, path)
        else:
            parent = _folder(path.rstrip("/")) if destination is None else destination
            view = DestinationDialog(host, action, path, parent)
            view.requested.connect(partial(self._request, identifier, "move" if action == "rename" else action, path))
            host.show_dialog(view)

    def _reveal(self, folder):
        root = self.host.resource_root
        if root is None:
            return
        try:
            directory = project_files._directory(root / folder)
        except (OSError, ValueError):
            self.host.statusBar().showMessage("此目录仅存在于源码快照中，打开当前项目工作目录。", 5000)
            directory = root
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _confirm_delete(self, revision, path):
        host = self.host
        message = "此操作仅删除空目录。"
        caption = "删除空目录"
        if not path.endswith("/"):
            if path in host.sources and not host.revision.get("source_path"):
                message, caption = "将从当前项目副本中移除，可在历史版本查看原文。", "从项目移除"
            else:
                message, caption = "磁盘上的文件将移入 Windows 回收站。", "移入回收站"
        box = QMessageBox(host)
        box.setObjectName("fileDelete")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle("确认删除")
        box.setText(f"{caption}    {path}\n\n{message}")
        yes = box.addButton(caption, QMessageBox.ButtonRole.DestructiveRole)
        yes.setObjectName("fileDeleteConfirm")
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.finished.connect(lambda: self._request(revision, "delete", path) if box.clickedButton() is yes else None)
        host.show_dialog(box)

    def _request(self, revision: str, action: str, path: str, value: str = ""):
        """Recheck after a modal dialog and again after any requested draft save."""
        host = self.host
        if host.busy or not host.require_latest() or host.revision.get("revision_id") != revision:
            return
        if host.bottom.runner.busy:
            host.statusBar().showMessage("请先停止运行再操作项目文件。", 4000)
            return
        if not host.resource_root:
            host.error("项目工作目录不可用，请刷新后再试。")
            return
        def affected(name):
            return name == path or (path.endswith("/") and name.startswith(path))
        if action in ("copy", "move", "delete") and any(
                affected(name) and editor.document().isModified() for name, editor in host.editors.items()):
            project = host.revision["project_id"]
            def resume():
                if host.revision.get("project_id") == project:
                    self._request(host.revision["revision_id"], action, path, value)
            host.ensure_saved(resume)
            return
        work = host.work
        root = host.resource_root
        folder = path.endswith("/")
        source = path in host.sources
        keys = tuple(host.sources)
        job = source or action == "source" or (folder and action == "move")
        focus = path
        if action == "source":
            task = partial(work.manage_source, revision, "create", path, content=value)
        elif action == "resource":
            task = partial(project_files.save_file, root, path, value, "", sources=keys)
        elif action == "mkdir":
            task = partial(project_files.manage_path, root, action, path, sources=keys)
            focus += "/"
        elif source:
            task = (partial(work.delete_file, revision, path) if action == "delete"
                    else partial(work.manage_source, revision, action, path, value))
        elif folder and action == "move":
            from reviewdesk.folder_operations import submit_folder_move
            task = partial(submit_folder_move, work, revision, path[:-1], value)
        else:
            task = partial(project_files.manage_path, root, "delete_dir" if folder else action,
                           path.rstrip("/"), value, sources=keys)
        if action in ("copy", "move"):
            focus = value + ("/" if folder else "")
        elif action == "delete":
            focus = ""
        host.open_serial += 1
        host.resource_serial += 1
        host.lock_ui(True, "正在更新项目文件…")

        def done(result):
            if revision != host.revision.get("revision_id"):
                host.unlock_error("项目版本已变化，请重新打开项目核对文件。")
                return
            if action in ("move", "delete"):
                self.clip = None
                with QSignalBlocker(host.tabs):
                    for name in list(host.editors):
                        if affected(name):
                            editor = host.editors.pop(name)
                            index = host.tabs.indexOf(editor)
                            new_name = value + "/" + name[len(path):] if folder else value
                            if action == "delete" or Path(new_name).suffix != Path(name).suffix:
                                host.tabs.removeTab(index)
                                editor.deleteLater()
                                continue
                            editor.path = new_name
                            if editor.opened:
                                editor.opened.update(path=new_name, revision_id=result["revision_id"] if job else revision)
                            host.editors[new_name] = editor
                            host.tabs.setTabToolTip(index, new_name)
                            close = host.tabs.tabBar().tabButton(index, QTabBar.ButtonPosition.RightSide)
                            if close:
                                close.setAccessibleName("关闭 " + new_name)
                            host.show_modified(editor, editor.document().isModified())
            host.file_search.clear()
            if job:
                identifier = result["revision_id"]
                host.revision["revision_id"] = identifier
                preferred = focus if focus and not focus.endswith("/") else host.active_path()
                host.load_revision(identifier, preferred, partial(self.tree.reveal_folder, focus)
                                   if focus.endswith("/") else None, retain=True)
            else:
                host.lock_ui(False)
                host.update_position()
                host.refresh_project_files(focus)
        (host.job if job else host.async_call)(task, done, host.unlock_error)
