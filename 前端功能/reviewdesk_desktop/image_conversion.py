"""Image conversion uses the installed Qt codecs and creates a sibling file only."""

from __future__ import annotations

import hashlib
import ntpath
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt
from PySide6.QtGui import QImage, QImageIOHandler, QImageReader, QImageWriter, QPainter
from PySide6.QtWidgets import QComboBox, QDialog, QLineEdit, QVBoxLayout
from reviewdesk import project_files

from .appearance import row
from .generation_widgets import button, label

if TYPE_CHECKING:
    from .window import DesktopWindow

_FORMATS = {"png": "PNG", "jpg": "JPEG", "webp": "WebP", "bmp": "BMP", "tiff": "TIFF", "ico": "ICO"}
_ALIASES = {"jpeg": "jpg", "tif": "tiff"}
_MAX_PIXELS = 32_000_000


def _format(path: str) -> str:
    suffix = Path(path).suffix[1:].lower()
    return _ALIASES.get(suffix, suffix)


def _decode(raw: bytes, source: str, *, preview: bool) -> tuple[QImage, QSize]:
    if source not in (*_FORMATS, "gif"):
        raise ValueError("该图片格式不可转换。")
    device = QBuffer()
    device.setData(raw)
    device.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(device, source.encode("ascii"))
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid() or not 0 < size.width() * size.height() <= _MAX_PIXELS:
        raise ValueError("无法识别图片尺寸，或原图超过 3200 万像素。")
    if preview and (size.width() > 960 or size.height() > 640):
        reader.setScaledSize(size.scaled(QSize(960, 640), Qt.AspectRatioMode.KeepAspectRatio))
    # EXIF rotations of a quarter turn swap width and height after decoding.
    if reader.transformation().value & QImageIOHandler.Transformation.TransformationRotate90.value:
        size.transpose()
    image = reader.read()
    if image.isNull() or (not preview and image.size() != size):
        raise ValueError("无法读取原图，请检查图片格式和文件内容。")
    return image, size


def image_preview(root: Path, path: str) -> dict:
    """Record the exact image displayed so an external replacement cannot be converted silently."""
    raw = project_files.read_binary(root, path)
    preview, size = _decode(raw, _format(path), preview=True)
    return {"preview": preview, "dimensions": size, "sha256": hashlib.sha256(raw).hexdigest()}


def _formats(path: str, size: QSize) -> list[str]:
    writers = {bytes(codec.data()).decode("ascii") for codec in QImageWriter.supportedImageFormats()}
    return [key for key in _FORMATS if key in writers and key != _format(path)
            and (key != "ico" or max(size.width(), size.height()) <= 256)]


def _destination(source: str, stem: str, kind: str) -> str:
    if (not stem or not stem.strip(". ") or stem != stem.strip() or stem.endswith(".")
            or "/" in stem or "\\" in stem or ":" in stem or ntpath.isreserved(stem)
            or stem.casefold().startswith(".env.")):
        raise ValueError("请输入同目录下的新文件名，无需填写路径和扩展名。")
    return Path(source).with_name(f"{stem}.{kind}").as_posix()


def convert_image(root: Path, source: str, digest: str, stem: str, kind: str) -> dict:
    """Read at original resolution, write only a new project resource and keep the original."""
    if kind not in _FORMATS:
        raise ValueError("请选择支持的图片格式。")
    target = _destination(source, stem, kind)
    raw = project_files.read_binary(root, source)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("图片在预览后已更改，请重新打开并确认。")
    image, size = _decode(raw, _format(source), preview=False)
    if kind not in _formats(source, size):
        raise ValueError("此图片不能转换为所选格式。")
    if kind in ("jpg", "bmp") and image.hasAlphaChannel():
        flat = QImage(size, QImage.Format.Format_RGB32)
        flat.fill(Qt.GlobalColor.white)
        with QPainter(flat) as painter:
            painter.drawImage(0, 0, image)
        image = flat
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(buffer, kind.encode("ascii"))
    if kind in ("jpg", "webp"):
        writer.setQuality(93 if kind == "jpg" else 100)
    if not writer.write(image):
        raise ValueError(f"无法编码为 {_FORMATS[kind]}，请尝试其他格式。")
    return project_files.create_binary(root, target, bytes(buffer.data().data()))


def add_image_conversion(host: DesktopWindow, dialog: QDialog, layout: QVBoxLayout, data: dict) -> None:
    """Offer conversions available for this source, including a clear preview of the target."""
    source = data["path"]
    size = data["dimensions"]
    choices = _formats(source, size)
    if not choices or not host.editable or host.resource_root is None:
        return
    root = host.resource_root
    layout.addWidget(label(f"转换图片格式    ·    {size.width()} × {size.height()} 像素", "tag"))
    name = QLineEdit(Path(source).stem)
    name.setObjectName("imageStem")
    name.setAccessibleName("新图片名称，不含扩展名")
    format_box = QComboBox()
    format_box.setObjectName("imageFormat")
    format_box.setAccessibleName("目标图片格式")
    for key in choices:
        format_box.addItem(f"{_FORMATS[key]}  (.{key})", key)
    target_label = label("", "muted")
    target_label.setObjectName("imageDestination")
    hint = label("", "muted")
    hint.setObjectName("imageConversionHint")
    existing = {p.casefold() for p in host.resources}

    def refresh():
        key = format_box.currentData()
        messages = []
        if _format(source) in ("gif", "webp", "tiff", "ico", "png"):
            messages.append("动画或多页图片只转换首帧。")
        if key in ("jpg", "bmp"):
            messages.append("透明区域将以白色填充。")
        if key == "jpg":
            messages.append("JPEG 为有损压缩。")
        hint.setText("".join(messages))
        hint.setVisible(bool(messages))
        try:
            target = _destination(source, name.text(), key)
        except ValueError as exc:
            target_label.setText(str(exc))
            save.setEnabled(False)
            return
        duplicate = target.casefold() in existing
        target_label.setText(f"{target} 已存在，请更换名称。" if duplicate else f"保留原件，另存为 {target}")
        save.setEnabled(not duplicate)

    def submit():
        if not host.require_latest() or root != host.resource_root:
            hint.setText("请先停止运行并切换到最新项目版本。")
            hint.show()
            return
        task = partial(convert_image, root, source, data["sha256"], name.text(), format_box.currentData())
        dialog.accept()
        host.change_resources(task)

    save = button("转换并另存", "imageConvert", submit, "primary")
    row(layout, name, format_box, save)
    layout.addWidget(target_label)
    layout.addWidget(hint)
    name.textChanged.connect(refresh)
    format_box.currentIndexChanged.connect(refresh)
    refresh()
