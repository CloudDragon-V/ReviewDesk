"""Native illustrated journal. Decode only discovered pictures requested by the view."""
from functools import partial

from PySide6.QtCore import QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .generation_widgets import button, label
from .pond_assets import asset
from .pond_rules import CATALOG, ITEMS, QUALITIES

_CENTER = Qt.AlignmentFlag.AlignCenter
_TAG = Qt.ItemDataRole.UserRole
_GRADES = {q['id']: q['name'] for q in QUALITIES}
_INKS = dict(zip(_GRADES, ('#b9cfc3', '#91deb0', '#85cdff', '#d7adff', '#ffcf75'), strict=True))


def _decode(key: str) -> QImage:
    reader = QImageReader(str(asset('catalog/' + key + '.png')))
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 16_777_216:
        return QImage()
    reader.setScaledSize(size.scaled(256, 200, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


class PondArt(QObject):
    """Only one full-size transparent PNG is decoded at a time, off the UI thread."""
    ready = Signal(str)

    def __init__(self, dialog, host):
        super().__init__(dialog)
        self.dialog, self.host = dialog, host
        self.pictures: dict[str, QPixmap] = {}
        self.pending: dict[str, None] = {}
        self.loading = ''
        self.dispatch = QTimer(self)
        self.dispatch.setSingleShot(True)
        self.dispatch.timeout.connect(self._next)

    def picture(self, key: str) -> QPixmap | None:
        if key in self.pictures:
            return self.pictures[key]
        if key in ITEMS and key != self.loading:
            self.pending[key] = None
            if not self.loading and not self.dispatch.isActive():
                self.dispatch.start(0)
        return None

    def _next(self):
        if not self.dialog.isVisible():
            self.pending.clear()
            return
        if self.loading or not self.pending:
            return
        key, _ = self.pending.popitem()
        self.loading = key

        def finished(image: QImage):
            self.loading = ''
            self.pictures[key] = QPixmap.fromImage(image)
            self.ready.emit(key)
            if self.pending:
                self.dispatch.start(0)

        self.host.async_call(partial(_decode, key), finished, lambda _: finished(QImage()))


class CatchSlip(QFrame):
    """Last catch at the bank or the currently selected journal illustration and note."""

    def __init__(self, art: PondArt):
        super().__init__()
        self.setObjectName('catchSlip')
        self.art = art
        self.key = ''
        body = QHBoxLayout(self)
        body.setContentsMargins(12, 7, 12, 7)
        body.setSpacing(12)
        self.icon = QLabel()
        self.icon.setFixedSize(94, 74)
        self.icon.setAlignment(_CENTER)
        body.addWidget(self.icon)
        text = QVBoxLayout()
        text.setSpacing(2)
        body.addLayout(text, 1)
        self.kind, self.title, self.note = label(), label(), label()
        for field, name in zip((self.kind, self.title, self.note), ('slipKind', 'slipTitle', 'slipNote'), strict=True):
            field.setObjectName(name)
            text.addWidget(field)
        art.ready.connect(self._refresh)

    def _refresh(self, key: str):
        if key == self.key and key:
            current = self.icon.pixmap()
            if not current.isNull() and current.devicePixelRatio() == self.devicePixelRatioF():
                return
            image = self.art.picture(key)
            if image and not image.isNull():
                icon = image.scaled(self.icon.size()*self.devicePixelRatioF(), Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
                icon.setDevicePixelRatio(self.devicePixelRatioF())
                self.icon.setPixmap(icon)

    def show_item(self, key: str, records: dict, size: float | None = None):
        discovered = key if key in records else ''
        if self.key != discovered:
            self.key = discovered
            self.icon.clear()
        if not self.key:
            self.icon.setText('？')
            self.kind.setText('岸边手记')
            self.title.setText('等待第一次发现' if not key else '尚未发现  ·  ' + ITEMS[key]['category'])
            self.note.setText('收竿后会记下渔获、尺寸和札记。' if not key else '钓到它之后，就能读到这页札记。')
            return
        item, record = ITEMS[key], records[key]
        heading = '图鉴札记' if size is None else '初次发现' if record['count'] == 1 else '最近渔获'
        self.kind.setText(f"{heading}   /   {_GRADES[item['quality']]}   ·   {item['category']}   ·   {record['count']} 次")
        measure = f"纪录 {record['best']:g} cm" if size is None else f"{size:g} cm"
        self.title.setText(f"{item['name']}    {measure}")
        self.note.setText(item['note'])
        self._refresh(key)


class _Cards(QStyledItemDelegate):
    def __init__(self, book):
        super().__init__(book)
        self.book = book

    def paint(self, painter: QPainter, option, index):
        key = index.data(_TAG)
        item = ITEMS[key]
        record = self.book.records.get(key)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        area = option.rect.adjusted(4, 4, -4, -4)
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        painter.setPen(QColor('#79dabe' if selected else '#355650' if record else '#284443'))
        painter.setBrush(QColor('#214e48' if selected else '#153836' if record else '#102b2b'))
        painter.drawRoundedRect(area, 10, 10)
        painter.translate(area.topLeft())
        w, h = area.width(), area.height()
        font = QFont(option.font)

        def line(text, y, height, color, pixels, bold=False):
            font.setPixelSize(pixels)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRect(2, y, w-4, height), _CENTER, text)

        grade = item['quality']
        line(_GRADES[grade] + '  ·  ' + item['category'], 4, 21, _INKS[grade], 11)
        if record:
            pic = self.book.art.picture(key)
            if pic and not pic.isNull():
                target = pic.size().scaled(w-12, h-74, Qt.AspectRatioMode.KeepAspectRatio)
                painter.drawPixmap(QRect((w-target.width())//2, 25+(h-74-target.height())//2,
                                         target.width(), target.height()), pic)
            line(item['name'], h-46, 23, '#edf6e7', 13, True)
            line(f"{record['count']} 次  ·  {record['best']:g} cm", h-24, 20, '#b9d4c8', 11)
        else:
            line('?', 22, h-65, '#4e7771', 35, True)
            line('待发现', h-41, 30, '#88aaa2', 12)
        painter.restore()


class _Grid(QListWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(1, self.viewport().width() - 4)
        size = QSize(width // max(1, width // 122), 154)
        if size != self.gridSize():
            self.setGridSize(size)


class CatchBook(QWidget):
    """Keyboard-navigable collection with the same hidden identities and quality filters."""

    def __init__(self, art: PondArt):
        super().__init__()
        self.art = art
        self.records: dict = {}
        self.quality = ''
        self._rows: dict[str, QListWidgetItem] = {}
        self._view = None
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        filters = QHBoxLayout()
        filters.setSpacing(5)
        body.addLayout(filters)
        self.group = QButtonGroup(self)
        for grade in ({'id': '', 'name': '全部'}, *QUALITIES):
            code = grade['id']
            choice = button(grade['name'], 'grade_' + code, partial(self._select, code))
            choice.setProperty('grade', True)
            choice.setCheckable(True)
            self.group.addButton(choice)
            choice.setChecked(not code)
            filters.addWidget(choice)
        self.found = QCheckBox('只看已发现')
        self.found.setObjectName('caughtOnly')
        self.found.toggled.connect(self.refresh)
        filters.addWidget(self.found)
        self.grid = _Grid()
        self.grid.setObjectName('pondEntries')
        self.grid.setAccessibleName('渔获图鉴，选择已发现条目阅读札记')
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setUniformItemSizes(True)
        self.grid.setGridSize(QSize(128, 154))
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid.setItemDelegate(_Cards(self))
        self.grid.currentItemChanged.connect(self._read)
        body.addWidget(self.grid, 1)
        self.empty = label('这一页还没有渔获，去池边抛一竿吧。')
        self.empty.setAlignment(_CENTER)
        body.addWidget(self.empty, 1)
        self.slip = CatchSlip(art)
        body.addWidget(self.slip)
        art.ready.connect(self._picture_ready)

    def _picture_ready(self, key: str) -> None:
        if self.grid.isVisible() and key in self._rows:
            self.grid.viewport().update(self.grid.visualItemRect(self._rows[key]))

    def _select(self, quality, *_args):
        self.quality = quality
        self.refresh()

    def _read(self, current, _previous):
        if current:
            self.slip.show_item(current.data(_TAG), self.records)

    def refresh(self) -> None:
        """Keep selection and scroll position across ticks and equivalent save reloads."""
        found = self.found.isChecked()
        if self._view == (self.quality, found, self.records):
            return
        self._view = self.quality, found, {k: record.copy() for k, record in self.records.items()}
        old = self.grid.currentItem()
        keep = old.data(_TAG) if old else ''
        self._rows.clear()
        self.grid.clear()
        first = None
        for entry in CATALOG:
            key = entry['id']
            if self.quality and entry['quality'] != self.quality or found and key not in self.records:
                continue
            name = entry['name'] if key in self.records else '待发现'
            title = f"{name}，{_GRADES[entry['quality']]}，{entry['category']}"
            row = QListWidgetItem(title, self.grid)
            row.setData(_TAG, key)
            row.setSizeHint(QSize(120, 150))
            self._rows[key] = row
            if key in self.records and first is None:
                first = row
        any_rows = bool(self._rows)
        self.grid.setVisible(any_rows)
        self.slip.setVisible(any_rows)
        self.empty.setVisible(not any_rows)
        if any_rows:
            current = self._rows.get(keep) or first or self.grid.item(0)
            self.grid.setCurrentItem(current)
            if self.grid.row(current) < 8:
                self.grid.scrollToTop()
