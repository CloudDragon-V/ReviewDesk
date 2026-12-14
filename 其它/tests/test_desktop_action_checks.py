"""Offline acceptance tests for declared, opt-in post-generation steps."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtGui import QImage
from reviewdesk.action_checks import (
    baseline,
    inspect_local_outputs,
    parse_plan,
    supports_reuse,
    verify_outputs,
)
from reviewdesk.table_exports import export_table

ENTRY = {'entry': 'main.py'}
CHECK: dict = {'path': 'data/items.json', 'count': 100, 'unique': 'id'}


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'project'
        self.root.mkdir()
        self.items = self.root / CHECK['path']

    def test_optional_plan_and_python_entry_disclosures_do_no_io(self):
        with patch('socket.getaddrinfo', side_effect=AssertionError('DNS disabled')), \
                patch('urllib.request.urlopen', side_effect=AssertionError('HTTP disabled')):
            self.assertEqual({}, parse_plan(None, set()))
            self.assertEqual({**ENTRY, 'checks': [], 'urls': [], 'packages': []}, parse_plan(ENTRY, {'main.py'}))
            plan = {**ENTRY, 'checks': [CHECK], 'urls': ['https://example.org/products?limit=100'],
                    'packages': ['requests==2.32.5', 'pandas']}
            self.assertEqual(plan, parse_plan(plan, {'main.py'}))
            self.assertEqual('ui.pyw', parse_plan({'entry': 'ui.pyw'}, {'ui.pyw'})['entry'])
        self.assertEqual([], verify_outputs(self.root, [], baseline(self.root, [])))

    def test_rejects_commands_private_addresses_credentials_and_untrusted_paths(self):
        plans = [{'entry': 'other.py'}, {'entry': 'data.csv'}, {'entry': '../main.py'}, {'command': 'run'},
                 {'packages': 'name'}, {'packages': ['a', 'A==1']}, {'urls': [None]}]
        for pkg in ('--help', 'lib>=1', './file.whl', 'https://example.org/pkg', 'a&&b'):
            plans.append({'packages': [pkg]})
        for url in ('http://example.org', 'https://localhost', 'https://127.0.0.1', 'https://[::1]/',
                    'https://0x7f000001', 'https://192.168.0.1:443', 'https://169.254.169.254',
                    'https://user:pw@example.org', 'https://example.org/?access_token=hidden',
                    'https://example.org/?%6bey=value', 'https://bad.internal/', 'https://example.org/#secret'):
            plans.append({'urls': [url]})
        for name in ('../data.csv', 'data/../out.csv', 'data//out.csv', 'main.py', '.env', 'keys.json',
                     'secrets/items.json', 'private.key', 'D:/outside.txt', 'data/test.json:hidden'):
            plans.append({'checks': [{'path': name}]})
        for invalid in ({'count': True}, {'count': -2}, {'unique': ''}, {'unique': 'password'}, {'limit': 3}):
            plans.append({'checks': [{**CHECK, **invalid}]})
        plans.append({'checks': [CHECK, {**CHECK, 'path': CHECK['path'].upper()}]})
        for change in plans:
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_plan({**ENTRY, **change}, {'main.py', 'data.csv'})

    def test_reuse_requires_public_urls_and_positive_counts_for_all_outputs(self):
        plan = {**ENTRY, 'checks': [CHECK], 'urls': ['https://example.org/products']}
        original = parse_plan(plan, {'main.py'})
        self.assertNotIn('reuse', original)
        self.assertTrue(supports_reuse(original))
        for choice in (True, False):
            self.assertIs(choice, parse_plan({**plan, 'reuse': choice}, {'main.py'})['reuse'])
        for invalid in (0, 1, None, 'true', [], {}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, '布尔'):
                parse_plan({**plan, 'reuse': invalid}, {'main.py'})
        for change in ({'urls': []}, {'checks': []}, {'checks': [{**CHECK, 'count': 0}]},
                       {'checks': [CHECK, {'path': 'data/other.csv'}]}):
            with self.subTest(change=change):
                self.assertFalse(supports_reuse(parse_plan({**plan, **change, 'reuse': False}, {'main.py'})))
                with self.assertRaisesRegex(ValueError, '正整数'):
                    parse_plan({**plan, **change, 'reuse': True}, {'main.py'})

    def test_local_reuse_only_authorizes_unchanged_validated_files(self):
        checks: list[dict] = [{'path': name, 'count': 2, 'unique': 'id'}
                              for name in ('ok.csv', 'ok.xlsx', 'wrong.json', 'short.json', 'invalid.json', 'missing.tsv')]
        (self.root / 'ok.csv').write_bytes(b'id\n1\n2')
        (self.root / 'ok.xlsx').write_bytes(export_table('a.json', '[{"id":1},{"id":2}]', 'ok.xlsx')[0])
        (self.root / 'wrong.json').write_bytes(b'[{"id":1},{"id":1}]')
        (self.root / 'short.json').write_bytes(b'[{"id":1}]')
        (self.root / 'invalid.json').write_bytes(b'{')
        before = baseline(self.root, checks)
        reuse, messages = inspect_local_outputs(self.root, checks)
        self.assertEqual({'ok.csv', 'ok.xlsx'}, set(reuse))
        self.assertEqual(6, len(messages))
        self.assertIn('重复', messages[2])
        self.assertIn('实际 1 条', messages[3])
        self.assertIn('格式无效', messages[4])
        self.assertIn('缺失', messages[5])
        self.assertEqual(before, baseline(self.root, checks))
        with self.assertRaisesRegex(ValueError, 'wrong.json 与运行前相同'):
            verify_outputs(self.root, checks, before, reusable=reuse)
        for item in checks[2:5]:
            (self.root / item['path']).write_bytes(b'[{"id":1},{"id":2}]')
        (self.root / 'missing.tsv').write_bytes(b'id\n3\n4')
        result = verify_outputs(self.root, checks, before, reusable=reuse)
        self.assertEqual(2, sum('复用本地' in line for line in result))
        # A file replaced between local inspection and process launch has no prior approval.
        (self.root / 'ok.csv').write_bytes(b'id\n3\n4')
        with self.assertRaisesRegex(ValueError, 'ok.csv 与运行前相同'):
            verify_outputs(self.root, checks, baseline(self.root, checks), reusable=reuse)

    def test_100_ids_then_unchanged_detected_then_rewrite_allowed(self):
        old = baseline(self.root, [CHECK])
        self.items.parent.mkdir()
        self.items.write_text(json.dumps([{'id': n} for n in range(100)]))
        result = verify_outputs(self.root, [CHECK], old)
        self.assertIn('100 条', result[0])
        self.assertIn('id 未重复', result[0])
        same = baseline(self.root, [CHECK])
        with self.assertRaisesRegex(ValueError, '无法确认'):
            verify_outputs(self.root, [CHECK], same)
        original = self.items.stat()
        self.items.write_bytes(self.items.read_bytes())
        os.utime(self.items, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        self.assertEqual(result, verify_outputs(self.root, [CHECK], same))

    def test_count_unique_and_invalid_missing_or_empty_are_distinct(self):
        old = baseline(self.root, [CHECK])
        self.items.parent.mkdir()
        with self.assertRaisesRegex(ValueError, '未生成'):
            verify_outputs(self.root, [CHECK], old)
        cases = [('', '为空'), ('[{"id":1}]', '实际 1 条'), ('[{"id":1},{"id":1}]', '重复'),
                 ('[{"id":" "}]', '缺少'), ('[{}]', '缺少'), ('{}', '数组'), ('{', '格式无效')]
        for data, error in cases:
            self.items.write_text(data)
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, error):
                verify_outputs(self.root, [CHECK], old)
        self.items.write_text('[{},{}]')
        self.assertTrue(verify_outputs(self.root, [{'path': CHECK['path'], 'count': 2}], old))

    def test_csv_tsv_jsonl_ndjson_and_generic_binary(self):
        records = {'a.csv': 'id,n\n001,"一\n二"\n2,b\n', 'b.tsv': 'id\tx\n1\ta\n2\tb',
                   'c.jsonl': '{"id":1}\n{"id":2}\n', 'd.ndjson': '{"id":"a"}\n{"id":"b"}'}
        checks = [{'path': name, 'unique': 'id', 'count': 2} for name in records] + [{'path': 'report.pdf'}]
        old = baseline(self.root, checks)
        for name, body in records.items():
            (self.root / name).write_text(body, encoding='utf-8-sig', newline='')
        (self.root / 'report.pdf').write_bytes(b'%PDF-')
        self.assertEqual(5, len(verify_outputs(self.root, checks, old)))
        (self.root / 'b.tsv').write_bytes(b'id\tid\n1\ta\n2\tb')
        with self.assertRaisesRegex(ValueError, '重名'):
            verify_outputs(self.root, checks, old)

    def test_workbook_and_image_checked_from_actual_bytes(self):
        checks = [{'path': 'book.xlsx', 'count': 2, 'unique': 'id'}, {'path': 'logo.png'}]
        old = baseline(self.root, checks)
        book = self.root / 'book.xlsx'
        book.write_bytes(export_table('data.json', '[{"id":"001"},{"id":"002"}]', 'book.xlsx')[0])
        image = QImage(6, 3, QImage.Format.Format_RGB32)
        image.fill(0)
        self.assertTrue(image.save(str(self.root / 'logo.png')))
        result = verify_outputs(self.root, checks, old)
        self.assertIn('2 条', result[0])
        self.assertIn('6 × 3', result[1])
        (self.root / 'logo.png').write_bytes(b'not an image')
        with self.assertRaises(ValueError):
            verify_outputs(self.root, checks, old)
        book.write_bytes(b'not a workbook')
        with self.assertRaises(ValueError):
            verify_outputs(self.root, [checks[0]], old)

    def test_output_path_becomes_a_directory_junction_or_hard_link(self):
        old = baseline(self.root, [CHECK])
        other = self.root.parent / 'outside'
        other.mkdir()
        (other / 'items.json').write_text('[]')
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(other), str(self.items.parent))
        else:
            self.items.parent.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            verify_outputs(self.root, [CHECK], old)
        with self.assertRaises(ValueError):
            inspect_local_outputs(self.root, [CHECK])
        (self.root / 'copy.json').hardlink_to(other / 'items.json')
        with self.assertRaises(ValueError):
            baseline(self.root, [{'path': 'copy.json'}])
