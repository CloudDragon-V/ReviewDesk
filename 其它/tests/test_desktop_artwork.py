"""Offline checks of the restricted image instructions supplied to generation."""

import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from reviewdesk_desktop.artwork import IMAGE_INSTRUCTIONS, render_image


class ArtworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.example, _ = json.JSONDecoder().raw_decode(IMAGE_INSTRUCTIONS[IMAGE_INSTRUCTIONS.index('{"width"'):])

    def test_instructions_render_in_worker_and_encode_actual_formats(self):
        spec = json.dumps(self.example)
        headers = {"png": b"\x89PNG", "jpg": b"\xff\xd8", "jpeg": b"\xff\xd8", "bmp": b"BM", "webp": b"RIFF"}
        with ThreadPoolExecutor(max_workers=1) as pool:
            for extension, signature in headers.items():
                with self.subTest(extension=extension):
                    raw = pool.submit(render_image, "images/封面." + extension, spec).result(timeout=8)
                    self.assertTrue(raw.startswith(signature))
                    image = QImage.fromData(raw)
                    self.assertEqual(QSize(512, 320), image.size())
                    self.assertNotEqual(image.pixel(0, 0), image.pixel(511, 319))
                    self.assertGreater(image.pixelColor(100, 90).green(), 220)

    def test_shapes_alpha_text_and_solid_background(self):
        spec = {"width": 240, "height": 136, "background": "#00000000", "shapes": [
            {"type": "line", "x1": 10, "y1": 10, "x2": 60, "y2": 10, "stroke": "#ff0000", "strokeWidth": 3},
            {"type": "polyline", "points": [[70, 4], [90, 4], [100, 12]], "stroke": "#ffffff", "strokeWidth": 4},
            {"type": "polygon", "points": [[16, 20], [6, 66], [46, 66]], "fill": "#ff00ff80"},
            {"type": "ellipse", "cx": 78, "cy": 44, "rx": 20, "ry": 12, "fill": "#00ff00"},
            {"type": "rect", "x": 120, "y": 12, "w": 80, "h": 50, "fill": ["#010101", "#ffffff"]},
            {"type": "text", "x": 20, "y": 84, "text": "图表 100", "size": 22, "bold": True, "fill": "#ffffff"},
        ]}
        image = QImage.fromData(render_image("demo.png", json.dumps(spec)))
        self.assertEqual(0, image.pixelColor(1, 1).alpha())
        self.assertEqual("#ff0000", image.pixelColor(20, 10).name())
        self.assertEqual("#ffffff", image.pixelColor(77, 4).name())
        self.assertEqual(128, image.pixelColor(18, 45).alpha())
        self.assertEqual("#00ff00", image.pixelColor(78, 44).name())
        self.assertNotEqual(image.pixel(130, 22), image.pixel(172, 50))
        self.assertTrue(any(image.pixelColor(x, y).alpha() for x in range(20, 136) for y in range(84, 129)))
        bmp = QImage.fromData(render_image("demo.bmp", json.dumps(spec)))
        self.assertEqual("#ffffff", bmp.pixelColor(2, 2).name())

    def test_reject_unknown_fields_file_references_bad_geometry_and_over_budget(self):
        rect, circle, text = self.example["shapes"]
        invalid = [
            {"type": "image", "src": "file:///hidden.png"}, {"type": "script"}, [],
            dict(rect, w=True), dict(rect, radius=999), dict(rect, h=0), dict(rect, fill="red"),
            dict(rect, x=float("nan")), dict(rect, y=float("inf")), dict(rect, url="https://invalid.example"),
            dict(circle, r=-10), dict(circle, cx=511), dict(text, size=4096), dict(text, x=500),
            dict(text, text="a\nb"), dict(text, text="ab" * 100), dict(text, bold="yes"),
            {"type": "polygon", "points": [[1, 2]] * 65, "fill": "#ff00ff"},
            {"type": "line", "stroke": "#112233", "x1": [], "y1": 0, "x2": 1, "y2": 1},
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValueError):
                render_image("demo.png", json.dumps(dict(self.example, shapes=[item])))
        for fields in ({"width": 0}, {"width": 9000}, {"width": 4096, "height": 4096}, {"shapes": [rect] * 257},
                       {"height": True}, {"shapes": None}, {"background": "#useless"}, {"extra": "never"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                render_image("demo.png", json.dumps(dict(self.example, **fields)))

    def test_requires_desktop_relative_path_and_valid_json(self):
        spec = json.dumps(self.example)
        for name in ("../escape.png", "C:/tmp/test.png", "/outside.png", "evil.py", "hidden.svg", ".hidden/a.png"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                render_image(name, spec)
        for invalid in ("", "[]", "{", "x" * 131073, "[" * 4000 + "]" * 4000, '{"width":12,' + spec[1:]):
            with self.assertRaises(ValueError):
                render_image("file.png", invalid)
        with patch("reviewdesk_desktop.artwork.QApplication") as app:
            app.instance.return_value = None
            with self.assertRaisesRegex(ValueError, "桌面"):
                render_image("file.png", spec)
