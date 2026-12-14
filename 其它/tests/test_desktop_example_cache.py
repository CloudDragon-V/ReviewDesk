"""Run the shipped sample against a simulated catalogue in a temporary directory."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

EXAMPLE = Path(__file__).resolve().parents[1] / '示例项目' / '真实商品100条'


def _load(name: str):
    spec = importlib.util.spec_from_file_location('example_' + name, EXAMPLE / (name + '.py'))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _product(number: int) -> dict:
    return {'id': number, 'title': f'Pencil {number}', 'handle': f'pen-{number}', 'vendor': 'Sample',
            'variants': [{'available': True, 'id': number + 500, 'price': '2.50', 'sku': f'00{number}'}]}


class ExampleCacheTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        self.items = _load('items')
        with patch.dict(sys.modules, {'items': self.items}):
            self.main = _load('main')
        self.main.ROOT = self.folder
        self.page = self.enterContext(patch.object(self.items, 'page', return_value=[_product(i) for i in range(1, 8)]))
        self.enterContext(patch.object(self.items.time, 'sleep'))

    def run_example(self, count: int, *, refresh: bool = False, expected: int = 0):
        config = {'count': count, 'max_pages': 3, 'timeout_seconds': 45}
        (self.folder / 'config.json').write_text(json.dumps(config), encoding='utf8')
        self.assertEqual(expected, self.main.main(refresh=refresh), self.output.getvalue())

    def exports(self) -> dict:
        return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.folder.glob('yoseka_*')}

    def test_first_download_then_reuse_at_smaller_and_original_targets(self):
        self.run_example(4)
        self.page.assert_called_once_with(1, 45)
        first = self.exports()
        self.assertEqual({'yoseka_4.json', 'yoseka_4.csv'}, set(first))
        self.page.side_effect = AssertionError('cache hit should not access the network')
        self.run_example(4)
        self.assertEqual(first, self.exports())
        self.run_example(2)
        smaller = self.exports()
        self.assertEqual(4, len(smaller))
        self.assertEqual(2, len(json.loads(smaller['yoseka_2.json'][0])))
        self.run_example(4)
        self.assertEqual(smaller, self.exports())
        self.assertIn('无需联网', self.output.getvalue())

    def test_growth_deduplicates_local_and_remote_and_stops_at_target(self):
        self.run_example(2)
        initial = json.loads(self.exports()['yoseka_2.json'][0])
        self.page.reset_mock()
        self.items.PAGE_SIZE = 2
        self.page.side_effect = [[_product(2), _product(3)], [_product(3), _product(4)]]
        self.run_example(4)
        rows = json.loads(self.exports()['yoseka_4.json'][0])
        self.assertEqual(initial, rows[:2])
        self.assertEqual(['1', '2', '3', '4'], [row['id'] for row in rows])
        self.assertEqual(2, self.page.call_count)
        self.assertIn('补齐 2 款', self.output.getvalue())
        self.run_example(4)

    def test_damaged_json_uses_csv_without_overwriting_either_copy(self):
        self.run_example(3)
        (self.folder / 'yoseka_3.json').write_bytes(b'{')
        original = self.exports()
        self.page.side_effect = AssertionError('CSV should suffice')
        self.run_example(3)
        repaired = self.exports()
        self.assertEqual(4, len(repaired))
        for key in original:
            self.assertEqual(original[key], repaired[key])
        self.run_example(3)
        self.assertEqual(repaired, self.exports())

    def test_empty_invalid_duplicate_and_wrong_source_rows_do_not_count(self):
        initial = self.items.collect(3, 1, 45)
        damaged = [None, initial[0], initial[0], {**initial[1], 'price_usd': '0'},
                   {**initial[2], 'source_url': 'https://example.org/item'}]
        (self.folder / 'yoseka_5.json').write_text(json.dumps(damaged), encoding='utf8')
        self.page.reset_mock()
        self.run_example(3)
        self.page.assert_called_once()
        self.assertEqual(initial, json.loads(self.exports()['yoseka_3.json'][0]))

    def test_refresh_keeps_prior_snapshot_and_subsequent_run_uses_newer_data(self):
        self.run_example(2)
        old = self.folder / 'yoseka_2.json'
        for path in self.folder.glob('yoseka_*'):
            os.utime(path, (100, 100))
        self.page.return_value = [_product(8), _product(9)]
        self.run_example(2, refresh=True)
        self.assertEqual('1', json.loads(old.read_bytes())[0]['id'])
        self.page.side_effect = AssertionError('reuse refreshed data')
        self.run_example(1)
        self.assertEqual('8', json.loads(self.exports()['yoseka_1.json'][0])[0]['id'])

    def test_network_failure_and_insufficient_stock_keep_prior_files(self):
        self.run_example(2)
        before = self.exports()
        self.page.side_effect = ValueError('offline')
        self.run_example(3, expected=1)
        self.run_example(2, refresh=True, expected=1)
        self.page.side_effect = None
        self.page.return_value = [_product(2), _product(3)]
        self.run_example(4, expected=1)
        self.assertEqual(before, self.exports())
