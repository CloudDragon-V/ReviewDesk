"""Files belonging to a project, kept outside Python revisions and model requests."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap, QTextCursor
from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QVBoxLayout
from reviewdesk import project_files

from .appearance import row
from .generation_widgets import button, label
from .image_conversion import add_image_conversion, image_preview
from .tree_directory import list_level

if TYPE_CHECKING:
    from .window import DesktopWindow

FILE_FILTER = ("项目文件 (*);;Python (*.py *.pyw *.pyi *.ipynb);;"
               "配置与文档 (*.toml *.ini *.cfg *.yml *.yaml *.env *.md *.rst *.txt *.lock);;"
               "数据 (*.json *.jsonl *.csv *.tsv *.xml *.sql *.db *.xlsx *.parquet *.npy *.npz);;"
               "网页与脚本 (*.html *.css *.js *.ts *.sh *.bat *.ps1);;"
               "图片 (*.png *.jpg *.jpeg *.svg *.bmp *.webp *.ico *.gif *.tiff *.tif)")


def _read(root, item):
    path = item["path"]
    if item["kind"] == "text" and item["size"] <= project_files.MAX_TEXT_BYTES:
        return project_files.read_file(root, path)
    target = project_files.file_path(root, path)
    file_size = target.stat().st_size
    result: dict = dict(item, size=file_size, preview=None)
    if path.lower().endswith(".xlsx") and file_size <= 16 * 1024 * 1024:
        from itertools import islice
        from xml.etree.ElementTree import ParseError
        from zipfile import BadZipFile

        from reviewdesk.action_checks import _sheet
        try:
            rows = list(islice(_sheet(project_files.read_binary(root, path)), 101))
            if rows and len(rows[0]) <= 128:
                result["rows"] = rows
        except (ValueError, OSError, BadZipFile, KeyError, ParseError, IndexError, RuntimeError):
            result["preview_error"] = "无法读取工作表，请在工作目录中检查文件。"
    if item["kind"] == "image":
        try:
            result.update(image_preview(root, path))
        except ValueError as exc:
            result["preview_error"] = str(exc)
    return result


def _rescan(root, opened, previews):
    directories = []
    files = {row["path"]: row for row in project_files.scan_files(root, directories=directories)}
    changed, ignored = {}, []
    for path, digest in opened.items():
        if path not in files:
            ignored.append(path)
            continue
        try:
            item = project_files.read_file(root, path)
        except (OSError, ValueError):
            ignored.append(path)
        else:
            if digest != item["sha256"]:
                changed[path] = item
    levels = {}
    for prefix in previews:
        try:
            levels[prefix] = list_level(root, prefix)
        except (OSError, ValueError):
            levels[prefix] = None
    return files, changed, ignored, directories, levels


class ProjectFiles:
    """Share a resource directory across desktop runs, never across different projects."""

    def populate_tree(self: DesktopWindow) -> None:
        identity = self.revision.get("project_id")
        same = getattr(self, "_tree_project", None) == identity
        self._tree_project = identity
        expanded = self.files.expanded_folders() if same else set()
        with QSignalBlocker(self.files):
            linked = self.editable and self.revision.get("source_path")
            self.files.populate([*self.sources, *self.resources], title=self.revision.get("project_name", ""),
                                directories=self.project_directories,
                                root=self.resource_root if linked else None, async_call=self.async_call,
                                expanded=expanded)
            self.files.apply_filter(self.file_search.text())
        self.mark_file(self.active_path())

    def refresh_project_files(self: DesktopWindow, focus: str = "") -> None:
        if not self.resource_root or not self.editable:
            return
        root = self.resource_root
        revision = self.revision["revision_id"]
        self.resource_serial += 1
        serial = self.resource_serial
        opened = {p: e.opened["sha256"] for p, e in self.editors.items()
                  if e.opened and e.opened.get("resource")}

        def ready(result):
            if serial != self.resource_serial or revision != self.revision.get("revision_id"):
                return
            rows, changed, ignored, directories, levels = result
            added = rows.keys() - self.resources.keys()
            removed = self.resources.keys() - rows.keys()
            same_folders = set(directories) == set(self.project_directories)
            self.project_directories = directories
            self.resources = rows
            if not same_folders or not self.files.refresh_leaves(added, removed, levels):
                self.populate_tree()
            for path, item in changed.items():
                editor = self.editors.get(path)
                if not editor or not editor.opened or editor.opened["sha256"] != opened[path]:
                    continue
                if editor.document().isModified() or editor.isReadOnly():
                    ignored.append(path)
                    continue
                position = editor.textCursor().position()
                editor.setPlainText(item["content"])
                editor.opened = dict(item, resource=True)
                cursor = QTextCursor(editor.document())
                cursor.setPosition(min(position, editor.document().characterCount() - 1))
                editor.setTextCursor(cursor)
            if ignored:
                self.statusBar().showMessage("磁盘文件发生变化，已保留原标签内容，请核对后重新打开  " + ignored[0], 9000)
            elif added or changed:
                names = [*sorted(added), *changed]
                self.statusBar().showMessage(f"已更新 {len(names)} 个文件    " + "、".join(names[:3]), 8000)
            elif not focus:
                self.statusBar().showMessage("项目文件已刷新", 2500)
            if focus.endswith("/"):
                self.file_search.clear()
                self.files.reveal_folder(focus)
            elif focus and focus in self.resources:
                self.file_search.clear()
                self.select_file(focus)
        self.async_call(partial(_rescan, root, opened, self.files.preview_levels()), ready)

    def show_directory(self: DesktopWindow) -> None:
        root = self.resource_root
        if root and root.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(root))):
            return
        self.statusBar().showMessage("无法打开工作目录，请切换至最新版本或检查目录。", 5000)

    def open_resource(self: DesktopWindow, path: str, callback, failed) -> None:
        row = self.resources[path]
        self.async_call(partial(_read, self.resource_root, row), callback, failed)

    def preview_resource(self: DesktopWindow, data: dict) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("resourcePreview")
        dialog.setWindowTitle("项目文件")
        dialog.resize(580, 320)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(data["path"], "heading"))
        layout.addWidget(label(f'{data["size"]:,} 字节    ·    仅在本机处理', "muted"))
        preview = data.get("preview")
        if preview is not None and not preview.isNull():
            viewer = QLabel()
            viewer.setAlignment(Qt.AlignmentFlag.AlignCenter)
            area = self.screen().availableGeometry()
            size = QSize(int(area.width() * .65), max(100, min(int(area.height() * .52), area.height() - 335)))
            viewer.setPixmap(QPixmap.fromImage(preview).scaled(
                size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            layout.addWidget(viewer)
            add_image_conversion(self, dialog, layout, data)
        elif data.get("rows"):
            from PySide6.QtWidgets import (
                QAbstractItemView,
                QTableWidget,
                QTableWidgetItem,
            )
            rows = data["rows"]
            columns = list(rows[0])
            table = QTableWidget(min(100, len(rows)), len(columns))
            table.setObjectName("excelPreview")
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setHorizontalHeaderLabels(columns)
            for i, values in enumerate(rows[:100]):
                for j, key in enumerate(columns):
                    table.setItem(i, j, QTableWidgetItem(values.get(key, "")))
            layout.addWidget(label("首张工作表    ·    预览前 100 条" if len(rows) > 100 else
                                   f"首张工作表    ·    {len(rows)} 条记录", "muted"))
            layout.addWidget(table, 1)
            dialog.resize(820, 510)
        elif data.get("preview_error"):
            layout.addWidget(label(data["preview_error"]))
        else:
            layout.addWidget(label("此文件为二进制、图片格式不支持或大于文本编辑上限。"
                                   "可以在工作目录中查看，也可由 Python 代码直接读取。"))
        layout.addStretch()
        row(layout, button("打开工作目录", "resourceFolder", self.show_directory), None,
            button("关闭", "resourceClose", dialog.reject))
        dialog.finished.connect(lambda _: self.mark_file(self.active_path()))
        self.show_dialog(dialog)

    def write_resource(self: DesktopWindow, draft: dict, success, failure) -> None:
        if self.resource_root is None:
            failure("无法访问项目工作目录，请重新打开项目。")
            return
        path = draft["path"]
        task = partial(project_files.save_file, self.resource_root,
                       path, draft["content"], draft["expected_sha256"])

        def done(data):
            editor = self.editors.get(path)
            if not editor or editor.source_text() != draft["content"]:
                failure("保存期间草稿已变化，请核对后再试。")
                return
            editor.opened = dict(data, resource=True)
            editor.document().setModified(False)
            success()
        self.async_call(task, done, failure)

    def change_resources(self: DesktopWindow, task) -> None:
        if not self.resource_root:
            self.error("请先打开可用的项目工作目录。")
            return
        self.lock_ui(True, "正在写入项目文件…")

        def done(result):
            self.lock_ui(False)
            self.refresh_project_files(focus=result[0] if isinstance(result, list) else result["path"])

        self.async_call(task, done, self.unlock_error)

    def add_resources(self: DesktopWindow) -> None:
        if not self.require_latest():
            return
        names, _ = QFileDialog.getOpenFileNames(self, "添加到当前项目 · 保留原件，不覆盖同名文件", "", FILE_FILTER)
        if names:
            self.import_selected(names, append=True)

