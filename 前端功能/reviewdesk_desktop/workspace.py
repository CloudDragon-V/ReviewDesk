"""Layout and command bindings for the native workspace."""

from PySide6.QtCore import QAbstractAnimation, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QAction, QColor, QKeySequence, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSplitter,
    QTabBar,
    QTabWidget,
)

from .appearance import panel, row
from .generation_widgets import button, label
from .motion import motion_enabled


class DocumentBar(QTabBar):
    """Move a narrow underline independently of the native tabs and document focus."""

    def __init__(self):
        super().__init__()
        self._last = self._origin = QRectF()
        self.slide = QVariantAnimation(self)
        self.slide.setDuration(240)
        self.slide.setStartValue(0.)
        self.slide.setEndValue(1.)
        self.slide.valueChanged.connect(self._advance)
        self.currentChanged.connect(self._select)

    def _select(self, index):
        self.slide.stop()
        if index < 0:
            self._last = QRectF()
        elif (self.isVisible() and motion_enabled() and not self._last.isEmpty()
              and self._last.intersects(QRectF(self.rect()))):
            # A second click starts from the actual painted position.
            self._origin = self._last
            self.slide.start()
        self.update()

    def _advance(self):
        if not motion_enabled() or not self.isVisible() or self.window().isMinimized():
            self.slide.stop()
        self.update(0, self.height() - 6, self.width(), 6)

    def hideEvent(self, event):
        self.slide.stop()
        self._last = QRectF()
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.currentIndex() < 0 or event.rect().bottom() < self.height() - 6:
            return
        tab = self.tabRect(self.currentIndex())
        left, right = tab.left() + 6, tab.right() - 6
        if self.slide.state() == QAbstractAnimation.State.Running:
            t = self.slide.currentValue()
            # The leading end advances first, then the other end gently catches up.
            lead = 1 - (1 - t) ** 3
            trail = 1 - (1 - t) ** 2
            if left > self._origin.left():
                lead, trail = trail, lead
            left = self._origin.left() + lead * (left - self._origin.left())
            right = self._origin.right() + trail * (right - self._origin.right())
        self._last = QRectF(left, self.height() - 3, max(2, right - left), 2.5)
        gradient = QLinearGradient(self._last.topLeft(), self._last.topRight())
        gradient.setColorAt(0, QColor("#8dedd4"))
        gradient.setColorAt(.5, QColor("#94bdff"))
        gradient.setColorAt(1, QColor("#d6b6fc"))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.setOpacity(.11)
            painter.drawRoundedRect(self._last.adjusted(-2, -2, 2, 2), 3, 3)
            painter.setOpacity(1)
            painter.drawRoundedRect(self._last, 1.25, 1.25)


def build_workspace(host):
    from .assistant_panel import AssistantPanel
    from .bottom_panel import BottomPanel
    from .navigation import ProjectTree, icon, rail

    page, body = panel("workspace", 0, True)
    body.setSpacing(0)
    body.addWidget(rail(host))
    split = QSplitter(Qt.Orientation.Horizontal)
    split.setHandleWidth(3)
    split.setChildrenCollapsible(False)
    body.addWidget(split, 1)
    side, column = panel("sidebar", 10)
    host.explorer = side
    side.setMinimumWidth(218)
    side.setMaximumWidth(620)
    home = button("项目首页", "home", host.go_home)
    home.setIcon(icon("home"))
    add = button("＋", "addFile", host.add_file)
    add.setToolTip("新建文件或目录    Alt+Insert  /  Ctrl+Shift+N")
    add.setAccessibleName("新建文件或目录")
    folder = button("", "addDirectory", host.add_directory)
    folder.setIcon(icon("folder", "#f4ca87"))
    folder.setToolTip("新建目录    Ctrl+Alt+N")
    folder.setAccessibleName("新建目录")
    attach = button("", "attachFiles", host.add_resources)
    attach.setIcon(icon("import"))
    attach.setToolTip("添加文件到当前项目    Ctrl+Alt+O")
    attach.setAccessibleName("添加文件到当前项目")
    row(column, home, None, attach, folder, add).setSpacing(4)
    host.versions = QComboBox()
    host.versions.setObjectName("revisions")
    host.versions.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    host.versions.activated.connect(host.switch_revision)
    column.addWidget(host.versions)
    changes = button("版本差异", "revisionChanges", host.open_revision_changes)
    changes.setIcon(icon("history", "#83e8d4"))
    changes.setToolTip("与上一版比较已保存的源码    Ctrl+Alt+D")
    column.addWidget(changes)
    host.target = label("", "muted")
    host.target.setObjectName("fileTarget")
    column.addWidget(host.target)
    host.file_search = QLineEdit()
    host.file_search.setPlaceholderText("查找文件…")
    host.file_search.setClearButtonEnabled(True)
    host.file_search.textChanged.connect(host.filter_files)
    host.files = ProjectTree()
    def locate():
        host.file_search.clear()
        host.mark_file(host.active_path())
    locate_file = button("◎", "locateFile", locate)
    collapse = button("⇈", "collapseTree", host.files.collapseAll)
    for control, hint in ((locate_file, "定位当前文件"), (collapse, "全部折叠")):
        control.setFixedSize(25, 27)
        control.setToolTip(hint)
        control.setAccessibleName(hint)
    tools = row(column, host.file_search, locate_file, collapse)
    tools.setSpacing(3)
    host.files.currentItemChanged.connect(host.file_selected)
    column.addWidget(host.files, 1)
    host.intent_label = label("待生成需求", "tag")
    host.intents = QListWidget()
    host.intents.setObjectName("intentList")
    host.intents.itemClicked.connect(host.jump_intent)
    host.intents.itemActivated.connect(host.jump_intent)
    # The assistant mirrors these entries. Keep them visible when it is folded.
    column.addWidget(host.intent_label)
    column.addWidget(host.intents, 1)
    host.intents.hide()
    host.intent_label.hide()
    column.addWidget(button("项目记忆", "openMemory", host.open_memory))
    split.addWidget(side)
    main, area = panel("centerStage", 0)
    area.setSpacing(0)
    top, bar = panel("actions", 8, True)
    bar.setSpacing(6)
    for text, name, action, glyph, shortcut in [
        ("保存", "saveFile", host.save_all, "save", "Ctrl+S"),
        ("写需求", "addIntent", lambda: host.show_assistant(False), "write", "Ctrl+Alt+I"),
        ("生成", "generate", lambda: host.open_generation(), "", "Ctrl+Enter"),
        ("运行", "run", host.open_run, "run", "F5  /  Shift+F10"),
        ("格式化", "format", host.format_current, "", "Ctrl+Alt+L"),
        ("审查", "review", host.open_review, "", "F7"),
    ]:
        item = button(text, name, action)
        item.setToolTip(f"{text}   {shortcut}")
        if glyph:
            item.setIcon(icon(glyph, "#91e7c8" if glyph == "run" else "#b6c3e4"))
        bar.addWidget(item)
    bar.addStretch()
    for text, name, method, symbol in [
        ("工具", "tools", host.open_lab, ""),
        ("AI 助手", "toggleAssistant", host.toggle_assistant, "split"),
    ]:
        item = button(text, name, method)
        if symbol:
            item.setIcon(icon(symbol, "#b3cdff"))
        bar.addWidget(item)
    area.addWidget(top)
    workspace = QSplitter(Qt.Orientation.Horizontal)
    workspace.setChildrenCollapsible(False)
    workspace.setHandleWidth(3)
    source, container = panel("source", 0)
    container.setSpacing(0)
    host.tabs = QTabWidget()
    host.tabs.setTabBar(DocumentBar())
    host.tabs.setObjectName("editorTabs")
    host.tabs.setMovable(True)
    host.tabs.setTabsClosable(False)
    host.tabs.setDocumentMode(True)
    host.tabs.tabCloseRequested.connect(host.close_tab)
    host.tabs.currentChanged.connect(host.tab_changed)
    host.tabs.setMinimumWidth(260)
    host.tabs.setCornerWidget(button("＋", "newTab", host.add_file))
    container.addWidget(host.tabs, 1)
    host.search_bar, search = panel("searchBar", 4, True)
    host.search_input = QLineEdit()
    host.search_input.setPlaceholderText("查找当前文件")
    host.search_input.returnPressed.connect(host.find_next)
    search.addWidget(host.search_input)
    search.addWidget(button("下一处", "findNext", host.find_next))
    search.addWidget(button("关闭", "findClose", host.search_bar.hide))
    host.search_bar.hide()
    container.addWidget(host.search_bar)
    workspace.addWidget(source)
    host.assistant = AssistantPanel(host)
    workspace.addWidget(host.assistant)
    workspace.setStretchFactor(0, 1)
    workspace.setSizes([850, 305])
    area.addWidget(workspace, 1)
    host.bottom = BottomPanel(host)
    host.tabs.currentChanged.connect(host.bottom.runner.entry_changed)
    area.addWidget(host.bottom)
    split.addWidget(main)
    split.setStretchFactor(1, 1)
    split.setSizes([290, 1070])
    host.split = split
    return page


def install_commands(host):
    host.project_actions = []
    def menu(title, actions):
        group = host.menuBar().addMenu(title)
        for name, keys, callback, project in actions:
            action = QAction(name, host)
            if keys:
                action.setShortcuts([QKeySequence(key) for key in keys.split("|")])
                action.setAutoRepeat(False)
            action.triggered.connect(lambda checked=False, fn=callback: fn())
            group.addAction(action)
            if project:
                host.project_actions.append(action)
        return group
    menu("文件", [
        ("项目首页", "Ctrl+N", host.go_home, False),
        ("打开项目文件夹", "Ctrl+O", host.open_folder, False),
        ("导入为新项目副本", "Ctrl+Shift+O", host.import_files, False),
        ("添加文件到当前项目", "Ctrl+Alt+O", host.add_resources, True),
        ("新建文件或目录…", "Ctrl+Shift+N|Alt+Insert", host.add_file, True),
        ("新建目录…", "Ctrl+Alt+N", host.add_directory, True),
        ("新建 Python 包…", "", lambda: host.file_actions.command("package"), True),
        ("打开工作目录", "Ctrl+Alt+E", host.show_directory, True),
        ("保存所有草稿", "Ctrl+S", host.save_all, True),
        ("转换文件格式…", "Ctrl+Alt+T", host.open_conversion, True),
        ("当前文件另存为副本", "Ctrl+Shift+S", host.export_current, True),
        ("重新扫描文件夹", "Ctrl+R", host.refresh, True),
        ("退出", "Alt+F4", host.close, False),
    ])
    menu("编辑", [
        ("查找", "Ctrl+F", host.show_search, True),
        ("跳转至行", "Ctrl+G", host.goto_line, True),
        ("格式化当前文件", "Ctrl+Alt+L", host.format_current, True),
        ("写需求", "Ctrl+Alt+I", lambda: host.show_assistant(False), True),
        ("追加需求到文件末尾", "", lambda: host.append_requirement(""), True),
        ("AI 对话", "Ctrl+L", lambda: host.show_assistant(True), True),
        ("切换助手栏", "Ctrl+Shift+A", host.toggle_assistant, True),
        ("关闭当前标签", "Ctrl+W", lambda: host.close_tab(host.tabs.currentIndex()), True),
    ])
    menu("生成与运行", [
        ("预览生成", "Ctrl+Return", host.open_generation, True),
        ("查看执行计划…", "", host.open_actions, True),
        ("提取数据并更新引用…", "", lambda: host.open_generation(mode="extract"), True),
        ("生成并去运行", "Ctrl+F5", lambda: host.open_generation(guided=True), True),
        ("版本差异", "Ctrl+Alt+D", host.open_revision_changes, True),
        ("运行", "F5|Shift+F10", host.open_run, True),
        ("停止", "Ctrl+F2", lambda: host.bottom.runner.stop_run(), True),
        ("重新运行", "Ctrl+Shift+F10", lambda: host.bottom.runner.rerun(), True),
        ("更多运行配置", "", lambda: host.bottom.runner.configure(), True),
        ("仅检查语法", "", lambda: host.bottom.runner.start(launch=False), True),
        ("配置 Python 解释器", "Ctrl+Alt+Y", host.open_interpreters, True),
        ("Python 包与模块", "Ctrl+Alt+P", host.open_modules, True),
        ("用 PyCharm 打开", "", host.open_pycharm, True),
        ("需求验收", "F6", host.open_acceptance, True),
        ("项目记忆", "", host.open_memory, True),
    ])
    menu("分析", [
        ("代码审查与说明书", "F7", host.open_review, True),
        ("架构图", "", host.open_lab, True),
        ("语义检索", "", lambda: host.open_lab(1), True),
        ("性能热点", "", lambda: host.open_lab(2), True),
        ("生成评价", "", lambda: host.open_lab(3), True),
        ("OpenAI 模型工具", "Ctrl+Alt+G", host.open_cloud_tools, False),
        ("用量与费用", "", host.open_activity, False),
    ])
    options = menu("选项", [
        ("模型与密钥", "Ctrl+,", host.open_settings, False),
        ("离线演示", "", host.demo, False),
        ("关于 ReviewDesk", "", host.about, False),
    ])
    options.addAction(host.pond.action)
    options.addSeparator()
    options.addAction(host.effects)
    options.addAction("点击反馈…", host.open_feedback)


def update_permissions(host):
    active = bool(host.revision)
    for action in host.project_actions:
        action.setEnabled(active)
    if not hasattr(host, "tabs"):
        return
    for name in ("saveFile", "addIntent", "generate", "run", "addFile", "addDirectory", "attachFiles", "newTab", "openMemory", "format"):
        host.findChild(QPushButton, name).setEnabled(active and host.editable)
