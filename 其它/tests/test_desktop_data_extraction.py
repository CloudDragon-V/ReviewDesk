"""Local conversion of synthetic data, including execution of reviewed test fixtures."""

import csv
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path

from reviewdesk.data_extraction import candidates, extract_response
from reviewdesk.intent_precompile import make_proposal


class DataExtractionTests(unittest.TestCase):
    def round_trip(self, source, suffix, filename):
        path = 'catalog/items.py'
        response = extract_response(path, source, 'items', suffix, filename)
        result = make_proposal({path: source}, response, desktop_resources=True)
        after = {r['path']: r['after'] for r in result['edits']}
        self.assertEqual({path, 'catalog/' + filename}, set(after))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'catalog').mkdir()
            for relative, text in after.items():
                (root / relative).write_bytes(text.encode())
            # The caller's current working directory is deliberately unrelated to the data file.
            loaded = runpy.run_path(str(root / path))
        return loaded, after[path], after['catalog/' + filename]

    def test_items_round_trip_preserves_order_types_leading_zeroes_and_unicode(self):
        rows = [{'name': f'商品{i}', 'sku': f'00{i}', 'price': 2 if i % 2 else 2.0, 'quantity': i,
                 'sale': i % 2 == 0, 'category': None, 'notes': '中文, "测试"\r\n第二行'} for i in range(10)]
        source = f'"""项目中的商品。"""\n\nitems: list[dict] = {rows!r}\n'
        suffixes = ('.json', '.csv', '.tsv', '.jsonl', '.yaml', '.yml')
        self.assertEqual([{'name': 'items', 'line': 3, 'count': 10, 'csv': True, 'formats': suffixes}],
                         candidates('items.py', source))
        for suffix in suffixes:
            with self.subTest(suffix=suffix):
                loaded, code, text = self.round_trip(source, suffix, '库 存' + suffix)
                self.assertEqual(repr(rows), repr(loaded['items']))
                self.assertIn('items: list[dict] = ', code)
                self.assertNotIn('商品1', code)
                if suffix in ('.json', '.yaml', '.yml'):
                    self.assertEqual(rows, json.loads(text))
                elif suffix == '.jsonl':
                    self.assertEqual(rows, [json.loads(line) for line in text.splitlines()])
                else:
                    delimiter = ',' if suffix == '.csv' else '\t'
                    table = list(csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter))
                    self.assertEqual('001', table[1]['sku'])
                    self.assertEqual('2.0', table[0]['price'])
                    self.assertEqual('2', table[1]['price'])

    def test_mixed_fields_and_strings_keep_original_values(self):
        for values in (['123', 123, 'null', None, 0.0, -1.2, -0.0, 'false', False], ['', '003', '001']):
            rows = [{'text': x} for x in values]
            loaded, _, _ = self.round_trip(f'items={rows!r}\n', '.csv', 'items.csv')
            self.assertEqual(repr(rows), repr(loaded['items']))

    def test_nested_data_goes_to_json_only_and_helpers_do_not_collide(self):
        source = ('_load_items_data = "existing"\r\n_load_items_data_2 = 42\r\n'
                  'items = (\r\n    {"彩色": ["蓝", None, {"a": True}], "数": -8}\r\n)  # 同行说明\r\n')
        self.assertEqual([{'name': 'items', 'count': 2, 'csv': False, 'line': 3,
                           'formats': ('.json', '.yaml', '.yml')}], candidates('items.py', source))
        loaded, code, _ = self.round_trip(source, '.json', '店铺表.json')
        self.assertEqual({'彩色': ['蓝', None, {'a': True}], '数': -8}, loaded['items'])
        self.assertEqual(('existing', 42), (loaded['_load_items_data'], loaded['_load_items_data_2']))
        self.assertIn('# 同行说明', code)
        self.assertNotIn('\n', code.replace('\r\n', ''))

    def test_toml_preserves_table_order_and_only_supported_values(self):
        rows = [{'name': f'文具{i}', 'price': i if i % 2 else i + .5, 'quantity': i,
                 'sku': f'S00{i}', 'category': 'notebooks', 'brand': 'A', 'color': 'blue',
                 'material': 'paper', 'unit': '本', 'description': '"纸张"\n\n第 2 行'} for i in range(10)]
        options = candidates('items.py', f'items = {rows!r}\n')[0]['formats']
        self.assertEqual(('.json', '.csv', '.tsv', '.jsonl', '.yaml', '.yml', '.toml'), options)
        for value in (rows, {'设置': {'a': [True, -9, -0.0]}, 'k': '\x7f'}, {}, [], [[]], [{}]):
            with self.subTest(value=value):
                loaded, _, _ = self.round_trip(f'items = {value!r}\n', '.toml', 'items.toml')
                self.assertEqual(repr(value), repr(loaded['items']))
        for value in ([None], [{'key2': None}], [2**63]):
            self.assertNotIn('.toml', candidates('items.py', f'items = {value!r}')[0]['formats'])

    def test_only_top_level_unambiguous_literals_are_candidates(self):
        source = ('raise AssertionError("source executed")\n'
                  'items = [{"name": "paper"}]\n'
                  'nested = {"a": [[]]}\n'
                  'other = items + [{"name": "value"}]\n'
                  'def hidden():\n    local_data = [1, 2]\n')
        self.assertEqual(['items', 'nested'], [d['name'] for d in candidates('module.py', source)])
        self.assertEqual([], candidates('items.py', 'items = [\n'))
        for source in ('a = items = [1]', 'items = [1]\nitems = [2]', 'items = [f()]', 'items = [1 + 1]',
                       'items = [x for x in ys]', 'items = [b"bytes"]', 'items = [(1, 2)]', 'items = {1:"a"}',
                       'items = [{"a":1,"a":2}]', 'items = [{**a}]', 'items = [1e999]', 'items = [*a]',
                       'items = [True, -True]', 'items = {1, 2}', 'items = ["\\ud800"]',
                       'items = [{"password":"synthetic"}]', 'api_keys = ["test"]', 'items = [{"api_key":"a"}]',
                       '__file__ = "override"\nitems = [1]', 'if ready:\n    items = [1]'):
            with self.subTest(source=source):
                self.assertEqual([], candidates('items.py', source))
                with self.assertRaises(ValueError):
                    extract_response('items.py', source, 'items', '.json', 'items.json')

    def test_csv_rejects_unsafe_cells_and_nonrectangular_tables(self):
        for rows in ([], [{}], ['s'], [{'a': []}], [{'a': 1}, {'b': 2}], [{'a': 1, 'b': 2}, {'b': 3, 'a': 4}],
                     [{'a': '\t=SUM(A1)'}], [{'a': '+calc'}], [{'a': '－12'}], [{'@formula': 5}]):
            source = f'items = {rows!r}'
            with self.subTest(rows=rows):
                self.assertFalse(candidates('items.py', source)[0]['csv'])
                with self.assertRaisesRegex(ValueError, 'CSV'):
                    extract_response('items.py', source, 'items', '.csv', 'items.csv')

    def test_file_must_be_a_safe_sibling_with_the_selected_suffix(self):
        source = 'items = [{"a":1}]\n'
        self.assertEqual([], candidates('credentials.py', source))
        for suffix, name in (('.txt', 'items.txt'), ('.json', 'items.csv'), ('.json', '../other.json'),
                             ('.json', 'data/items.json'), ('.json', 'C:items.json'), ('.json', 'aux.json'),
                             ('.json', 'x\\items.json'), ('.csv', '.secret.csv'), ('.csv', 'credentials.csv')):
            with self.subTest(path=name), self.assertRaises(ValueError):
                extract_response('catalog/items.py', source, 'items', suffix, name)
