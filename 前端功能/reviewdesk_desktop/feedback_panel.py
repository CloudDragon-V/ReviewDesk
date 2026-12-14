"""Local, per-library sound and ripple preferences with explicit previews."""

from functools import partial

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QGridLayout,
    QSlider,
    QVBoxLayout,
)

from .appearance import plain, row
from .click_sounds import TONE_NAMES
from .generation_widgets import button, label


def _bars(index: int) -> QIcon:
    """Small vector equalizers at 2x resolution, one shape for each sound."""
    pix = QPixmap(54, 40)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for j in range(6):
            pen = QPen(QColor.fromHsv(166 + index * 11 + j * 4, 107, 253), 2.25)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            height = 1.1 + ((3*j + index + j*index) % 7)
            p.drawLine(QPointF(3 + j*4, 10-height), QPointF(3 + j*4, 10+height))
    return QIcon(pix)


class FeedbackDialog(QDialog):
    """Choose automatic sound assignment or a single timbre for clicks."""

    def __init__(self, host):
        super().__init__(host)
        self.controls = host.feedback
        self.setWindowTitle("点击反馈")
        self.setObjectName("feedbackDialog")
        self.setProperty("soundPreview", True)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        box = QVBoxLayout(self)
        box.setContentsMargins(23, 20, 23, 20)
        box.setSpacing(13)
        box.addWidget(label("点击反馈", "heading"))
        self.ripple = QCheckBox("点击波纹")
        self.ripple.setObjectName("rippleOption")
        self.ripple.setChecked(self.controls.ripple)
        self.ripple.setEnabled(host.effects.isChecked())
        row(box, self.ripple, None, label("跟随界面动效" if host.effects.isChecked()
                                          else "请先在“选项”中开启界面动效", "muted"))
        self.sound = QCheckBox("点击音效")
        self.sound.setObjectName("soundOption")
        self.sound.setChecked(self.controls.sound)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setObjectName("clickVolume")
        self.volume.setAccessibleName("点击音量")
        self.volume.setRange(0, 100)
        self.volume.setValue(self.controls.volume)
        self.volume.setStyleSheet("QSlider::groove:horizontal{height:5px;border-radius:2px;background:#2b3b59}"
                                  "QSlider::sub-page:horizontal{background:#66dddb;border-radius:2px}"
                                  "QSlider::handle:horizontal{background:#cbfaff;margin:-5px 0;width:15px;"
                                  "border-radius:7px}")
        meter = plain(f"{self.volume.value()}%")
        meter.setFixedWidth(42)
        self.volume.valueChanged.connect(lambda n: meter.setText(f"{n}%"))
        row(box, self.sound, plain("    音量"), self.volume, meter)
        self.group = QButtonGroup(self)
        self.auto = button("自动分配    ·    根据操作选择音色", "toneAuto", partial(self._listen, 2))
        self.auto.setCheckable(True)
        self.group.addButton(self.auto, len(TONE_NAMES))
        box.addWidget(self.auto)
        grid = QGridLayout()
        grid.setSpacing(8)
        box.addLayout(grid)
        for i, name in enumerate(TONE_NAMES):
            tile = button("  " + name, f"tone{i}", partial(self._listen, i))
            tile.setIcon(_bars(i))
            tile.setIconSize(QSize(27, 20))
            tile.setCheckable(True)
            tile.setAccessibleName(name)
            tile.setMinimumSize(106, 44)
            self.group.addButton(tile, i)
            grid.addWidget(tile, i // 5, i % 5)
            if i == self.controls.tone:
                tile.setChecked(True)
        self.auto.setChecked(self.controls.tone == -1)
        self.volume.sliderReleased.connect(self._test_volume)
        self.sound.toggled.connect(self._enable)
        self._enable(self.controls.sound)
        box.addWidget(label("点选音色即可试听。音量仅影响工作台，输入文字时保持安静。", "muted"))
        row(box, None, button("取消", "feedbackCancel", self.reject),
            button("保存设置", "feedbackSave", self._apply, "primary"))

    def _enable(self, enabled: bool):
        self.volume.setEnabled(enabled)
        for tile in self.group.buttons():
            tile.setEnabled(enabled)

    def _listen(self, index: int, *_args):
        if self.sound.isChecked() and self.volume.value():
            self.controls.audio.play(index, self.volume.value())

    def _test_volume(self):
        self._listen(self.group.checkedId() % len(TONE_NAMES))

    def _apply(self):
        index = self.group.checkedId()
        self.controls.save(self.ripple.isChecked(), self.sound.isChecked(),
                           -1 if index == len(TONE_NAMES) else index, self.volume.value())
        self.accept()
