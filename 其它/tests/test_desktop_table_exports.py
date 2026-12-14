"""Read synthetic OOXML and SQLite exports back without desktop or third-party libraries."""

import io
import json
import sqlite3
import unittest
import zipfile
from contextlib import closing
from xml.etree import ElementTree

from reviewdesk.table_exports import MAX_COLUMNS, MAX_ROWS, export_table


def _worksheet(data: bytes) -> ElementTree.Element:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        assert book.testzip() is None
        for part in book.namelist():
            ElementTree.fromstring(book.read(part))
            assert book.getinfo(part).date_time == (1980, 1, 1, 0, 0, 0)
        return ElementTree.fromstring(book.read('xl/worksheets/sheet1.xml'))


def _values(sheet: ElementTree.Element) -> dict:
    return {c.attrib['r']: (c.get('t'), ''.join(c.itertext())) for c in sheet.findall('.//{*}c')}


class TableExportTests(unittest.TestCase):
    def test_excel_has_native_cell_types_and_never_embeds_formulas(self):
        values = [{'SKU': '00027', '价格': 2.5, '数量': 8, '可售': True, '备注': '=2+2', '状态': None},
                  {'备注': ' 文具 & <a>\r\n第二行 ', '数量': -1, '价格': 0, '可售': False, 'SKU': '003', '状态': ''}]
        text = json.dumps(values, ensure_ascii=False)
        data, preview = export_table('items.json', text, 'results/items.xlsx')
        self.assertEqual(data, export_table('items.json', text, 'results/items.xlsx')[0])
        self.assertIn('2 行', preview)
        self.assertIn('6 列', preview)
        self.assertIn('00027', preview)
        sheet = _worksheet(data)
        extent = sheet.find('{*}dimension')
        assert extent is not None
        self.assertEqual('A1:F3', extent.get('ref'))
        self.assertFalse(sheet.findall('.//{*}f'))
        cell = _values(sheet)
        self.assertEqual(('inlineStr', '00027'), cell['A2'])
        self.assertEqual(('n', '2.5'), cell['B2'])
        self.assertEqual(('n', '8'), cell['C2'])
        self.assertEqual(('b', '1'), cell['D2'])
        self.assertEqual(('inlineStr', '=2+2'), cell['E2'])
        self.assertEqual((None, ''), cell['F2'])
        self.assertEqual(('inlineStr', '003'), cell['A3'])
        self.assertEqual(('b', '0'), cell['D3'])
        self.assertEqual(('inlineStr', values[1]['备注']), cell['E3'])

    def test_excel_delimited_input_remains_text_with_columns_beyond_z(self):
        for suffix, delimiter in (('.csv', ','), ('.tsv', '\t')):
            columns = delimiter.join(f'c{i}' for i in range(30))
            data = delimiter.join(f'{i:04d}' for i in range(30))
            raw, _ = export_table('a' + suffix, f'\ufeff{columns}\n{data}\n', 'a.xlsx')
            cells = _values(_worksheet(raw))
            self.assertEqual(('inlineStr', '0026'), cells['AA2'])
            self.assertEqual(('inlineStr', '0029'), cells['AD2'])

    def test_sqlite_memory_roundtrip_preserves_cells_and_quotes_identifiers(self):
        column = '); DROP TABLE data; -- "'
        values = [{column: '001', 'price': 1.5, 'on': True, 'optional': None},
                  {column: '002', 'price': 2, 'on': False, 'optional': '03'}]
        text = '\n'.join(json.dumps(row) for row in values)
        for ext in ('.sqlite', '.sqlite3', '.db'):
            raw, preview = export_table('items.jsonl', text, 'items' + ext)
            self.assertIn('SQLite', preview)
            with closing(sqlite3.connect(':memory:')) as conn:
                conn.deserialize(raw)
                self.assertEqual('ok', conn.execute('PRAGMA integrity_check').fetchone()[0])
                result = conn.execute('SELECT * FROM data ORDER BY rowid')
                self.assertEqual([x[0] for x in result.description], list(values[0]))
                self.assertEqual(result.fetchall(), [('001', 1.5, 1, None), ('002', 2, 0, '03')])

    def test_static_python_data_module_and_json_produce_equivalent_cells(self):
        items = [{'name': f'文具{i}', 'price': 3.25, 'sku': f'000{i}'} for i in range(100)]
        source = f'"""本地文具"""\n\nitems: list[dict] = {items!r}\n'
        generated, preview = export_table('items.py', source, 'items.xlsx')
        data, _ = export_table('items.json', json.dumps(items), 'items.xlsx')
        self.assertEqual(_values(_worksheet(generated)), _values(_worksheet(data)))
        self.assertIn('100 行', preview)
        self.assertIn('文具0', preview)
        self.assertNotIn('文具99', preview)

    def test_non_tables_sensitive_fields_and_dynamic_python_are_rejected(self):
        bad = [('script.py', 'raise AssertionError("executed")'), ('a.py', 'data=[{"a":f()}]'),
               ('a.py', 'data=[{"a":1}]\nprint(data)'), ('a.json', '{}'), ('a.json', '[]'),
               ('a.json', '[1,2]'), ('a.json', '[{"a": 1}, {"b": 2}]'), ('a.json', '[{"a": [1]}]'),
               ('a.json', '[{"a":1,"a":2}]'), ('a.json', '[{"a":NaN}]'), ('a.json', '[{"a":"\\u0000"}]'),
               ('a.json', '[{"password":42}]'), ('a.csv', 'a,A\n1,2'), ('a.tsv', 'x\ty\n1'),
               ('a.csv', 'a,b'), ('a.csv', 'a\n"unclosed'), ('a.csv', 'a\n' + 'b' * 32_768),
               ('a.md', 'one\ntwo'), ('credentials.json', '[{"a":1}]')]
        for source, contents in bad:
            with self.subTest(source=source, data=contents[:40]), self.assertRaises(ValueError):
                export_table(source, contents, 'a.xlsx')
        for target in ('data.zip', '../export.db', 'secrets.xlsx', '.git/export.xlsx', 'data.exe'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                export_table('a.csv', 'a\n1', target)

    def test_capacity_rejects_too_many_rows_columns_cells_or_bytes(self):
        header = ','.join(f'c{i}' for i in range(MAX_COLUMNS))
        for text in ('a\n' + '1\n' * (MAX_ROWS + 1), header + ',one_more\n',
                     header + '\n' + ('0,' * (MAX_COLUMNS - 1) + '0\n') * 1000,
                     'data\n' + 'x' * (2 * 1024 * 1024)):
            with self.assertRaises(ValueError):
                export_table('table.csv', text, 'table.sqlite')
