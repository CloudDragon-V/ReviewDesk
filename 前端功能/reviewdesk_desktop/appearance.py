"""Composition of the daylight canvas and its native keyboard-accessible controls."""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QActionGroup, QColor, QPalette
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .generation_widgets import button, label
from .motion import Reveal
from .porcelain import Composer, Headline, MotionSwitch
from .skyline import NeonSky
from .theme import style

__all__ = ["home_screen", "panel", "plain", "row", "style"]


def panel(name: str, pad=12, horizontal=False):
    widget = QWidget()
    widget.setObjectName(name)
    layout = QHBoxLayout(widget) if horizontal else QVBoxLayout(widget)
    layout.setContentsMargins(pad, pad, pad, pad)
    layout.setSpacing(10)
    return widget, layout


def row(parent, *widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for child in widgets:
        if child is None:
            layout.addStretch()
        else:
            layout.addWidget(child)
    parent.addLayout(layout)
    return layout


def plain(text: str, name="") -> QLabel:
    item = label(text)
    item.setObjectName(name)
    item.setWordWrap(False)
    item.setTextFormat(Qt.TextFormat.PlainText)
    return item


def _control(title, name, action, symbol, color="#485985"):
    from .navigation import icon
    widget = button(title, name, action)
    widget.setProperty("lightSurface", True)
    widget.setIcon(icon(symbol, color))
    return widget


def _recent(host):
    recent = QListWidget()
    host.recent = recent
    recent.setObjectName("recentProjects")
    recent.setAccessibleName("最近项目")
    recent.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    recent.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    recent.setFixedWidth(296)
    menu = QMenu(host.sky)
    menu.setObjectName("recentMenu")
    container = QWidgetAction(menu)
    container.setDefaultWidget(recent)
    menu.addAction(container)

    def open_recent(item):
        if menu.isVisible():
            menu.close()
            host.open_project(item)

    def show_recent():
        recent.setFixedHeight(min(260, max(1, recent.count()) * 39 + 4))
        # QMenu caches the size of QWidgetAction, even when project count changes.
        menu.removeAction(container)
        menu.addAction(container)
        menu.popup(trigger.mapToGlobal(QPoint(0, trigger.height()+7)))
        recent.setFocus()

    recent.itemClicked.connect(open_recent)
    recent.itemActivated.connect(open_recent)
    trigger = _control(" 最近项目", "recentButton", show_recent, "history")
    return trigger


def _effects(host):
    switch = MotionSwitch()
    host.motion_switch = switch
    switch.setChecked(host.effects.isChecked())
    switch.toggled.connect(host.effects.setChecked)
    host.effects.toggled.connect(switch.setChecked)
    menu = QMenu(host.sky)
    menu.setObjectName("particleMenu")
    group = QActionGroup(menu)
    names = ("关闭", "轻盈", "丰盈")
    choice = _control("", "particleChoice", lambda: menu.popup(
        choice.mapToGlobal(QPoint(0, -menu.sizeHint().height()-6))), "assistant", "#7260bf")
    choice.setToolTip("在插画上移动鼠标或点击，试试光尘与涟漪。")
    choice.setEnabled(switch.isChecked())
    host.effects.toggled.connect(choice.setEnabled)
    host.particle_button = choice

    def apply(level, save=True):
        host.sky.set_particles(level)
        choice.setText(f" 粒子 · {names[level]}  ⌄")
        group.actions()[level].setChecked(True)
        if save:
            host.settings.setValue("interface/particles", level)
            host.settings.sync()

    for index, text in enumerate(names):
        action = menu.addAction(text)
        action.setCheckable(True)
        action.triggered.connect(lambda checked=False, i=index: apply(i))
        group.addAction(action)
    value = str(host.settings.value("interface/particles", "2"))
    apply(int(value) if value in ("0", "1", "2") else 2, False)
    return switch, choice


def _composer(host):
    from .navigation import icon
    card = Composer()
    card.setMaximumHeight(286)
    area = QVBoxLayout(card)
    area.setContentsMargins(29, 19, 29, 31)
    area.setSpacing(9)
    host.new_name = QLineEdit()
    host.new_name.setObjectName("newName")
    host.new_name.setPlaceholderText("项目名称（可选）")
    host.new_name.setMaxLength(150)
    project = plain("")
    project.setPixmap(icon("folder", "#777eaa").pixmap(17, 17))
    row(area, project, host.new_name, plain("main.py", "homeFile")).setStretch(1, 1)
    line = QWidget()
    line.setObjectName("divider")
    line.setFixedHeight(1)
    area.addWidget(line)
    host.prompt = QPlainTextEdit()
    host.prompt.setObjectName("newIntent")
    host.prompt.setPlaceholderText("你想让程序做什么？\n例如，计算平均成绩，忽略空行和无效值。")
    host.prompt.setMinimumHeight(70)
    host.prompt.setMaximumHeight(128)
    for edit in (host.new_name, host.prompt):
        edit.setAccessibleName(edit.placeholderText().splitlines()[0])
        edit.installEventFilter(card)
        palette = edit.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#6a7794"))
        edit.setPalette(palette)
    area.addWidget(host.prompt, 1)
    create = _control(" 创建并预览", "createPreview", lambda: host.create_project(True), "assistant", "#ffffff")
    blank = _control(" 打开编辑器", "createBlank", host.create_project, "code", "#525d87")
    row(area, blank, None, create)
    return card


def home_screen(host):
    from .navigation import BrandMark

    host.sky = NeonSky()
    root = QHBoxLayout(host.sky)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    root.addStretch(6)
    main, center = panel("welcome", 0)
    main.setMinimumWidth(410)
    main.setMaximumWidth(692)
    center.setContentsMargins(0, 16, 0, 15)
    center.setSpacing(0)

    history = _recent(host)
    settings = _control(" 模型与密钥", "homeSettings", host.open_settings, "settings")
    header = row(center, BrandMark(home=True, size=37), plain("ReviewDesk", "brand"), None, history, settings)
    header.setContentsMargins(5, 0, 6, 0)
    header.setSpacing(5)
    center.addStretch(5)
    title = Headline()
    host.sky.phaseChanged.connect(title.set_phase)
    lead = plain("用自然语言描述需求，预览代码，再确认运行。", "lead")
    text = QVBoxLayout()
    text.setContentsMargins(10, 0, 0, 12)
    text.setSpacing(5)
    text.addWidget(title, 1)
    text.addWidget(lead)
    center.addLayout(text, 3)
    host.sky.controls = _composer(host)
    center.addWidget(host.sky.controls, 8)
    demo = _control(" 离线示例", "openDemo", host.demo, "run", "#7554b3")
    demo.setToolTip("体验三个文件联动生成，无需密钥。")
    actions = row(center, _control(" 打开文件夹", "openFolder", host.open_folder, "folder", "#397972"),
                  _control(" 导入文件", "importFiles", host.import_files, "import", "#4366ac"),
                  None, demo)
    actions.setContentsMargins(8, 0, 8, 0)
    center.addStretch(6)

    switch, choice = _effects(host)
    gallery = _control(" 观景", "viewArt", lambda: host.sky.gallery(True), "split")
    gallery.setToolTip("隐藏输入区和鱼塘。移动或点击画面与粒子互动，按 Esc 返回。")
    foot = row(center, switch, choice, None, gallery)
    foot.setContentsMargins(11, 0, 0, 0)
    root.addWidget(main, 43)
    root.addStretch(51)
    sky = host.sky
    sky.content = main
    sky.back = _control(" 返回工作台   Esc", "leaveArt", lambda: sky.gallery(False), "home")
    sky.back.setParent(sky)
    sky.back.move(24, 20)
    sky.back.hide()
    sky.shimmer = Reveal(sky)
    return sky
