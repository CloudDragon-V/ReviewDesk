"""Offline tests of preview-only conversions in the native editor."""

import ast
import csv
import io
import json
import tomllib
import unittest
from unittest.mock import patch

from reviewdesk.file_conversion import conversion_kind, convert_text

ITEMS = '[{"id":"001","name":"蓝,笔"},{"name":"茶\\n杯","id":"002"}]'


class ConversionTests(unittest.TestCase):
    def test_json_ndjson_csv_tsv_round_trip_keeps_ids_quotes_and_multiline(self):
        data = convert_text('raw.json', ITEMS, 'data/items.ndjson')
        self.assertEqual(2, len(data.splitlines()))
        table = convert_text('items.ndjson', data, 'items.csv')
        self.assertEqual(['id', 'name'], next(csv.reader(io.StringIO(table))))
        tsv = convert_text('items.csv', table, 'items.tsv')
        self.assertTrue(tsv.startswith('id\tname'))
        self.assertEqual(json.loads(ITEMS), json.loads(convert_text('items.tsv', tsv, 'items.json')))
        self.assertEqual(data, convert_text('a.ndjson', data, 'b.jsonl'))

    def test_data_only_python_and_generated_python_have_real_structured_output(self):
        text = 'ITEMS = [{"name":"水瓶","price":42,"ok":True}]\n'
        data = convert_text('items.py', text, 'data/items.json')
        documented = '"""商品数据文件。"""\n' + text
        self.assertEqual(data, convert_text('items.py', documented, 'data/items.json'))
        self.assertEqual([{'name': '水瓶', 'price': 42, 'ok': True}], json.loads(data))
        self.assertIn('水瓶,42,true', convert_text('items.py', text, 'data/items.csv'))
        py = convert_text('items.json', data, 'generated/items.pyw')
        self.assertTrue(py.startswith('DATA = '))
        self.assertEqual(json.loads(data), ast.literal_eval(py.removeprefix('DATA = ')))
        self.assertEqual(data, convert_text('items.pyw', py, 'data/items.json'))

    def test_dynamic_code_is_text_and_is_never_run(self):
        source = 'import socket\nsocket.create_connection(("example.com", 80))\n'
        with patch('socket.create_connection', side_effect=AssertionError('network forbidden')), \
                patch('builtins.open', side_effect=AssertionError('disk forbidden')):
            self.assertEqual(source, json.loads(convert_text('script.py', source, 'example.json')))
            self.assertIn('socket.create_connection', convert_text('script.py', source, 'example.md'))
            self.assertEqual(source, convert_text('script.py', source, 'example.pyw'))

    def test_notebook_code_only_excludes_markdown_and_outputs(self):
        script = 'print("茶")\n'
        nb = json.loads(convert_text('main.py', script, 'sub/book.ipynb'))
        self.assertEqual(4, nb['nbformat'])
        self.assertEqual('code', nb['cells'][0]['cell_type'])
        self.assertEqual([], nb['cells'][0]['outputs'])
        nb['cells'][0]['outputs'] = [{'text': 'old output'}]
        nb['cells'].insert(0, {'cell_type': 'markdown', 'source': 'Introduction'})
        self.assertEqual(script, convert_text('book.ipynb', json.dumps(nb), 'sub/out.py'))
        raw = convert_text('readme.md', '## Intro', 'text.ipynb')
        self.assertEqual('markdown', json.loads(raw)['cells'][0]['cell_type'])
        with self.assertRaisesRegex(ValueError, '没有代码单元'):
            convert_text('text.ipynb', raw, 'out.py')

    def test_toml_xml_and_generic_xml(self):
        original = {'shop': {'title': '文具 & 图书', 'open': True}, 'items': json.loads(ITEMS)}
        data = json.dumps(original)
        toml = convert_text('shop.json', data, 'config/shop.toml')
        self.assertEqual(original, tomllib.loads(toml))
        xml = convert_text('shop.toml', toml, 'shop.xml')
        self.assertIn('&amp;', xml)
        self.assertEqual(original, json.loads(convert_text('shop.xml', xml, 'shop.json')))
        generic = json.loads(convert_text('tree.xml', '<a x="1"><b>茶</b></a>', 'shop.json'))
        self.assertEqual({'x': '1'}, generic['attributes'])
        self.assertEqual('茶', generic['children'][0]['text'])

    def test_markdown_html_escape_and_unchanged_text_for_other_extensions(self):
        source = '<script>alert(1)</script>\n' + chr(96) * 3
        md = convert_text('raw.txt', source, 'docs/escaped.md')
        self.assertTrue(md.startswith(chr(96) * 4))
        self.assertNotIn('<script>', convert_text('raw.txt', source, 'docs/escaped.html'))
        for name in ('src/test.js', 'test.yaml', 'tools/run.ps1', 'Dockerfile', '.gitignore', 'build.mk.txt'):
            with self.subTest(name=name):
                self.assertTrue(conversion_kind('raw.txt', name).startswith('原文另存'))
                self.assertEqual(source, convert_text('raw.txt', source, name))

    def test_stub_and_python_targets_validate_syntax(self):
        source = 'def name() -> str: ...\n'
        self.assertEqual(source, convert_text('module.py', source, 'typing/api.pyi'))
        self.assertEqual(source, convert_text('module.pyi', source, 'module.py'))
        for name in ('test.py', 'test.pyw', 'test.pyi'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                convert_text('bad.py', 'print(', name)

    def test_rejects_corrupt_structures_unsafe_paths_and_private_files(self):
        cases = (
            ('a.json', '{"x":1,"x":2}', 'a.toml'),
            ('a.json', '{"name":null}', 'a.toml'),
            ('a.json', '[{"v":" =1+2"}]', 'a.csv'),
            ('a.json', '[{"v":"＠cmd"}]', 'a.tsv'),
            ('a.ndjson', '{}\n\n{}', 'a.json'),
            ('a.csv', 'a,a\n1,2', 'a.json'),
            ('a.csv', 'a,b\n1', 'a.json'),
            ('a.csv', 'name,api_key\nalice,value', 'a.json'),
            ('a.json', '[{"name":"x"},{"id":1}]', 'a.csv'),
            ('a.xml', '<!DOCTYPE data><data/>', 'a.json'),
            ('.env', 'TEXT=123', 'safe.txt'),
            ('secrets.py', 'DATA = []', 'safe.json'),
            ('raw.txt', 'password=example', 'copy.txt'),
            ('a.json', '[]', 'output/.env'),
            ('a.json', '[]', 'credentials.py'),
            ('a.json', '[]', 'docs/CON.py'),
            ('a.json', '[]', '../escape.py'),
            ('a.json', '[]', 'docs/../escape.json'),
            ('a.json', '[]', 'docs/test.exe'),
            ('a.json', ITEMS, 'docs/report.xlsx'),
            ('a.json', '{}', 'docs/preview.png'),
        )
        for source, content, target in cases:
            with self.subTest(source=source, target=target), self.assertRaises(ValueError):
                convert_text(source, content, target)
