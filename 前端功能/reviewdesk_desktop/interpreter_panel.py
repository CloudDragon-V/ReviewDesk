"""One project interpreter for the runner, package manager and generated plans."""

from functools import partial
from pathlib import Path

from PySide6.QtCore import QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import bundled_environment, module_manager

from . import interpreters
from .appearance import row
from .generation_widgets import OperationDialog, button, label
from .navigation import icon

_BUILTIN = "内置 Python · 标准库"
_DATA = Qt.ItemDataRole.UserRole


def _python_file(parent) -> str:
    return QFileDialog.getOpenFileName(parent, "选择可信的 Python 解释器", "", "Python (python*.exe)")[0]


class InterpreterDialog(OperationDialog):
    """Discover names in the background. Start an executable only on explicit approval."""

    applied = Signal(dict)

    def __init__(self, host):
        super().__init__(host, "interpreterDialog", "配置 Python 解释器")
        self.project = host.revision["project_id"]
        self.current = host.run_settings["python_executable"]
        self.root = Path(host.resource_root) if host.resource_root and host.revision.get("source_path") else None
        self.managed = module_manager.project_python(host.work.directory, self.project)
        self.verified: dict | None = None
        area = self.screen().availableGeometry()
        self.resize(min(790, int(area.width()*.93)), min(530, int(area.height()*.91)))
        self.body.setSpacing(10)
        self.body.addWidget(label("Python 解释器", "heading"))
        self.body.addWidget(label("当前项目    " + host.revision.get("project_name", "") +
                                  "    ·    运行与包管理共用", "muted"))
        self.tabs = QTabWidget()
        self.tabs.setObjectName("interpreterTabs")
        self.body.addWidget(self.tabs, 1)
        self._existing()
        self._creation()
        self.detail = label("", "tag")
        self.detail.setObjectName("interpreterDetail")
        self.body.addWidget(self.detail)
        self.check = button("检查环境", "interpreterProbe", lambda: self._test(False))
        self.apply = button("使用内置 Python", "interpreterApply", self._apply, "primary")
        row(self.body, self.check, None, button("取消", "interpreterCancel", self.reject), self.apply)
        self.tabs.currentChanged.connect(self._update)
        self.path.textChanged.connect(self._update)
        self.path.textEdited.connect(lambda: self.listing.setCurrentIndex(QModelIndex()))
        self.base.currentIndexChanged.connect(self._update)
        self._update()
        QTimer.singleShot(0, self, self._discover)

    def _existing(self):
        page = QWidget()
        self.tabs.addTab(page, "已有环境")
        body = QVBoxLayout(page)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索环境、来源或路径")
        self.search.textChanged.connect(self._filter)
        row(body, self.search, button("重新检测", "interpreterRefresh", self._discover))
        self.listing = QTreeWidget()
        self.listing.setObjectName("interpreterList")
        self.listing.setColumnCount(3)
        self.listing.setHeaderLabels(["Python 路径", "环境类型", "来源"])
        self.listing.setRootIsDecorated(False)
        self.listing.setUniformRowHeights(True)
        self.listing.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self.listing.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.listing.currentItemChanged.connect(self._select)
        body.addWidget(self.listing, 1)
        self.path = QLineEdit(self.current)
        self.path.setObjectName("interpreterPath")
        self.path.setPlaceholderText("留空使用内置 Python，也可粘贴 python.exe 完整路径")
        row(body, self.path, button("浏览…", "interpreterBrowse", self._browse))

    def _creation(self):
        page = QWidget()
        self.tabs.addTab(page, "新建虚拟环境")
        body = QVBoxLayout(page)
        body.setSpacing(10)
        body.addWidget(label("基础解释器", "tag"))
        self.base = QComboBox()
        self.base.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.base.setObjectName("interpreterBase")
        row(body, self.base, button("浏览…", "baseBrowse", self._browse_base)).setStretch(0, 1)
        body.addWidget(label("环境目录", "tag"))
        self.folder = QLineEdit()
        self.folder.setObjectName("venvFolder")
        self.folder.setPlaceholderText("新目录或空文件夹的完整路径")
        self.browse_folder = button("选择目录…", "venvBrowse", self._browse_folder)
        row(body, self.folder, self.browse_folder)
        self.about = label("", "muted")
        body.addWidget(self.about)
        body.addStretch()

    def _discover(self):
        # The saved choices are paths, never trust decisions or command-line arguments.
        recent = [str(self.managed)]
        settings = self.host.settings
        settings.beginGroup("python")
        try:
            recent.extend(str(settings.value(k, "")) for k in settings.childKeys()[:60])
        finally:
            settings.endGroup()
        self.invoke(partial(interpreters.discover, self.root, self.current, recent),
                    self._fill, "正在查找本机解释器，不会启动候选程序…")

    def _fill(self, choices):
        self.verified = None
        self.listing.clear()
        self.base.clear()
        self.search.clear()
        if bundled_environment.available() and not self.managed.parent.parent.exists():
            self.base.addItem("内置 Python  ·  在项目库创建独立环境", "")
        entries = [{"path": "", "kind": "标准库", "source": "内置"}, *choices]
        if self.current and all(Path(i["path"]) != Path(self.current) for i in choices):
            entries.insert(1, {"path": self.current, "kind": "路径待检查", "source": "当前"})
        selected = None
        for entry in entries:
            path, kind = entry["path"], entry["kind"]
            current = Path(path) == Path(self.current)
            source = "当前" if current else "项目库" if Path(path) == self.managed else entry["source"]
            item = QTreeWidgetItem(self.listing, [path or _BUILTIN, kind, source])
            item.setData(0, _DATA, path)
            item.setToolTip(0, path or _BUILTIN)
            item.setIcon(0, icon("python", "#8cead0" if current else "#a0b9e4"))
            if current:
                item.setForeground(2, QColor("#83e9c9"))
                selected = item
            if path and kind != "路径待检查":
                self.base.addItem(path, path)
        if selected is not None:
            self.listing.setCurrentItem(selected)
        if self.base.findData("") < 0:
            index = next((i for i, e in enumerate(choices) if e["kind"] == "系统 Python"), 0)
            self.base.setCurrentIndex(index)
        self._update()
        self.status.setText(f"发现 {len(choices)} 个本机环境。检查或使用外部环境前，请确认路径可信。")

    def _filter(self, text):
        value = text.strip().casefold()
        for index in range(self.listing.topLevelItemCount()):
            item = self.listing.topLevelItem(index)
            if item is not None:
                item.setHidden(not any(value in item.text(i).casefold() for i in range(3)))

    def _select(self, item, _previous):
        if item:
            self.path.setText(item.data(0, _DATA))
            self.path.setCursorPosition(len(self.path.text()))

    def _browse(self):
        if path := _python_file(self):
            self.listing.setCurrentIndex(QModelIndex())
            self.path.setText(path)

    def _browse_base(self):
        if path := _python_file(self):
            if self.base.findData(path) < 0:
                self.base.addItem(path, path)
            self.base.setCurrentIndex(self.base.findData(path))

    def _browse_folder(self):
        if path := QFileDialog.getExistingDirectory(self, "选择空文件夹", self.folder.text()):
            self.folder.setText(path)

    def _update(self):
        creating = self.tabs.currentIndex() == 1
        path = self.path.text().strip()
        self.check.setVisible(not creating and bool(path))
        self.apply.setEnabled(not creating or self.base.currentIndex() >= 0)
        self.detail.clear()
        if creating:
            managed = self.base.currentData() == ""
            if managed or self.folder.isReadOnly() or not self.folder.text():
                target = self.managed.parent.parent if managed or not self.root else self.root / ".venv"
                self.folder.setText(str(target))
            self.folder.setReadOnly(managed)
            self.browse_folder.setEnabled(not managed)
            self.about.setText("随软件提供的 Python 和 pip 将复制到项目库，无需另外安装 Python。" if managed
                               else "使用选定的 Python 创建 venv，包含独立的 pip。不会覆盖非空目录。")
            self.apply.setText("创建并使用")
            self.detail.setText("请先选择基础解释器。" if self.base.currentIndex() < 0 else "新环境只绑定当前项目")
        elif not path:
            self.apply.setText("使用内置 Python")
            self.detail.setText("标准库可直接运行。安装第三方包时可创建项目环境。")
        elif self.verified and self.verified["python"] == path:
            info = self.verified
            support = "pip 可用" if info["pip"] else "未安装 pip"
            self.detail.setText(f"Python {info['version']}    ·    {info['bits']} 位    ·    {info['kind']}    ·    {support}")
            self.apply.setText("使用此环境")
        else:
            self.apply.setText("验证并使用")
            self.detail.setText("检查版本、架构与 pip 可用性")

    def _test(self, apply):
        path = self.path.text().strip()
        self.verified = None
        self._update()
        def verified(info):
            self.verified = info
            self._update()
            if apply:
                self._commit(info)
            else:
                self.status.setText("检查通过。点击「使用此环境」保存到当前项目。")
        self.confirm("验证解释器", "将启动以下程序读取 Python 环境信息，请只运行可信程序。\n" + path,
                     "验证并使用" if apply else "开始检查", "pythonTrust",
                     lambda: self.invoke(partial(interpreters.probe, path), verified, "正在检查解释器…"))

    def _apply(self):
        if self.tabs.currentIndex() == 1:
            base, folder = self.base.currentData(), self.folder.text().strip()
            if base is None or not folder:
                self.status.setText("请选择基础解释器和环境目录。")
                return
            if base:
                operation = partial(interpreters.create_venv, base, folder)
            else:
                operation = partial(bundled_environment.create_bundled, self.host.work.directory,
                                    self.project, confirmed=True)
            self.confirm("新建项目环境", f"只使用可信的基础解释器。\n{base or '内置 Python'}\n\n创建目录\n{folder}",
                         "创建并使用", "venvConfirm",
                         lambda: self.invoke(operation, self._commit, "正在创建虚拟环境并检查 pip…"))
        elif not self.path.text().strip():
            self._commit({"python": ""})
        elif self.verified and self.verified["python"] == self.path.text().strip():
            self._commit(self.verified)
        else:
            self._test(True)

    def _commit(self, info):
        host = self.host
        if (host.revision.get("project_id") != self.project or not host.editable or host.bottom.runner.busy
                or host.run_settings["python_executable"] != self.current):
            self.status.setText("项目或运行状态已经改变，未切换解释器。请重新打开设置。")
            return
        host.set_project_python(info["python"])
        if self.tabs.currentIndex() == 1 and self.root:
            host.populate_tree()
        self.applied.emit(info)
        host.statusBar().showMessage("项目解释器已更新    " + (info["python"] or _BUILTIN), 6000)
        self.accept()
