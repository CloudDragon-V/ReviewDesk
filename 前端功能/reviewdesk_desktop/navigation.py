"""Icon rail and hierarchical project navigation for a single Qt main window."""

from bisect import bisect_left
from collections.abc import Callable
from functools import lru_cache, partial
from pathlib import Path
from typing import cast

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QMimeData,
    QPointF,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDrag,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QToolButton, QTreeWidget, QTreeWidgetItem, QWidget
from reviewdesk import project_files

from .appearance import panel
from .motion import motion_enabled
from .tree_directory import TREE_LIMIT, list_level
from .tree_icons import HINT, TreeLabels, folder_icon


def _shape(*lines, rings=()) -> QPainterPath:
    """Combine lines and circles in a resolution-independent 24-unit grid."""
    path = QPainterPath()
    for line in lines:
        path.moveTo(line[0], line[1])
        for i in range(2, len(line), 2):
            path.lineTo(line[i], line[i + 1])
    for x, y, radius in rings:
        path.addEllipse(QPointF(x, y), radius, radius)
    return path


GLYPHS = {
    "folder": _shape((2, 18, 2, 5, 3, 4, 9, 4, 12, 7, 20, 7, 21, 8, 21, 10),
                     (2, 19, 5, 11, 22, 11, 19, 20, 3, 20, 2, 19)),
    "code": _shape((7, 6, 1, 12, 7, 18), (17, 6, 23, 12, 17, 18), (14, 3, 10, 21)),
    "search": _shape((15, 15, 21, 21), rings=[(10, 10, 7)]),
    "graph": _shape((6, 15, 10, 8), (14, 8, 18, 15), (8, 18, 16, 18),
                    rings=[(5, 18, 3), (12, 5, 3), (19, 18, 3)]),
    "review": _shape((12, 2, 21, 6, 20, 14, 17, 18, 12, 22, 7, 18, 4, 14, 3, 6, 12, 2),
                     (8, 12, 11, 15, 16, 9)),
    "test": _shape((8, 3, 16, 3), (9, 3, 9, 9, 3, 19, 4, 21, 20, 21, 21, 19, 15, 9, 15, 3),
                   (7, 14, 17, 14)),
    "run": _shape((6, 3, 21, 12, 6, 21, 6, 3)),
    "add": _shape((4, 12, 20, 12), (12, 4, 12, 20)),
    "save": _shape((3, 3, 16, 3, 21, 8, 21, 21, 3, 21, 3, 3),
                   (8, 3, 8, 9, 15, 9, 15, 3), (8, 21, 8, 14, 16, 14, 16, 21)),
    "settings": _shape((12, 1.5, 21, 7, 21, 17, 12, 22.5, 3, 17, 3, 7, 12, 1.5),
                       rings=[(12, 12, 4)]),
    "history": _shape((3, 3, 3, 9, 9, 9), (12, 7, 12, 12, 16, 14)),
    "split": _shape((2, 4, 22, 4, 22, 20, 2, 20, 2, 4), (14, 4, 14, 20)),
    "import": _shape((3, 14, 3, 20, 21, 20, 21, 14), (12, 2, 12, 15), (7, 10, 12, 15, 17, 10)),
    "home": _shape((2, 11, 12, 3, 22, 11), (5, 9, 5, 21, 10, 21, 10, 15, 14, 15, 14, 21, 19, 21, 19, 9)),
    "chat": _shape((3, 4, 21, 4, 21, 17, 11, 17, 5, 21, 5, 17, 3, 17, 3, 4),
                   (7, 9, 17, 9), (7, 12.5, 13, 12.5)),
    "write": _shape((3, 21, 4, 15, 17, 2, 22, 7, 9, 20, 3, 21), (14, 5, 19, 10), (14, 21, 22, 21)),
    "assistant": _shape((10, 4, 13, 11, 19, 13, 13, 15, 10, 22, 7, 15, 1, 13, 7, 11, 10, 4),
                        (19, 2, 19, 8), (16, 5, 22, 5)),
    "python": _shape((6, 8, 6, 4, 8, 2, 16, 2, 18, 4, 18, 10, 16, 12, 8, 12, 6, 14, 6, 20, 8, 22, 16, 22,
                      18, 20, 18, 16), (11, 7, 3, 7, 1.5, 9, 1.5, 15, 3, 17, 6, 17),
                     (13, 17, 21, 17, 22.5, 15, 22.5, 9, 21, 7, 18, 7),
                     rings=[(9.5, 4.8, .35), (14.5, 19.2, .35)]),
}
GLYPHS["history"].arcMoveTo(3, 3, 18, 18, 159)
GLYPHS["history"].arcTo(3, 3, 18, 18, 159, -315)


def _stroke(color: QColor, width: float = 1.8) -> QPen:
    pen = QPen(color, width)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


@lru_cache(maxsize=64)
def icon(name: str, color="#a9bcdc") -> QIcon:
    """Rasterize at 4× once for tab, menu and file-tree icons, including on high-DPI screens."""
    image = QPixmap(96, 96)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(4, 4)
        painter.setPen(_stroke(QColor(color), 2))
        painter.drawPath(GLYPHS[name])
    result = QIcon(image)
    result.addPixmap(image, QIcon.Mode.Selected)
    return result


class BrandMark(QWidget):
    """Angular R mark, drawn in device-independent coordinates."""

    outline = _shape((2, 1, 17, 1, 22, 6, 22, 11, 17, 16, 23, 23, 16, 23,
                      8, 13, 14.5, 13, 17, 10, 17, 8, 15, 6, 2, 6, 2, 1),
                     (2, 9, 7, 9, 7, 20, 2, 23, 2, 9))

    def __init__(self, home: bool = False, size: int | None = None):
        super().__init__()
        self.setObjectName("brandMark")
        self.setAccessibleName("ReviewDesk")
        self.home = home
        self.setFixedSize(size or 52, size or 44)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            extent = min(self.width(), self.height(), 40) * .8
            painter.translate((self.width() - extent) / 2, (self.height() - extent) / 2)
            painter.scale(extent / 24, extent / 24)
            ink = QLinearGradient(3, 1, 20, 23)
            ink.setColorAt(0, QColor("#278e96" if self.home else "#99efcf"))
            ink.setColorAt(.55, QColor("#4f6fc7" if self.home else "#9fc3ff"))
            ink.setColorAt(1, QColor("#8a5fb3" if self.home else "#ceb1fa"))
            painter.fillPath(self.outline, ink)


class _Feedback(QVariantAnimation):
    """Interrupt one visual state without resetting the other button states."""

    def __init__(self, owner):
        super().__init__(owner)
        self.amount = 0.
        self.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.valueChanged.connect(self._advance)

    def _advance(self, value):
        if self.state() == QAbstractAnimation.State.Running and not motion_enabled():
            self.stop()
            value = self.endValue()
        self.amount = value
        cast(QWidget, self.parent()).update()

    def go(self, target, duration):
        self.stop()
        if not motion_enabled() or not cast(QWidget, self.parent()).isVisible() or self.amount == target:
            self._advance(target)
            return
        self.setDuration(duration)
        self.setStartValue(self.amount)
        self.setEndValue(target)
        self.start()


class RailButton(QToolButton):
    """Native keyboard control with interruptible hover, selection and pressure."""

    def __init__(self, name: str, title: str, home=False):
        super().__init__()
        self.setFixedSize(52, 50)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setText(title)
        self.setIconSize(QSize(22, 22))
        self.setIcon(icon(name))
        self.setToolTip(title)
        self.setAccessibleName(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shape = GLYPHS[name]
        self.home = home
        self.fade = _Feedback(self)
        self.chosen = _Feedback(self)
        self.pressure = _Feedback(self)
        self.toggled.connect(lambda checked: self.chosen.go(float(checked), 195))
        self.pressed.connect(lambda: self.pressure.go(1., 85))
        self.released.connect(lambda: self.pressure.go(0., 170))

    @property
    def level(self):
        return self.fade.amount

    def _hover(self, target):
        self.fade.go(target, 145 if target else 185)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover(0.0)

    def hideEvent(self, event):
        for feedback in (self.fade, self.pressure, self.chosen):
            feedback.stop()
            feedback.amount = 0.
        self.chosen.amount = float(self.isChecked())
        super().hideEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setOpacity(1 if self.isEnabled() else .42)
            amount = self.level
            active = self.chosen.amount
            pressed = self.pressure.amount
            inset = .75 + pressed * 1.5
            plate = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
            p.setPen(Qt.PenStyle.NoPen)
            back = QLinearGradient(0, 0, 48, 50)
            opacity = round(26 * amount + 43 * active + 24 * pressed)
            back.setColorAt(0, QColor(113, 154, 235, opacity))
            back.setColorAt(1, QColor(190, 155, 253, round(opacity * .55)))
            p.setBrush(back)
            p.drawRoundedRect(plate, 9, 9)
            if active:
                ribbon = QLinearGradient(0, 10, 0, 40)
                ribbon.setColorAt(0, QColor("#b49ef0"))
                ribbon.setColorAt(1, QColor("#83efd3"))
                p.setBrush(ribbon)
                p.drawRoundedRect(QRectF(.5, 25 - 14 * active, 2.75, 28 * active), 1.3, 1.3)
            if self.hasFocus():
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(_stroke(QColor("#977cc9" if self.home else "#ac9fdf"), 1))
                p.drawRoundedRect(plate, 9, 9)
            if self.home:
                color = QColor(round(84 - 32 * amount), round(98 - 32 * amount), 145)
            else:
                color = QColor(round(163 + 65 * amount * (1 - active)),
                               round(179 + 61 * max(amount, active)), round(210 + 45 * amount + 10 * active * (1 - amount)))
            p.save()
            p.translate(26, 17 + pressed - .8 * amount)
            scale = .91 + .065 * amount - .1 * pressed
            p.scale(scale, scale)
            p.translate(-12, -12)
            p.setPen(_stroke(color))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(self.shape)
            p.restore()
            font = p.font()
            font.setPixelSize(12)
            font.setBold(self.isChecked())
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(0, 28, 52, 19), Qt.AlignmentFlag.AlignCenter, self.text())


def rail(host, home=False):
    widget, items = panel("activityRail", 4)
    widget.setFixedWidth(62)
    items.setContentsMargins(5, 5, 5, 5)
    items.setSpacing(3)
    items.addWidget(BrandMark(home=home))

    def tool(name, title, fn, selected=False):
        btn = RailButton(name, title, home=home)
        btn.setObjectName(("homeRail" if home else "rail") + name.capitalize())
        if selected:
            btn.setCheckable(True)
            btn.setChecked(True)
        btn.clicked.connect(lambda: fn())
        items.addWidget(btn)
    if home:
        tool("add", "新建", lambda: host.prompt.setFocus())
        tool("folder", "打开", host.open_folder)
        tool("import", "导入", host.import_files)
    else:
        tool("folder", "项目", host.toggle_tree, True)
        tool("search", "检索", lambda: host.open_lab(1))
        tool("python", "包管理", host.open_modules)
        tool("graph", "架构", host.open_lab)
        tool("review", "审查", host.open_review)
        tool("test", "验收", host.open_acceptance)
        tool("chat", "对话", lambda: host.show_assistant(True))
    items.addStretch()
    tool("history", "任务", lambda: host.open_activity(history=True))
    tool("settings", "设置", host.open_settings)
    return widget


_FOLDER = Qt.ItemDataRole.UserRole + 1
_LIBRARIES = {'.venv', 'venv', 'env', 'virtualenv', '.virtualenvs', 'site-packages', '__pypackages__'}


def _order(path: str) -> tuple:
    parts = path.split('/')
    return tuple((i == len(parts)-1, name.casefold(), name) for i, name in enumerate(parts))


class ProjectTree(QTreeWidget):
    """The full relative path is the identity, even for duplicate leaf names."""

    moveRequested = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setAutoExpandDelay(480)
        self.setDropIndicatorShown(True)
        self._dragging = ""
        self.setIndentation(19)
        self.setIconSize(QSize(18, 18))
        self.setItemDelegate(TreeLabels(self))
        self.setUniformRowHeights(True)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setObjectName("fileList")
        self.setAccessibleName("项目文件")
        self.py = icon("python", "#93dfd5")
        self.data_icon = icon("code", "#ffc787")
        self.asset_icon = icon("review", "#abc3ff")
        self.nodes = {}
        self.folders = {}
        self.root_item = None
        self._serial = 0
        self._query = ''
        self._extras = {}
        self._extra_count = 0
        self._listed = set()
        self._levels = {}
        self._restore = set()
        self._before_search = set()
        self.itemExpanded.connect(self._expand)

    def drawBranches(self, painter, rect, index):
        """Retain native expand/collapse hit targets and draw visible directory chevrons."""
        painter.save()
        center = rect.center().y()
        right = rect.right() - self.indentation() // 2
        painter.setPen(QColor("#253352"))
        for x in range(right - self.indentation(), rect.left(), -self.indentation()):
            painter.drawLine(x, rect.top(), x, rect.bottom())
        if self.model().hasChildren(index):
            painter.translate(right, center)
            if self.isExpanded(index):
                painter.rotate(90)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(_stroke(QColor("#95a7c8"), 1.5))
            painter.drawLine(-1, -3, 2, 0)
            painter.drawLine(2, 0, -1, 3)
        painter.restore()

    def relative(self, item) -> str | None:
        """The root is empty, folders end in /, and preview-only rows have no editable path."""
        if item is None:
            return ""
        path = item.data(0, _FOLDER)
        return path if path is not None else item.data(0, Qt.ItemDataRole.UserRole)

    def reveal_folder(self, path: str) -> None:
        """Keep folder selection separate from the tab that owns the current editor."""
        item = self.folders.get(path) if path else self.root_item
        if item is not None:
            self.setCurrentItem(item)
            item.setExpanded(True)
            self.scrollToItem(item)

    def mousePressEvent(self, event):
        # Opening a context menu must not open a file or interrupt the current draft.
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def startDrag(self, supported):
        item = self.currentItem()
        path = self.relative(item)
        if not path or item is None:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData("application/x-reviewdesk-tree", b"move")
        drag.setMimeData(mime)
        drag.setPixmap(item.icon(0).pixmap(24, 24))
        self._dragging = path
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._dragging = ""

    def _drop_folder(self, event):
        if event.source() is self and self._dragging:
            dest = self.relative(self.itemAt(event.position().toPoint()))
            if dest is not None and (not dest or dest.endswith("/")):
                origin = self._dragging.rstrip("/")
                if not dest.startswith(origin + "/") and dest.rstrip("/") != origin.rpartition("/")[0]:
                    return dest
        return None

    def dragEnterEvent(self, event):
        if event.source() is self and self._dragging:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._drop_folder(event) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        dest = self._drop_folder(event)
        if dest is None:
            event.ignore()
            return
        event.acceptProposedAction()
        self.moveRequested.emit(self._dragging, dest)

    def icon_for(self, path):
        if path.lower().endswith((".py", ".pyw")):
            return self.py
        if path.lower().endswith((".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".toml", ".ini", ".sql")):
            return self.data_icon
        return self.asset_icon

    def _folder(self, prefix: str, name: str, hidden: bool = False) -> QTreeWidgetItem:
        row = QTreeWidgetItem([name])
        row.setData(0, _FOLDER, prefix)
        if self._root:
            row.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        lower = name.casefold()
        if not prefix:
            kind = 'project'
            font = row.font(0)
            font.setBold(True)
            row.setFont(0, font)
            row.setToolTip(0, str(self._root or name))
        else:
            self.folders[prefix] = row
            kind = 'folder'
            if lower in _LIBRARIES:
                kind = 'library'
                row.setData(0, HINT, 'library根目录')
            elif lower in {'test', 'tests'}:
                kind = 'tests'
            elif prefix + '__init__.py' in self._paths:
                kind = 'package'
            if hidden or lower.startswith('.') or project_files._ignored(lower):
                row.setForeground(0, QColor('#f0ac70'))
            row.setToolTip(0, prefix)
        row.setIcon(0, folder_icon(kind))
        return row

    def populate(self, paths, *, title: str = '', directories=(), root: Path | None = None,
                 async_call: Callable | None = None, expanded=()) -> None:
        """Start from the workspace manifest. Only a linked root can add local names."""
        self._serial += 1
        self._query = ''
        self._root = Path(root) if root and async_call else None
        self._submit = async_call
        self._paths = set(paths)
        self.nodes.clear()
        self.folders.clear()
        self._extras.clear()
        self._extra_count = 0
        self._listed.clear()
        self._levels.clear()
        self._restore = set(expanded)
        self.clear()
        self.root_item = None
        if self._root and not title:
            title = self._root.name or str(self._root)
        if title:
            self.root_item = self._folder('', title)
        self._before_search.clear()
        entries = self._paths.union(d + '/' for d in directories)
        for path in sorted(entries, key=_order):
            parent = self.root_item or self.invisibleRootItem()
            prefix = ""
            *parts, name = path.split("/")
            for part in parts:
                prefix += part + "/"
                if prefix not in self.folders:
                    parent.addChild(self._folder(prefix, part))
                parent = self.folders[prefix]
            if not name:
                continue
            parent.addChild(self._leaf(path, name))
        if self.root_item:
            # Attach the completed subtree once rather than notifying views for every file.
            self.addTopLevelItem(self.root_item)
            self.root_item.setExpanded(True)
            # Project refresh holds an outer signal blocker while replacing rows.
            self._expand(self.root_item)
            for prefix in tuple(self._restore):
                if prefix in self.folders:
                    self._restore_folder(prefix)
        else:
            self.expandToDepth(0)

    def _restore_folder(self, prefix):
        self._restore.discard(prefix)
        folder = self.folders[prefix]
        folder.setExpanded(True)
        # setExpanded() may run under QSignalBlocker. Reopen the lazy level too.
        self._expand(folder)

    def preview_levels(self) -> tuple[str, ...]:
        """Snapshot already loaded names for the background rescan, without opening new folders."""
        return tuple(self._levels)

    def expanded_folders(self) -> set[str]:
        """Keep transient search results from triggering directory I/O on refresh."""
        if self._query:
            return self._before_search - {''}
        return {path for path, item in self.folders.items() if item.isExpanded()}

    def refresh_leaves(self, added: set[str], removed: set[str], levels: dict) -> bool:
        """Apply small file deltas in place when the folder and preview structure is unchanged."""
        if (not self.root_item or len(added) + len(removed) > 64 or levels.keys() != self._levels.keys()
                or self._listed != levels.keys()):
            return False
        if any(path in self._extras or ('/' in path and path.rpartition('/')[0] + '/' not in self.folders)
               for path in added) or not removed.issubset(self.nodes):
            return False
        for prefix, snapshot in levels.items():
            prior, truncated = self._levels[prefix]
            if snapshot is None or snapshot[1] != truncated:
                return False
            if prior == snapshot[0]:
                continue
            old = {row for row in prior if prefix + row[0] not in removed}
            new = {row for row in snapshot[0] if prefix + row[0] not in added}
            if old != new:
                return False
        self._levels.update(levels)
        if not added and not removed:
            return True
        with QSignalBlocker(self):
            for path in removed:
                node = self.nodes.pop(path)
                node.parent().removeChild(node)
            for path in added:
                directory, _, name = path.rpartition('/')
                parent = self.folders[directory + '/'] if directory else self.root_item
                low, high = 0, parent.childCount()
                while low < high:
                    middle = (low + high) // 2
                    child = parent.child(middle)
                    assert child is not None
                    label = child.text(0)
                    if child.data(0, _FOLDER) is not None or (label.casefold(), label) < (name.casefold(), name):
                        low = middle + 1
                    else:
                        high = middle
                parent.insertChild(low, self._leaf(path, name))
            self._paths.difference_update(removed)
            self._paths.update(added)
            if self._query:
                self.apply_filter(self._query)
        return True

    def _leaf(self, path: str, name: str) -> QTreeWidgetItem:
        node = QTreeWidgetItem([name])
        node.setData(0, Qt.ItemDataRole.UserRole, path)
        node.setToolTip(0, path)
        node.setIcon(0, self.icon_for(path))
        self.nodes[path] = node
        return node

    def _expand(self, parent: QTreeWidgetItem) -> None:
        prefix = parent.data(0, _FOLDER)
        if not self._root or not self._submit or prefix is None or prefix in self._listed:
            return
        self._listed.add(prefix)
        if self._extra_count >= TREE_LIMIT:
            self._merge(parent, prefix, [], True)
            return
        ticket = self._serial

        def ready(result):
            if ticket == self._serial:
                self._merge(parent, prefix, *result)

        def failed(_message):
            if ticket == self._serial:
                self._listed.discard(prefix)
                parent.setToolTip(0, '目录已移除、被占用或无法安全读取，收起后可重试。')

        self._submit(partial(list_level, self._root, prefix), ready, failed)

    def _merge(self, parent: QTreeWidgetItem, prefix: str, rows: list, truncated: bool) -> None:
        """Merge newly revealed names without replacing selection or granting access."""
        self._levels[prefix] = (rows, truncated)
        children = [parent.child(i) for i in range(parent.childCount())]
        order = [(item.data(0, _FOLDER) is None, item.text(0).casefold(), item.text(0))
                 for item in children if item is not None]
        present = {key[1] for key in order}
        for name, folder, hidden in rows:
            if name.casefold() in present:
                continue
            if self._extra_count >= TREE_LIMIT:
                truncated = True
                break
            path = prefix + name
            if folder:
                node = self._folder(path + '/', name, hidden)
            else:
                node = QTreeWidgetItem([name])
                node.setIcon(0, self.icon_for(name))
                node.setForeground(0, QColor('#8a9bb6'))
                node.setData(0, HINT, '仅名称')
                node.setToolTip(0, path + '\n未纳入工作区，仅显示名称，不能打开或修改。')
                node.setFlags(node.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                self._extras[path] = node
            key = (not folder, name.casefold(), name)
            position = bisect_left(order, key)
            order.insert(position, key)
            parent.insertChild(position, node)
            self._extra_count += 1
            if folder and path + '/' in self._restore:
                self._restore_folder(path + '/')
        if truncated:
            note = QTreeWidgetItem(parent, ['已达到目录预览上限'])
            note.setFlags(Qt.ItemFlag.NoItemFlags)
        parent.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)
        if self._query:
            self.apply_filter(self._query)

    def apply_filter(self, text: str) -> None:
        """Search manifest and revealed names only. Filtering never walks the disk."""
        query = text.casefold()
        if not self._query and not query:
            return
        if query and not self._query:
            self._before_search = {key for key, row in self.folders.items() if row.isExpanded()}
            if self.root_item and self.root_item.isExpanded():
                self._before_search.add('')
        self._query = query
        visible = set()
        with QSignalBlocker(self):
            for group in (self.nodes, self._extras):
                for path, row in group.items():
                    match = query in path.casefold()
                    row.setHidden(not match)
                    if query and match:
                        visible.add(path.rpartition('/')[0] + '/')
            # Folders are inserted parent first, so children can mark their ancestors in one pass.
            for prefix, folder in reversed(self.folders.items()):
                match = prefix in visible or query in prefix.casefold()
                folder.setHidden(not match)
                if query and match:
                    visible.add(prefix[:-1].rpartition('/')[0] + '/')
                if prefix in visible or not query:
                    folder.setExpanded(prefix in visible or prefix in self._before_search)
            if self.root_item:
                self.root_item.setExpanded(bool(query) or '' in self._before_search)
