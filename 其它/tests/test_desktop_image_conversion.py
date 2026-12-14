"""Local image transcoding never writes outside an isolated temporary project."""

import os
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton
from reviewdesk.workbench import Workbench
from reviewdesk_desktop.image_conversion import convert_image, image_preview
from reviewdesk_desktop.window import DesktopWindow


class ImageConversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pic = QImage(1032, 246, QImage.Format.Format_ARGB32)
        self.pic.fill(0)
        self.path = "图册/透明.png"
        (self.root / "图册").mkdir()
        self.assertTrue(self.pic.save(str(self.root / self.path)))
        self.data = image_preview(self.root, self.path)

    def test_full_resolution_white_matte_no_overwrite_or_traversal(self):
        self.assertLess(self.data["preview"].width(), self.pic.width())
        args = self.root, self.path, self.data["sha256"]
        saved = convert_image(*args, "副本", "jpg")
        self.assertEqual("图册/副本.jpg", saved["path"])
        result = QImage(str(self.root / saved["path"]))
        self.assertEqual(self.pic.size(), result.size())
        self.assertEqual((255, 255, 255, 255), result.pixelColor(22, 24).getRgb())
        self.assertEqual(self.data["sha256"], image_preview(self.root, self.path)["sha256"])
        for name, kind in [("副本", "jpg"), ("../绕过", "bmp"), ("大图标", "ico"), ("fake", "py")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                convert_image(*args, name, kind)
        (self.root / self.path).write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "更改"):
            convert_image(*args, "无效", "bmp")
        self.assertFalse((self.root / "图册/无效.bmp").exists())

    def test_exif_quarter_turn(self):
        src = self.root / "rotated.jpeg"
        self.assertTrue(self.pic.save(str(src)))
        raw = src.read_bytes()
        exif = b"Exif\0\0II" + struct.pack("<HIHHHIHHI", 42, 8, 1, 0x112, 3, 1, 6, 0, 0)
        src.write_bytes(raw[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[2:])
        info = image_preview(self.root, src.name)
        result = convert_image(self.root, src.name, info["sha256"], "aligned", "png")
        self.assertEqual(QSize(246, 1032), QImage(str(self.root / result["path"])).size())

    def test_first_frame_only(self):
        header = b"GIF89a\x01\0\x01\0\x80\0\0\xff\0\0\0\xff\0"
        frame = b"\x21\xf9\x04\0\x02\0\0\0,\0\0\0\0\x01\0\x01\0\0\x02\x02"
        source = self.root / "frames.gif"
        source.write_bytes(header + frame + b"\x44\x01\0" + frame + b"\x4c\x01\0;")
        info = image_preview(self.root, source.name)
        result = convert_image(self.root, source.name, info["sha256"], "first", "png")
        self.assertEqual("#ff0000", QImage(str(self.root / result["path"])).pixelColor(0, 0).name())

    def test_dialog_converts_and_refreshes_project_tree(self):
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        work = Workbench(self.root / "library")
        self.addCleanup(work.close)
        host = DesktopWindow(work)
        host.show()

        def wait():
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                self.app.processEvents()
                if not host.busy and not host.bridge.callbacks:
                    return
                time.sleep(.012)
            self.fail("项目文件未就绪")

        try:
            wait()
            host.import_selected([str(self.root / self.path)])
            wait()
            dialog = next(iter(host.dialogs))
            combo = dialog.findChild(QComboBox, "imageFormat")
            save = dialog.findChild(QPushButton, "imageConvert")
            hint = dialog.findChild(QLabel, "imageConversionHint")
            name = dialog.findChild(QLineEdit, "imageStem")
            assert combo and save and hint and name
            combo.setCurrentIndex(combo.findData("jpg"))
            self.assertIn("白色", hint.text())
            self.assertIn("首帧", hint.text())
            name.setText("../不可用")
            self.assertFalse(save.isEnabled())
            name.setText("新照片")
            save.click()
            wait()
            self.assertIn("新照片.jpg", host.resources)
            self.assertIn("新照片.jpg", host.files.nodes)
            self.assertIn("透明.png", host.resources)
            self.assertFalse((self.root / "图册/新照片.jpg").exists())
        finally:
            for dialog in list(host.dialogs):
                dialog.reject()
            host.bridge.shutdown()
            host.clear_editors()
            host.close()
            self.app.processEvents()
