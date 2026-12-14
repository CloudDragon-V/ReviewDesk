"""Inspect adjacent saved source snapshots without sending drafts or data to a model."""

from __future__ import annotations

from functools import partial
from html import escape
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
)

from .appearance import row
from .editor import PythonInk, normalized_lines
from .generation import _DiffColors
from .generation_widgets import button, label, reader

if TYPE_CHECKING:
    from .window import DesktopWindow


_KINDS = {
    "modified": ("修改", "#8cc9ff"),
    "added": ("新增", "#82ebcd"),
    "renamed": ("更名", "#ccb0ff"),
    "deleted": ("删除", "#ff9bb7"),
    "resource": ("数据", "#f3c884"),
}


def first_change(before: str, after: str) -> int:
    """Locate the first differing physical line, including a deletion at EOF."""
    old, new = (normalized_lines(text).split("\n") for text in (before, after))
    for number, (left, right) in enumerate(zip(old, new), 1):
        if left != right:
            return number
    return 1 if len(old) == len(new) else min(len(old) + 1, len(new))


class RevisionChanges(QDialog):
    """Compare published Python snapshots and distinguish them from live resource files."""

    def __init__(self, host: DesktopWindow, index: int):
        super().__init__(host)
        self.host = host
        self.target = host.versions.itemData(index)
        self.base = host.versions.itemData(index + 1)
        self.files: list[dict] = []
        self.serial = 0
        self.line = 1
        self.setObjectName("revisionChangesDialog")
        self.setWindowTitle("版本差异")
        screen = self.screen().availableGeometry()
        self.resize(min(1020, int(screen.width() * .94)), min(675, int(screen.height() * .91)))
        body = QVBoxLayout(self)
        body.setContentsMargins(17, 15, 17, 15)
        body.setSpacing(10)
        number = host.versions.count() - index
        self.title = label(f"版本差异    #{number - 1}   →   #{number}", "heading")
        self.count = label("正在比较已保存的源码…", "tag")
        row(body, self.title, None, self.count)
        self.generation = host.revision["program"].get("generation") or {}
        if self.generation.get("source_revision_id", self.base) != self.base:
            self.generation = {}
        summary = self.generation.get("summary")
        if summary:
            text = " ".join(summary.split())
            note = label(text if len(text) <= 165 else text[:165] + "…", "muted")
            note.setToolTip("<pre>" + escape(text) + "</pre>")
            body.addWidget(note)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.list = QListWidget()
        self.list.setObjectName("revisionChangeFiles")
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setMinimumWidth(145)
        self.list.currentRowChanged.connect(self._select)
        self.tabs = QTabWidget()
        self.diff = reader("revisionDiff", True)
        self.after = reader("revisionAfter", True)
        self.before = reader("revisionBefore", True)
        self.colors = _DiffColors(self.diff.document())
        self.code = [PythonInk(self.after.document()), PythonInk(self.before.document())]
        for widget, name in ((self.diff, "改动对比"), (self.after, "修改后全文"), (self.before, "修改前全文")):
            self.tabs.addTab(widget, name)
        split.addWidget(self.list)
        split.addWidget(self.tabs)
        split.setSizes([228, 750])
        body.addWidget(split, 1)
        self.status = label("对比已保存的版本，未保存的草稿不会出现在这里。", "muted")
        self.open_file = button("在编辑器中打开", "revisionJump", self._jump, "primary")
        self.open_file.setEnabled(False)
        footer = row(body, self.status, button("关闭", "revisionClose", self.reject), self.open_file)
        footer.setStretch(0, 1)
        QTimer.singleShot(0, self._load)

    def _current(self) -> bool:
        # A worker can finish after the dialog is closed or another revision becomes active.
        return self in self.host.dialogs and self.host.revision.get("revision_id") == self.target

    def _load(self) -> None:
        def failed(message):
            if self._current():
                self.count.setText("无法比较")
                self.status.setText(message)

        if self._current():
            self.host.async_call(partial(self.host.work.knowledge.compare_revisions, self.base, self.target),
                                 self._display, failed)

    def _display(self, result: dict) -> None:
        if not self._current() or result["target_id"] != self.target or result["base_id"] != self.base:
            return
        active = self.host.active_path()
        self.files = sorted(result["files"], key=lambda f: f["status"] != "modified")
        resources = self.generation.get("resource_paths") or []
        self.count.setText(f"源码 {len(self.files)} 个" + (f"    数据 {len(resources)} 个" if resources else ""))
        self.files.extend({"path": path, "status": "resource"} for path in resources)
        if not self.files:
            self.status.setText("这两个版本的源码内容和路径相同。")
            return
        selected = 0
        for index, entry in enumerate(self.files):
            path = entry["path"]
            name, color = _KINDS[entry["status"]]
            item = QListWidgetItem(f"{name}   {path}")
            item.setToolTip("<pre>" + escape(path) + "</pre>")
            item.setForeground(QColor(color))
            self.list.addItem(item)
            if path == active:
                selected = index
        self.list.setCurrentRow(selected)

    def _select(self, index: int) -> None:
        if index < 0:
            return
        self.serial += 1
        serial = self.serial
        entry = self.files[index]
        path, kind = entry["path"], entry["status"]
        self.open_file.setEnabled(False)
        self.open_file.setText("在编辑器中打开")
        self.line = 1
        for highlighter in [self.colors, *self.code]:
            highlighter.setDocument(None)
        for view in (self.before, self.after, self.diff):
            view.clear()
        self.tabs.setTabText(1, "当前磁盘内容" if kind == "resource" else "修改后全文")
        for tab, visible in enumerate((kind != "resource", kind != "deleted", kind not in ("added", "resource"))):
            self.tabs.setTabEnabled(tab, visible)
            self.tabs.setTabVisible(tab, visible)
        self.tabs.setCurrentIndex(1 if kind == "resource" else 0)

        def failed(message):
            if self._current() and self.serial == serial:
                self.status.setText(message)

        if kind == "resource":
            if path not in self.host.resources:
                self.status.setText("数据文件不随源码版本保存。请切换到最新版本并检查工作目录。")
                return
            self.status.setText("正在读取当前工作目录…")

            def data_ready(data):
                if self._current() and self.serial == serial:
                    self.after.setPlainText(data.get("content", "当前文件过大或无法预览。"))
                    self.open_file.setEnabled(True)
                    self.status.setText("数据文件只显示当前磁盘内容，不随源码版本回退。")

            self.host.open_resource(path, data_ready, failed)
            return

        text = entry["diff"]
        self.diff.setPlainText(text)
        if len(text) < 120_000:
            self.colors.setDocument(self.diff.document())
        after = self.host.sources.get(path, {}).get("content", "")
        self.after.setPlainText(after)
        self.status.setText("正在读取上一个版本…")

        def ready(pair):
            if not self._current() or self.serial != serial:
                return
            _, previous = pair
            before = previous["content"] if previous else ""
            self.before.setPlainText(before)
            self.line = first_change(before, after)
            for view, ink in zip((self.after, self.before), self.code):
                if view.document().characterCount() < 120_000 and view.blockCount() < 4000:
                    ink.setDocument(view.document())
                block = view.document().findBlockByNumber(min(self.line, view.blockCount()) - 1)
                view.setTextCursor(QTextCursor(block))
                view.centerCursor()
            self.open_file.setEnabled(path in self.host.sources)
            if kind == "deleted":
                self.status.setText("该文件已删除，可查看修改前全文。")
            elif kind == "renamed":
                self.status.setText("仅路径变化，文件内容未变。")
            else:
                self.status.setText("对比已保存的源码，不含编辑器草稿。")
                self.open_file.setText(f"定位到第 {self.line} 行")

        if kind == "added":
            ready((None, None))
        else:
            source = self.host.work.knowledge.get_revision_source
            self.host.async_call(partial(source, self.base, entry.get("old_path", path)), ready, failed)

    def _jump(self) -> None:
        if self._current() and self.open_file.isEnabled():
            path = self.files[self.list.currentRow()]["path"]
            self.accept()
            self.host.locate(path, self.line)
