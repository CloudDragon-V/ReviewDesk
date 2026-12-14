"""Modeless pond and field journal for the native desktop."""
from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .appearance import plain, row
from .generation_widgets import button, label
from .motion import animate_dialog
from .pond_book import CatchBook, CatchSlip, PondArt
from .pond_music import PondMusic
from .pond_rules import CATALOG
from .pond_scene import PondScene

_PHASES = {
    'idle': ('水面很静', '抛出鱼线，就可以收起鱼塘继续写代码。', '抛竿'),
    'waiting': ('浮漂在水面上', '等鱼咬钩时，右下角的鱼塘会亮起。', '等鱼中'),
    'ready': ('鱼咬钩了', '鱼线绷紧了，随时可以收竿。', '收竿'),
}


class PondPanel(QDialog):
    """The dock owns progress. This window only presents confirmed changes."""

    def __init__(self, dock):
        super().__init__(dock.host, Qt.WindowType.Tool | Qt.WindowType.WindowCloseButtonHint)
        self.dock = dock
        self.setWindowTitle('像素鱼塘')
        self.setObjectName('pondPanel')
        self.setWindowIcon(dock.dock.icon())
        self.setStyleSheet(_STYLE)
        self.settings = dock.host.settings
        self.music = PondMusic(self)
        self.music.failed.connect(self._sound_failed)
        self.art = PondArt(self, dock.host)
        self.book = None
        self.placed = False
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 12, 16, 14)
        self.body.setSpacing(10)
        self._header()
        self.tabs = QButtonGroup(self)
        self.bank = button('池边', 'pondBank', self._bank)
        self.journal = button('渔获图鉴', 'pondBook', self._journal)
        tabs = row(self.body, self.bank, self.journal)
        for i, tile in enumerate((self.bank, self.journal)):
            tile.setProperty('pondTab', True)
            tile.setCheckable(True)
            self.tabs.addButton(tile)
            tabs.setStretch(i, 1)
        self.bank.setChecked(True)
        self.notice = label()
        self.notice.setObjectName('pondNotice')
        self.notice.hide()
        self.body.addWidget(self.notice)
        self.pages = QStackedWidget()
        self.body.addWidget(self.pages, 1)
        bank = QWidget()
        self.pages.addWidget(bank)
        side = QVBoxLayout(bank)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(10)
        self.scene = PondScene()
        self.scene.setMinimumSize(280, 158)
        self.scene.setAccessibleName('晨光中的林间池塘')
        self.scene.settled.connect(self.refresh_controls)
        side.addWidget(self.scene, 1)
        badge = QLabel('林间池塘   ·   晨光', self.scene)
        badge.setObjectName('pondCaption')
        badge.move(12, 12)
        badge.adjustSize()
        self.title, self.hint = plain('', 'pondPhase'), label()
        self.hint.setObjectName('pondHint')
        info = QVBoxLayout()
        info.setSpacing(3)
        info.addWidget(self.title)
        info.addWidget(self.hint)
        controls = QHBoxLayout()
        side.addLayout(controls)
        controls.setContentsMargins(4, 2, 4, 2)
        controls.addLayout(info, 1)
        self.rod = button('抛竿', 'pondRod', dock.act)
        self.rod.setMinimumSize(118, 43)
        controls.addWidget(self.rod)
        self.last = CatchSlip(self.art)
        side.addWidget(self.last)
        dock.host.effects.toggled.connect(self.scene.set_motion)
        self.scene.set_motion(dock.host.effects.isChecked())
        area = dock.host.screen().availableGeometry()
        self.resize(min(568, area.width()-42), min(657, area.height()-64))

    def _header(self):
        mark = QLabel()
        mark.setPixmap(self.dock.dock.icon().pixmap(QSize(39, 33), self.devicePixelRatioF()))
        captions = QVBoxLayout()
        captions.setSpacing(0)
        captions.addWidget(plain('C R E E K   J O U R N A L', 'pondEyebrow'))
        captions.addWidget(plain('像素鱼塘', 'pondName'))
        top = QHBoxLayout()
        self.body.addLayout(top)
        top.setSpacing(9)
        top.addWidget(mark)
        top.addLayout(captions)
        top.addStretch()
        self.mute = button('配乐', 'pondMute', self._sound)
        self.mute.setCheckable(True)
        self.mute.setChecked(bool(self.settings.value('pond/muted', False, type=bool)))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setObjectName('pondVolume')
        self.volume.setAccessibleName('鱼塘配乐音量')
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(86)
        self.volume.setSingleStep(5)
        saved = str(self.settings.value('pond/volume', 25))
        self.volume.setValue(int(saved) if saved.isdecimal() and len(saved) <= 3 and int(saved) <= 100 else 25)
        self.level = plain('', 'pondLevel')
        self.level.setFixedWidth(38)
        self.audio_error = ''
        self._sound()
        self.volume.valueChanged.connect(self._sound)
        for widget in (self.mute, self.volume, self.level, button('收起', 'pondFold', self.hide)):
            top.addWidget(widget)

    def _sound(self):
        self.audio_error = ''
        volume = self.volume.value()
        muted = self.mute.isChecked()
        self.mute.setText('已静音' if muted or not volume else '♪  配乐')
        self.mute.setToolTip('开启鱼塘配乐' if muted else '静音鱼塘配乐')
        self.level.setText(f'{volume}%')
        self.settings.setValue('pond/volume', volume)
        self.settings.setValue('pond/muted', muted)
        self.music.set_volume(0 if muted else volume)
        if hasattr(self, 'notice'):
            self.refresh_controls()

    def _sound_failed(self, message: str):
        self.mute.setChecked(True)
        self._sound()
        self.audio_error = message
        self.refresh_controls()

    def _bank(self):
        self.bank.setChecked(True)
        self.pages.setCurrentIndex(0)

    def _journal(self):
        if not self.book:
            self.book = CatchBook(self.art)
            self.pages.addWidget(self.book)
        self.pages.setCurrentWidget(self.book)
        self.book.records = self.dock.state['records']
        self.book.refresh()

    def refresh_controls(self):
        stage = self.dock.stage
        title, hint, action = _PHASES[stage]
        if self.dock.revision < 0:
            title, hint, action = '鱼塘存档', '读取进度后即可继续。', '重新读取'
        self.title.setText(title)
        self.hint.setText(hint)
        self.rod.setText('保存中…' if self.dock.saving else '读取中…' if self.dock.busy else action)
        self.rod.setEnabled(not self.dock.busy and not self.scene.is_animating()
                            and (self.dock.revision < 0 or stage != 'waiting'))
        note = self.dock.message or self.audio_error
        self.notice.setText(note)
        self.notice.setVisible(bool(note))
        self.bank.setText('池边   ·   鱼咬钩了' if stage == 'ready' else '池边')

    def render_state(self, motion: str = 'idle'):
        state = self.dock.state
        records = state['records']
        self.journal.setText(f'渔获图鉴    {len(records)} / {len(CATALOG)}')
        self.scene.set_phase(self.dock.stage, motion if self.scene.isVisible() else 'idle')
        last = state['lastCatch'] or {}
        self.last.show_item(last.get('id', ''), records, last.get('size'))
        if self.book and self.pages.currentWidget() is self.book:
            self.book.records = records
            self.book.refresh()
        self.refresh_controls()

    def reveal(self):
        if not self.placed:
            area = self.dock.host.screen().availableGeometry().adjusted(8, 28, -8, -12)
            corner = self.dock.host.frameGeometry().bottomRight()
            self.move(max(area.left(), min(area.right(), corner.x()-12) - self.width()),
                      max(area.top(), min(area.bottom(), corner.y()-43) - self.height()))
            self.placed = True
        self.showNormal()
        self.raise_()
        self.activateWindow()
        animate_dialog(self)

    def showEvent(self, event):
        super().showEvent(event)
        self.dock.tick()
        self.music.set_active(not self.isMinimized())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, 'music'):
            self.music.set_active(self.isVisible() and not self.isMinimized())

    def hideEvent(self, event):
        self.music.set_active(False)
        super().hideEvent(event)


_STYLE = """
#pondPanel { background:#0c2324; }
#pondPanel QLabel { background:transparent; color:#c0d9cd; }
#pondPanel #pondEyebrow { color:#92c8b4; font: bold 10px Consolas; }
#pondPanel #pondName, #pondPanel #pondPhase { color:#f5f2dc; font-size:18px; font-weight:700; }
#pondPanel #pondHint, #pondPanel #pondLevel { font-size:12px; color:#aac9c0; }
#pondPanel #pondCaption { color:#fff9df; background:rgba(8,38,36,178); padding:5px 10px;
    border-radius:6px; font-size:11px; font-weight:600; }
#pondPanel QPushButton { padding:6px 10px; background:#173534; border:1px solid #305651;
    color:#daebe2; border-radius:7px; font-size:13px; }
#pondPanel QPushButton:hover, #pondPanel QPushButton:focus { border-color:#80cfb7; background:#23534c; }
#pondPanel QPushButton[pondTab="true"] { padding:8px 9px; font-weight:600; }
#pondPanel QPushButton[grade="true"] { padding:6px 3px; font-size:12px; }
#pondPanel QPushButton:checked { background:#21554b; border-color:#55ac94; color:#c4ffdf; }
#pondPanel #pondRod { background:#f7cf88; border-color:#ffe3af; color:#263c30; font-size:16px;
    font-weight:700; border-radius:10px; }
#pondPanel #pondRod:hover { background:#ffe3a7; }
#pondPanel #pondRod:disabled { background:#244b43; border-color:#37675b; color:#9ac5b6; }
#pondPanel #catchSlip { background:#f4efd9; border:1px solid #fff5da; border-radius:11px; }
#pondPanel #catchSlip QLabel { color:#406253; font-size:13px; }
#pondPanel #catchSlip #slipKind { color:#4e755f; font-size:11px; font-weight:600; }
#pondPanel #catchSlip #slipTitle { color:#16413b; font-size:16px; font-weight:700; }
#pondPanel #pondEntries { background:transparent; border:none; outline:0; }
#pondPanel #pondNotice { color:#ffcf8a; }
#pondPanel QCheckBox { color:#c2ddcf; font-size:12px; }
#pondPanel QCheckBox::indicator { border-color:#57877e; background:#153835; }
#pondPanel QCheckBox::indicator:checked { background:#a7f3d1; border-color:#347265; }
#pondPanel QSlider::groove:horizontal { background:#3c615b; height:4px; border-radius:2px; }
#pondPanel QSlider::sub-page:horizontal { background:#86d6bb; }
#pondPanel QSlider::handle:horizontal { background:#e5f8de; margin:-5px 0; width:14px; border-radius:7px; }
"""
