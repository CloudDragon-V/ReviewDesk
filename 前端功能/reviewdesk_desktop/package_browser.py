"""PyPI lookup is read-only. Installation is a separate explicit dialog action."""

import re
import threading
from concurrent.futures import Future
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import module_manager, package_index
from shiboken6 import isValid

from .generation_widgets import button, label


def _sync(directory, result):
    """Keep a potentially slow first index download independent of window shutdown."""
    try:
        package_index.update_index(directory)
    except (ValueError, OSError):
        result.set_result(False)
    else:
        result.set_result(True)


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).casefold()


class PackageBrowser(QWidget):
    """Render results immediately, then refresh metadata only for the newest selection."""

    requested = Signal(str)

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.directory = Path(host.work.directory)
        self._started = False
        self._stamp = 0
        self._info = {}
        self._installed = {}
        self._current = ""
        self._paused = False
        self._syncing = QTimer(self, interval=300)
        self._syncing.timeout.connect(self._poll)
        self._delay = QTimer(self, singleShot=True, interval=320)
        self._delay.timeout.connect(self._lookup)
        self._detail = QTimer(self, singleShot=True, interval=280)
        self._detail.timeout.connect(self._read)
        outer = QVBoxLayout(self)
        self.query = QLineEdit()
        self.query.setObjectName("modulePackage")
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText("在 PyPI 搜索包名，如 requests、numpy，可指定 ==版本")
        self.query.setMaxLength(180)
        outer.addWidget(self.query)
        self.index = label("常用包    输入关键词后自动搜索 PyPI", "muted")
        self.index.setObjectName("packageIndexStatus")
        outer.addWidget(self.index)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        self.results = QListWidget()
        self.results.setObjectName("packageResults")
        self.results.setUniformItemSizes(True)
        body.addWidget(self.results, 4)
        card = QFrame()
        card.setObjectName("packageCard")
        card.setStyleSheet("#packageCard{border:1px solid #30425f;border-radius:9px;background:#101b31;}")
        right = QVBoxLayout(card)
        right.setContentsMargins(18, 14, 18, 16)
        self.title = label("选一个包查看详情", "heading")
        self.title.setObjectName("packageTitle")
        self.release = label("", "muted")
        self.release.setObjectName("packageVersion")
        self.summary = label("安装后可以直接在当前项目中导入。")
        self.summary.setObjectName("packageSummary")
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.destination = label("", "muted")
        self.destination.setObjectName("packageDestination")
        self.install = button("安装到当前环境", "moduleInstall", self._install, "primary")
        self.install.setEnabled(False)
        for item in (self.title, self.release, self.summary):
            right.addWidget(item)
        right.addStretch()
        right.addWidget(self.destination)
        right.addWidget(self.install)
        body.addWidget(card, 6)
        self.query.setAccessibleName("搜索 Python 包")
        self.query.textChanged.connect(self._edited)
        self.query.returnPressed.connect(self._lookup)
        self.results.currentItemChanged.connect(self._selected)
        self._fill(package_index.search_packages(self.directory, ""))

    def environment(self, python, packages):
        path = Path(python)
        env = path.parent.parent.name if path.parent.name.lower() == "scripts" else path.parent.name
        if env == self.host.revision.get("project_id"):
            env = "项目专属环境"
        self.destination.setText(f"当前环境    {env}  /  {path.name}" if python else "首次安装将创建项目专属环境")
        self.destination.setToolTip(python)
        self._installed = {normalized(name): version for name, version, _ in packages}
        if self._current:
            self._render(self._current)

    def _edited(self):
        self._stamp += 1
        self._detail.stop()
        self._delay.stop()
        self._current = ""
        self.results.clear()
        query = self.query.text().strip()
        if not query:
            self._selected(None)
            self.index.setText("常用包    输入关键词后自动搜索 PyPI")
            self._fill(package_index.search_packages(self.directory, ""))
            return
        try:
            module_manager.package_args(query, "")
        except ValueError:
            self.index.setText("请填写包名或 包名==版本")
            self.install.setEnabled(False)
            return
        self._render(query.partition("==")[0])
        self.index.setText("搜索中…")
        self._delay.start()

    def _lookup(self):
        self._delay.stop()
        query = self.query.text().strip().partition("==")[0]
        if not query or not self._current:
            return
        self._stamp += 1
        stamp = self._stamp
        directory = self.directory

        def done(names):
            if isValid(self) and self.isVisible() and stamp == self._stamp:
                self._fill(names, query)

        def failed(_):
            if isValid(self) and self.isVisible() and stamp == self._stamp:
                self._fill([], query)

        self.host.async_call(partial(package_index.search_packages, directory, query), done, failed)
        if not self._started:
            self._started = True
            self._paused = True
            self._index_result = Future()
            threading.Thread(target=_sync, args=(directory, self._index_result),
                             name="pypi-catalogue", daemon=True).start()
            self._syncing.start()

    def _poll(self):
        if not self._index_result.done():
            return
        self._syncing.stop()
        self._paused = False
        if not self._index_result.result():
            self.index.setText("目录更新失败，保留本地匹配。按 Enter 重试。")
            self._started = False
        elif self.isVisible() and self.query.text().strip():
            self._lookup()

    def _fill(self, names, query=""):
        # Exact lookup remains usable while the first catalogue is downloading.
        exact = any(normalized(name) == normalized(query) for name in names)
        rows = list(names) if exact or not query else [query, *names]
        previous = self._current
        selected = -1
        with QSignalBlocker(self.results):
            self.results.clear()
            for i, name in enumerate(rows):
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, name)
                if i == 0 and query and not exact:
                    item.setText(name + "   ·   精确查询")
                if normalized(name) == normalized(previous):
                    selected = i
                self.results.addItem(item)
        if query:
            caption = f"{len(names)} 个匹配项" if exact else (f"精确查询及 {len(names)} 个相关包" if names else "按完整包名查询")
            self.index.setText(caption + ("    正在同步 PyPI 目录…" if self._paused else ""))
            self.results.setCurrentRow(max(0, selected))

    def _selected(self, item):
        self._detail.stop()
        if not item:
            self._current = ""
            self.title.setText("选一个包查看详情")
            self.release.clear()
            self.summary.clear()
            self.install.setEnabled(False)
            return
        self._render(item.data(Qt.ItemDataRole.UserRole))
        if self._current not in self._info:
            self._detail.start()

    def _spec(self):
        name, _, version = self.query.text().strip().partition("==")
        return self._current + ("==" + version if version and normalized(name) == normalized(self._current) else "")

    def _render(self, name):
        self._current = name
        info = self._info.get(name, {})
        self.title.setText(self._spec()[:65])
        self.title.setToolTip(self._spec())
        version = info.get("version")
        have = self._installed.get(normalized(name))
        self.release.setText((f"PyPI   {version}" if version else "PyPI") + (f"    已安装   {have}" if have else ""))
        self.summary.setText(info.get("summary", "正在获取包信息…")[:210] or "此包未提供简介。")
        self.install.setEnabled(bool(name))
        self.install.setText("已安装" if have and "==" not in self._spec() else "安装到当前环境")
        if have and "==" not in self._spec():
            self.install.setEnabled(False)

    def _read(self):
        if not self.isVisible() or not self._current:
            return
        name = self._current

        def done(info):
            if not isValid(self):
                return
            self._info[name] = info
            if name == self._current:
                self._render(name)

        def failed(_):
            if isValid(self) and name == self._current:
                self.summary.setText("未取得包信息。请检查网络和包名，或从左侧选择匹配项。")
        self.host.async_call(partial(package_index.package_details, name), done, failed)

    def _install(self):
        if self._current:
            self.requested.emit(self._spec())
