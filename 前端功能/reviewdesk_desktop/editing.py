"""Keep draft content in its editor, never in project settings or UI logs."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QIODevice, QModelIndex, QSaveFile, QSignalBlocker, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QFileDialog,
    QInputDialog,
    QListWidgetItem,
    QMessageBox,
    QTabBar,
    QToolButton,
)
from reviewdesk.editor_workflow import format_python
from reviewdesk.intent_precompile import scan_requirements

from .editor import CodeEditor, requirement_block, utf8_copy
from .navigation import icon

if TYPE_CHECKING:
    from .window import DesktopWindow


class Editing:
    _intent_cache: tuple[dict[str, str], list[dict]] | None = None

    def _current_editor(self: DesktopWindow) -> CodeEditor | None:
        if not self.workspace_ready:
            return None
        return cast(CodeEditor | None, self.tabs.currentWidget())

    def active_path(self: DesktopWindow):
        current = self._current_editor()
        return current.path if current else ""

    def drafts(self: DesktopWindow, *, python_only=False):
        drafts = []
        for editor in self.editors.values():
            opened = editor.opened
            if not opened or not editor.document().isModified():
                continue
            if opened.get("resource"):
                if not python_only:
                    drafts.append({"path": editor.path, "content": editor.source_text(), "resource": True,
                                   "expected_sha256": opened["sha256"]})
            else:
                drafts.append({"path": editor.path, "content": editor.source_text(),
                               "expected_sha256": opened["expected_sha256"], "disk_sha256": opened["disk_sha256"]})
        return drafts

    def context(self: DesktopWindow):
        active = self.active_path()
        return {"revision_id": self.revision["revision_id"], "active_path": active if active in self.sources else "",
                "drafts": self.drafts(python_only=True)}

    def clear_editors(self: DesktopWindow):
        if not self.workspace_ready:
            return
        self.intent_timer.stop()
        self._intent_cache = None
        self.intents.clear()
        self.intent_serial += 1
        self.open_serial += 1
        self.sources.clear()
        self.resources.clear()
        self.project_directories.clear()
        self.resource_serial += 1
        self.resource_root = None
        self.search_bar.hide()
        self.search_input.clear()
        with QSignalBlocker(self.tabs):
            self.tabs.clear()
        for editor in self.editors.values():
            editor.deleteLater()
        self.editors.clear()

    def filter_files(self: DesktopWindow, text):
        self.files.apply_filter(text)

    def file_selected(self: DesktopWindow, item, previous):
        if item and not self.busy:
            path = item.data(0, Qt.ItemDataRole.UserRole)
            if path:
                self.select_file(path)

    def mark_file(self: DesktopWindow, path):
        with QSignalBlocker(self.files):
            item = self.files.nodes.get(path)
            if item is None:
                self.files.setCurrentIndex(QModelIndex())
            else:
                self.files.setCurrentItem(item)
                self.files.scrollToItem(item)

    def select_file(self: DesktopWindow, path, line=None, then=None, *, activating=False):
        """Only the last file request in the active revision may install an editor."""
        if self.busy and not activating:
            return
        resource = path not in self.sources
        if resource and path not in self.resources and path not in self.editors:
            if activating:
                self.lock_ui(False)
            self.statusBar().showMessage("未找到目标源码。", 4000)
            return
        self.open_serial += 1
        serial = self.open_serial
        identifier = self.revision["revision_id"]
        def opened(data: dict | None, error=""):
            if serial != self.open_serial or self.revision.get("revision_id") != identifier:
                return
            if resource and data:
                if "content" not in data:
                    if activating:
                        self.lock_ui(False)
                    self.preview_resource(data)
                    return
                data = dict(data, revision_id=identifier, resource=True)
            if data and (data["revision_id"] != identifier or data["path"] != path):
                if activating:
                    self.lock_ui(False)
                self.error("读取到的版本或文件与所选目标不一致，请重新打开。")
                return
            editor = self.editors.get(path)
            if editor is None:
                text = data["content"] if data else self.sources[path]["content"]
                editor = CodeEditor(path, text, data)
                self.editors[path] = editor
                index = self.tabs.addTab(editor, self.files.icon_for(path), Path(path).name)
                self.tabs.setTabToolTip(index, path)
                close = QToolButton()
                close.setObjectName("tabDismiss")
                close.setFixedSize(18, 18)
                close.setText("×")
                close.setAccessibleName(f"关闭 {path}")
                close.clicked.connect(lambda: self.close_tab(self.tabs.indexOf(editor)))
                self.tabs.tabBar().setTabButton(index, QTabBar.ButtonPosition.RightSide, close)
                editor.document().modificationChanged.connect(lambda dirty: self.show_modified(editor, dirty))
                if not resource:
                    editor.textChanged.connect(self.schedule_intents)
                editor.cursorPositionChanged.connect(self.update_position)
                editor.unsafe_paste.connect(lambda: self.error("所粘贴的内容包含特殊段落分隔符，请先转换为普通换行。"))
            self.tabs.setCurrentWidget(editor)
            self.mark_file(path)
            if line is not None:
                block = editor.document().findBlockByNumber(max(0, min(int(line)-1, editor.blockCount()-1)))
                editor.setTextCursor(QTextCursor(block))
                editor.centerCursor()
                editor.numbers.emphasize()
            if activating:
                self.lock_ui(False)
            editor.setFocus()
            self.update_position()
            if editor.original is not None:
                self.statusBar().showMessage("源码含特殊分隔符，仅可只读查看或另存副本，原文已保留。")
            if error:
                self.error("已打开只读快照，请重新扫描文件夹后再编辑。\n" + error)
            elif then:
                then()
        def failed(message):
            if not resource:
                opened(None, message)
            elif serial == self.open_serial and identifier == self.revision.get("revision_id"):
                if activating:
                    self.lock_ui(False)
                self.error(message)
        if path in self.editors or not self.editable:
            opened(None)
        elif resource:
            self.open_resource(path, opened, failed)
        else:
            self.async_call(lambda: self.work.open_editor(identifier, path), opened, failed)

    def locate(self: DesktopWindow, path, line):
        self.file_search.clear()
        self.select_file(path, line)

    def show_modified(self: DesktopWindow, editor, dirty):
        idx = self.tabs.indexOf(editor)
        if idx >= 0:
            self.tabs.setTabText(idx, ("●  " if dirty else "") + Path(editor.path).name)

    def tab_changed(self: DesktopWindow, index):
        self.open_serial += 1
        self.mark_file(self.active_path())
        self.update_position()

    def update_position(self: DesktopWindow):
        current = self._current_editor()
        if current is None:
            self.position.clear()
            return
        cursor = current.textCursor()
        mode = "只读" if current.isReadOnly() else "Python"
        if current.path not in self.sources and current.opened and not current.isReadOnly():
            mode = f"本地文件    {current.opened['encoding']}"
        self.position.setText(f"{mode}     行 {cursor.blockNumber()+1}，列 {cursor.positionInBlock()+1}    ")

    def close_tab(self: DesktopWindow, index):
        if self.busy:
            return
        editor = cast(CodeEditor | None, self.tabs.widget(index))
        if editor is None:
            return
        if editor.document().isModified():
            buttons = QMessageBox.StandardButton
            answer = QMessageBox.question(self, "文件尚未保存", "保存所有草稿后关闭此标签？选择放弃只会丢弃当前文件的修改。",
                                          buttons.Save | buttons.Discard | buttons.Cancel, buttons.Cancel)
            if answer == buttons.Cancel:
                return
            if answer == buttons.Save:
                self.save_all(lambda: self.close_tab(self.tabs.indexOf(editor)))
                return
        self.tabs.removeTab(index)
        self.editors.pop(editor.path)
        editor.deleteLater()
        self.schedule_intents()

    def schedule_intents(self: DesktopWindow):
        self.intent_serial += 1
        self.intent_timer.start(280)

    def scan_intents(self: DesktopWindow):
        if not self.sources or self.revision.get("language") != "python":
            self._intent_cache = None
            self.intents.clear()
            self.intent_label.setText("待生成需求")
            return
        marker_files = {}
        for path, source in self.sources.items():
            editor = self.editors.get(path)
            text = editor.intent_source() if editor is not None else source["content"]
            if "##" in text:
                marker_files[path] = text
        serial = self.intent_serial
        def fill(items, warning=""):
            if serial != self.intent_serial:
                return
            self._intent_cache = None if warning else (marker_files, items)
            self.intents.clear()
            self.intent_label.setText("需求格式待检查" if warning else f"待生成需求   {len(items)}")
            if warning:
                item = QListWidgetItem(icon("write", "#ffa1bd"), warning[:140])
                item.setToolTip("<pre>" + escape(warning) + "</pre>")
                self.intents.addItem(item)
            for block in items:
                title = f"{Path(block['path']).name}  ·  第 {block['start_line']} 行\n{block['text'].splitlines()[0]}"
                item = QListWidgetItem(icon("write", "#bda9ff"), title[:140])
                item.setToolTip("<pre>" + escape(block["text"]) + "</pre>")
                item.setData(Qt.ItemDataRole.UserRole, (block["path"], block["start_line"]))
                self.intents.addItem(item)
            editor = self._current_editor()
            if editor and editor.path in self.sources and not warning:
                editor.show_intents(items)
            self.assistant.sync()
        previous = self._intent_cache
        if previous and previous[0] == marker_files:
            editor = self._current_editor()
            if editor and editor.path in self.sources:
                editor.show_intents(previous[1])
        elif not marker_files:
            fill([])
        else:
            # A newer edit can supersede an older scan while queued in the pool.
            def scan():
                if serial != self.intent_serial:
                    return []
                return scan_requirements(marker_files, previous=previous)
            self.async_call(scan, fill, lambda error: fill([], error))

    def jump_intent(self: DesktopWindow, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if data:
            self.locate(*data)

    def append_requirement(self: DesktopWindow, text, path=""):
        if not self.require_latest():
            return
        if path and path not in self.sources:
            self.statusBar().showMessage("需求目标文件不属于当前版本，请重新选择。", 4000)
            return
        if path in self.sources and path != self.active_path():
            self.select_file(path, then=lambda: self.append_requirement(text))
            return
        editor = self._current_editor()
        if not editor or editor.isReadOnly() or editor.path not in self.sources:
            self.statusBar().showMessage("请先打开可编辑的 Python 文件。", 4000)
            return
        value, ok = QInputDialog.getMultiLineText(self, "写需求", f"追加到 {editor.path} 末尾，确认后仍为草稿", text)
        if not ok:
            return
        try:
            block = requirement_block(value)
        except ValueError as exc:
            self.error(str(exc))
            return
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(("\n\n" if not editor.document().isEmpty() else "") + block)
        editor.setTextCursor(cursor)
        editor.setFocus()

    def format_current(self: DesktopWindow):
        editor = self._current_editor()
        if self.busy or not editor or editor.isReadOnly():
            return
        if editor.path not in self.sources:
            self.statusBar().showMessage("格式化仅适用于 Python 源码。", 4000)
            return
        revision, serial = self.revision["revision_id"], self.open_serial
        text = editor.source_text()
        def apply(result):
            if (self.busy or self.dialogs or self.revision.get("revision_id") != revision
                    or self.open_serial != serial or self._current_editor() is not editor
                    or editor.isReadOnly() or editor.source_text() != text):
                self.statusBar().showMessage("文件已切换或更改，未应用格式化结果。", 4000)
                return
            if result != text:
                cursor = editor.textCursor()
                cursor.select(QTextCursor.SelectionType.Document)
                cursor.insertText(result)
        self.async_call(lambda: format_python(text), apply)

    def export_current(self: DesktopWindow):
        editor = self._current_editor()
        if not editor:
            return
        name, _ = QFileDialog.getSaveFileName(self, "另存 UTF-8 副本", Path(editor.path).name, "所有文件 (*)")
        if name:
            root = self.revision.get("source_path")
            if root and Path(name).resolve().is_relative_to(Path(root).resolve()):
                self.error("请将副本保存到项目目录以外。更新原项目请使用保存。")
                return
            target = QSaveFile(name)
            raw = (utf8_copy(editor.source_text()) if editor.path in self.sources
                   else editor.source_text().encode("utf-8"))
            if not target.open(QIODevice.OpenModeFlag.WriteOnly) or target.write(raw) != len(raw) or not target.commit():
                self.error("副本写入失败。")
                return
            self.statusBar().showMessage("已导出当前文件副本。", 4000)

    def show_search(self: DesktopWindow):
        self.search_bar.show()
        self.search_input.setFocus()
        self.search_input.selectAll()

    def find_next(self: DesktopWindow):
        editor = self._current_editor()
        text = self.search_input.text()
        if not editor or not text:
            return
        if not editor.find(text):
            old = editor.textCursor()
            editor.moveCursor(QTextCursor.MoveOperation.Start)
            if not editor.find(text):
                editor.setTextCursor(old)
                self.statusBar().showMessage("没有匹配的文字。", 2500)
                return
        editor.numbers.emphasize()

    def goto_line(self: DesktopWindow):
        editor = self._current_editor()
        if editor:
            value, ok = QInputDialog.getInt(self, "跳转至行", "行号", 1, 1, editor.blockCount())
            if ok:
                self.locate(editor.path, value)
