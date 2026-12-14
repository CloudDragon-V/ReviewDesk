"""Offline proposal checks for desktop create-only resource edits."""

import unittest

from reviewdesk.analysis import MAX_FILE_BYTES
from reviewdesk.generation_resources import SUPPORTED_SUFFIXES, validate_resource
from reviewdesk.intent_precompile import ProposalCompileError, make_proposal


def _new(path, content):
    return {'action': 'create', 'path': path, 'old': '', 'new': content, 'reason': '生成数据文件'}


class DesktopResourceProposalTests(unittest.TestCase):
    def setUp(self):
        self.before = 'items = [{"name": "文具"}]\n## 将商品放进 JSON 并按数据文件读取 ##\n'
        self.after = ('import json\nfrom pathlib import Path\n'
                      'items = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))\n')
        self.files = {'items.py': self.before, 'main.py': 'from items import items\nprint(items)\n'}
        self.edit = {'action': 'replace', 'path': 'items.py', 'old': self.before,
                     'new': self.after, 'reason': '从项目内读取数据'}

    def response(self, *extras):
        return {'summary': '提取数据', 'edits': [self.edit, *extras]}

    def test_items_becomes_a_json_loader_with_a_separate_data_file(self):
        data = '[{"name":"文具","date":null,"enabled":true}]\n'
        response = self.response(_new('items.json', data), _new('docs/items.md', '## 这是标题 ##\n'),
                                 _new('preview.pyw', 'from items import items\n'))
        proposal = make_proposal(self.files, response, allowed_paths={'items.py'}, desktop_resources=True)
        by_path = {edit['path']: edit for edit in proposal['edits']}
        self.assertEqual({'items.json', 'items.py', 'docs/items.md', 'preview.pyw'}, by_path.keys())
        self.assertEqual({'action': 'create', 'path': 'items.json', 'before': '', 'after': data,
                          'reason': '生成数据文件'}, by_path['items.json'])
        self.assertEqual(self.after, by_path['items.py']['after'])
        self.assertEqual(self.before, self.files['items.py'])
        self.assertNotIn('items.json', self.files)

    def test_explicit_desktop_mode_does_not_weaken_other_source_checks(self):
        new = _new('items.json', '[]')
        with self.assertRaisesRegex(ValueError, '有效的 Python'):
            make_proposal(self.files, self.response(new))
        with self.assertRaisesRegex(ValueError, '本次发送的源码内'):
            make_proposal(self.files, self.response(new), allowed_paths={'main.py'}, desktop_resources=True)
        with self.assertRaisesRegex(ValueError, '未实现需求块'):
            make_proposal(self.files, {'summary': '仍有需求', 'edits': [new]}, desktop_resources=True)
        with self.assertRaises(ProposalCompileError):
            make_proposal(self.files, self.response(new, _new('bad.py', 'print(')), desktop_resources=True)
        with self.assertRaisesRegex(ValueError, '依赖'):
            make_proposal(self.files, self.response(new, _new('build/bad.py', 'x=1')), desktop_resources=True)

    def test_resource_replacement_and_implicit_overwrites_are_never_allowed(self):
        edit = dict(_new('items.json', '[1]'), action='replace', old='[]')
        for extras in ([edit], [_new('items.json', '[]'), edit],
                       [_new('items.json', '[]'), _new('ITEMS.JSON', '[]')],
                       [_new('items.json', '[]'), _new('items.json/a.py', 'x=1')],
                       [_new('data/a.py', 'x=1'), _new('data/a.py/items.json', '{}')],
                       [_new('main.py/a.json', '{}')], [dict(_new('items.csv', 'x'), old='y')]):
            with self.subTest(extras=extras), self.assertRaises(ValueError):
                make_proposal(self.files, self.response(*extras), desktop_resources=True)

    def test_supported_data_formats_preserve_exact_bytes(self):
        examples = {'.json': '[]', '.jsonl': '{"a":1}\r\n{"a":2}\r\n',
                    '.csv': 'id,title\r\n1,"A, B"\r\n2,"多行\n内容"\r\n', '.tsv': 'id\ttitle\n1\tA\n',
                    '.txt': '纯文本', '.md': '## 数据 ##', '.rst': '标题\n====', '.toml': 'items = [1]',
                    '.ini': '[items]\ncount=1', '.cfg': 'enabled=true', '.yml': 'items: [1]', '.yaml': 'a: 1',
                    '.xml': '<items/>', '.sql': 'SELECT 1;', '.html': '<p>items</p>', '.js': 'let a = 1;',
                    '.css': 'body {color: green;}'}
        self.assertTrue(examples.keys() <= SUPPORTED_SUFFIXES)
        for suffix in SUPPORTED_SUFFIXES - examples.keys():
            sample = {'.ipynb': '{"cells":[],"metadata":{},"nbformat":4,"nbformat_minor":5}',
                      '.svg': '<svg/>', '.xsd': '<schema/>'}.get(suffix, '{}')
            validate_resource('example' + suffix, sample)
        extras = [_new('数据/示例' + suffix.upper(), value) for suffix, value in examples.items()]
        result = make_proposal(self.files, self.response(*extras), desktop_resources=True)
        converted = {e['path']: e['after'] for e in result['edits'] if e['action'] == 'create'}
        self.assertEqual({e['path']: e['new'] for e in extras}, converted)

    def test_invalid_structured_data_does_not_expose_content_in_errors(self):
        for path, content in [('a.json', '[1,]'), ('a.json', '{"dup": 1, "dup": 2}'),
                              ('a.json', '[NaN,Infinity]'), ('a.json', '"\\uD800"'),
                              ('a.jsonl', '{}\ninvalid\n'), ('a.jsonl', '{}\n\n{}'),
                              ('a.csv', 'a,b\n1'), ('a.tsv', 'a\tb\n1\t"bad'),
                              ('a.toml', 'a ='), ('a.xml', '<root>'), ('a.xml', '<!DOCTYPE x><x/>')]:
            with self.subTest(path=path, data=content), self.assertRaisesRegex(ValueError, '格式') as error:
                make_proposal(self.files, self.response(_new(path, content)), desktop_resources=True)
            self.assertNotIn(content, str(error.exception))

    def test_unsafe_or_unsupported_resource_names_are_rejected(self):
        for path in ('data/../items.json', 'C:/items.json', 'aux.json', 'data\\items.json', 'a.json:part',
                     'data/nuL/items.json', '.git/a.txt', 'data/.hidden/items.json', 'env/data.json',
                     'venv/data.json', 'conda-meta/history.txt', 'node_modules/data.json', 'dist/x.json',
                     'secret.json', 'auth/credentials.json', 'api-keys/data.txt', 'private_key.txt',
                     'local_settings.ini', '.env.yml', 'keys.json', 'data/.env', 'x.exe', 'x.dll', 'x.py'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_resource(path, '{}')

    def test_text_constraints_and_multibyte_budget(self):
        for bad in ('x\x00y', '\udfff', 'password = plain', '{"api_key":"test-value"}'):
            with self.subTest(content=bad), self.assertRaises(ValueError):
                validate_resource('example.txt', bad)
        data = '文' * (MAX_FILE_BYTES // 3) + 'x' * (MAX_FILE_BYTES % 3)
        validate_resource('items.txt', data)
        with self.assertRaisesRegex(ValueError, '256 KiB'):
            validate_resource('items.txt', data + 'x')
        with self.assertRaisesRegex(ValueError, '8 MiB'):
            make_proposal(self.files, self.response(*(_new(f'{n}.txt', data) for n in range(33))),
                          desktop_resources=True)
