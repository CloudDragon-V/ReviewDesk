"""The desktop sources must be usable both before and after archiving."""

import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtGui import QColor, QImage

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("desktop_archive", ROOT / "其它/scripts/archive_desktop.py")
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


class DesktopReleaseTests(unittest.TestCase):
    def test_source_guide_points_to_archived_files(self):
        files = archive.source_paths(ROOT)
        members = {archive._member(path, ROOT, ""): path for path in files}
        self.assertEqual(len(members), len(files))
        guide = members["README.md"].read_text(encoding="utf-8-sig")
        for entry in ("其它/requirements-desktop.txt", "前端功能/desktop.py", "前端功能/启动软件.cmd"):
            self.assertIn(entry, guide)
            self.assertIn(entry, members)
        self.assertNotIn("前端功能/workbench.py", guide)

    def test_catalogue_preserves_alpha_aspect_and_originals(self):
        with TemporaryDirectory() as folder:
            src = Path(folder) / "catalog" / "asset.png"
            src.parent.mkdir()
            image = QImage(800, 800, QImage.Format.Format_ARGB32)
            image.fill(QColor(10, 20, 30, 128))
            self.assertTrue(image.save(str(src)))
            original = src.read_bytes()
            small = QImage.fromData(archive.desktop_pond_data(src))
            self.assertEqual((small.width(), small.height()), (400, 400))
            self.assertEqual(small.pixelColor(200, 200).alpha(), 128)
            self.assertEqual(src.read_bytes(), original)
            scene = Path(folder) / "pond-dawn.png"
            scene.write_bytes(original)
            self.assertEqual(archive.desktop_pond_data(scene), original)
            self.assertTrue(small.save(str(src)))
            self.assertEqual(archive.desktop_pond_data(src), src.read_bytes())
