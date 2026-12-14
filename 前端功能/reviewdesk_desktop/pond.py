"""Keep one local fishing round alive while the editor, project or window changes."""
from __future__ import annotations

import time
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPixmap

from .generation_widgets import button
from .pond_rules import advance, phase, validate_state

if TYPE_CHECKING:
    from .pond_panel import PondPanel


def _now() -> int:
    return time.time_ns() // 1_000_000


def _emblem() -> QIcon:
    """Small dock icon without decoding any full-resolution artwork on startup."""
    pix = QPixmap(72, 60)
    pix.setDevicePixelRatio(3)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#29766c'))
        p.drawRoundedRect(0, 0, 24, 20, 6, 6)
        fish = QPainterPath(QPointF(3, 11))
        fish.cubicTo(6, 5, 11, 5, 16, 10)
        fish.lineTo(20, 7)
        fish.quadTo(19, 10, 21, 14)
        fish.lineTo(16, 11)
        fish.quadTo(10, 17, 3, 11)
        p.fillPath(fish, QColor('#ffdc96'))
        p.setBrush(QColor('#134c4a'))
        p.drawEllipse(QPointF(7, 10), 1., 1.)
        p.setBrush(QColor('#aaeed9'))
        p.drawEllipse(QPointF(4, 6), 1.1, 1.1)
        p.drawEllipse(QPointF(7, 3.5), .7, .7)
    return QIcon(pix)


class PondDock(QObject):
    """One deadline timer, no hidden game loop and no dependency on a project revision."""
    panel: PondPanel | None = None

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.action = QAction("像素鱼塘", host)
        self.action.setShortcut("Ctrl+Alt+F")
        self.action.setAutoRepeat(False)
        self.action.triggered.connect(self.toggle)
        host.sky.galleryChanged.connect(self._gallery)
        self.dock = button(" 像素鱼塘", "pondDock", self.toggle)
        self.dock.setIcon(_emblem())
        self.dock.setAccessibleName("打开像素鱼塘")
        self.dock.setToolTip("像素鱼塘    Ctrl+Alt+F")
        self.dock.setStyleSheet("""
          #pondDock { color:#bcead6; background:#143635; border:1px solid #33645a;
              border-radius:8px; padding:2px 9px; font-size:12px; font-weight:600; }
          #pondDock:hover { background:#23574d; border-color:#6cc9a9; }
          #pondDock[biting="true"] { color:#3b311b; background:#ffdb96; border-color:#ecbc74; }
        """)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.busy = self.saving = False
        self.revision = -1
        self.state: dict = {'biteAt': None, 'records': {}, 'lastCatch': None}
        self.stage = 'idle'
        self.message = ''
        self.reopen = False
        self._sync()

    def toggle(self) -> None:
        """Show a modeless native panel, or leave the current line out while editing."""
        if not self.action.isVisible():
            return
        if not self.panel:
            from .pond_panel import PondPanel
            self.panel = PondPanel(self)
        if self.panel.isVisible() and not self.panel.isMinimized():
            self.panel.hide()
            return
        self.panel.reveal()
        if not self.busy:
            self._sync()

    def _gallery(self, expanded: bool) -> None:
        self.dock.setVisible(not expanded)
        self.action.setVisible(not expanded)
        self.minimize(self.host.isMinimized())

    def minimize(self, minimized: bool) -> None:
        """Pause painting and sound along with the owner, preserving the round."""
        if self.panel is None:
            return
        if minimized or not self.action.isVisible():
            if self.panel.isVisible():
                self.reopen = True
                self.panel.hide()
        elif self.reopen:
            self.reopen = False
            self.panel.show()

    def tick(self, motion: str = 'idle') -> None:
        self.timer.stop()
        now = _now()
        self.stage = phase(self.state, now)
        if self.stage == 'waiting':
            self.timer.start(min(60_000, self.state['biteAt'] - now))
        biting = self.stage == 'ready' and self.revision >= 0
        if self.dock.property("biting") != biting:
            self.dock.setText(" 鱼咬钩了" if biting else " 像素鱼塘")
            self.dock.setProperty("biting", biting)
            self.dock.style().unpolish(self.dock)
            self.dock.style().polish(self.dock)
        if self.panel and self.panel.isVisible():
            self.panel.render_state(motion)

    def act(self) -> None:
        if self.busy or not self.panel or self.panel.scene.is_animating():
            return
        if self.revision < 0:
            self._sync()
            return
        now = _now()
        stage = phase(self.state, now)
        if stage == 'waiting' or stage != self.stage:
            self.tick()
            return
        self._sync(advance(self.state, now), 'casting' if stage == 'idle' else 'reeling')

    def _sync(self, proposed=None, motion='idle'):
        self.busy = True
        self.saving = proposed is not None
        self.message = ''
        if self.panel and self.panel.isVisible():
            self.panel.refresh_controls()
        save = self.host.work.store.fishing_save
        operation = partial(save, self.revision, proposed) if self.saving else save

        def done(reply):
            try:
                validate_state(reply['state'])
            except ValueError as error:
                self._failed(str(error))
                return
            self.state, self.revision = reply['state'], reply['revision']
            self.busy = self.saving = False
            if reply['conflict']:
                self.message = '进度已变化，已重新读取。这次操作没有重复结算。'
            self.tick('idle' if reply['conflict'] else motion)

        self.host.async_call(operation, done, self._failed)

    def _failed(self, _error):
        self.revision = -1
        self.busy = self.saving = False
        self.message = '暂时无法核对鱼塘存档，请重新读取。'
        self.tick()

    def close(self) -> None:
        self.reopen = False
        self.timer.stop()
        if self.panel:
            self.panel.hide()
            self.panel.music.close()
