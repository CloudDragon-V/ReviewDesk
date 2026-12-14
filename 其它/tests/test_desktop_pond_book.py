"""The journal should not rebuild the same 120 items on a timer tick."""

import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QWidget
from reviewdesk_desktop.pond_book import CatchBook, PondArt


class JournalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.owner = QWidget()
        self.art = PondArt(self.owner, Mock())
        self.art.pictures["crucian"] = QPixmap(32, 32)
        self.book = CatchBook(self.art)
        self.addCleanup(self.owner.close)
        self.addCleanup(self.book.close)
        self.book.records = {"crucian": {"count": 2, "best": 20.3}}
        self.book.refresh()

    def test_same_records_keep_rows_selection_and_cached_picture(self):
        grid = self.book.grid
        resets = Mock()
        grid.model().modelReset.connect(resets)
        icon = self.book.slip.icon
        self.assertFalse(icon.pixmap().isNull())
        image = icon.pixmap().cacheKey()
        self.book.slip.show_item("crucian", self.book.records, 15.1)
        self.assertEqual(image, icon.pixmap().cacheKey())
        self.assertIn("15.1", self.book.slip.title.text())
        row = grid.item(47)
        grid.setCurrentItem(row)
        for _ in range(100):
            self.book.records = {"crucian": {"count": 2, "best": 20.3}}
            self.book.refresh()
        resets.assert_not_called()
        self.assertIs(row, grid.currentItem())
        self.assertTrue(icon.pixmap().isNull())

    def test_changed_record_and_filters_still_refresh(self):
        self.book.records["crucian"]["best"] = 24.7
        self.book.refresh()
        self.assertIn("24.7", self.book.slip.title.text())
        self.book.found.setChecked(True)
        self.assertEqual(1, self.book.grid.count())
        self.book._select("legendary")
        self.assertEqual(0, self.book.grid.count())
        self.art.ready.emit("crucian")
        self.book.found.setChecked(False)
        self.assertEqual(10, self.book.grid.count())
