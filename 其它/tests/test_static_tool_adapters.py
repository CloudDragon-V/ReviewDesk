"""Offline diagnostics on synthetic sources. No imports from the analyzed tree."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from reviewdesk import ruff_adapter as ruff, ty_adapter as ty
from reviewdesk.models import SourceFile


class StaticToolTests(unittest.TestCase):
    @unittest.skipUnless(ruff.ruff_executable(), 'Ruff is optional outside the packaged application')
    def test_extended_rules_with_legacy_review_compatibility(self):
        content = ('import os\n\ndef default(): return 1\n\ndef bad(items=[], value=default()):\n'
                   '    items.append(value)\n    return items\n\ndef transform(values):\n'
                   '    output = []\n    for item in values:\n        output.append(item * item)\n'
                   '    return output\n\ndef branches(value):\n' +
                   ''.join(f'    if value == {i}: return {i}\n' for i in range(12)))
        rows, notes = ruff.diagnose({'main.py': content})
        self.assertEqual([], notes)
        self.assertTrue({'B006', 'B008', 'PERF401', 'C901', 'F401'} <= {r['code'] for r in rows}, rows)
        self.assertTrue(all(r['tool'] == 'Ruff' and r['suggestion'] for r in rows))
        self.assertEqual(([], []), ruff.check_sources([SourceFile('main.py', content)]))

    @unittest.skipUnless(ty.ty_executable(), 'ty is optional outside the packaged application')
    def test_ty_cross_file_signature_and_missing_dependency(self):
        files = {'lib.py': 'def total(x: int) -> int:\n    return x\n',
                 '调用方 1.py': 'from lib import total\r\nimport synthetic_unavailable_package\r\ntotal("错误")\r\n'}
        rows, notes = ty.diagnose(files)
        self.assertEqual([], notes)
        rows = {item['code']: item for item in rows}
        error = rows['invalid-argument-type']
        self.assertEqual(('ty', '调用方 1.py', 3, 7, 3, 11, 'error'),
                         tuple(error[k] for k in ('tool', 'path', 'line', 'column', 'end_line', 'end_column', 'severity')))
        self.assertTrue(error['suggestion'])
        self.assertEqual('warning', rows['import-not-found']['severity'])

    def test_real_tools_do_not_import_sources_or_use_ambient_config(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'must-not-be-written.txt'
            content = (f'from pathlib import Path\r\nPath({str(marker)!r}).touch()\r\n'
                       'password: int = "sensitive-test-value"\r\nprint(missing)\r\n')
            files = {'dist/示例 1.py': content, '-option.PY': 'def unfinished(\n'}
            for plugin, executable in ((ruff, ruff.ruff_executable()), (ty, ty.ty_executable())):
                if not executable:
                    continue
                with self.subTest(plugin=plugin.__name__), patch.dict(os.environ, {
                    'TY_CONFIG_FILE': str(marker), 'RUFF_OUTPUT_FILE': str(marker), 'PYTHONPATH': folder
                }):
                    results, notes = plugin.diagnose(files)
                    self.assertEqual([], notes)
                    self.assertEqual(set(files), {r['path'] for r in results})
                    self.assertTrue(any(r['line'] == 4 and r['column'] == 7 for r in results))
                    self.assertNotIn('sensitive-test-value', str(results))
                    self.assertFalse(marker.exists())
                    self.assertEqual(([], []), plugin.diagnose({'ok.py': 'value = 1\n'}))
                    self.assertEqual(content, files['dist/示例 1.py'])

    def test_reject_unsafe_input_before_launch(self):
        for plugin, lookup in ((ty, 'ty_executable'), (ruff, 'ruff_executable')):
            with patch.object(plugin, lookup, return_value=Path('test.exe')), patch('subprocess.run') as launch:
                for files in ({'../out.py': ''}, {'C:/out.py': ''}, {'dir\\out.py': ''}, {'con.py': ''},
                              {'A.py': '', 'a.py': ''}, {'ty.toml': ''}, {'big.py': 'x' * (256 * 1024 + 1)}):
                    rows, notes = plugin.diagnose(files)
                    self.assertFalse(rows)
                    self.assertTrue(notes)
                launch.assert_not_called()

    def test_missing_timeout_malformed_and_oversized_outputs_are_not_success(self):
        for plugin, lookup in ((ty, 'ty_executable'), (ruff, 'ruff_executable')):
            files = {'main.py': 'pass\n'}
            with patch.object(plugin, lookup, return_value=None):
                self.assertIn('未安装', plugin.diagnose(files)[1][0])
            with patch.object(plugin, lookup, return_value=Path('mock.exe')):
                with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('mock', 20)):
                    self.assertIn('超时', plugin.diagnose(files)[1][0])
                for payload, expected in ((b'not-json', '格式无效'), (b' ' * 2_000_001, '超过')):
                    def command(args, **kwargs):
                        kwargs['stdout'].write(payload)
                        return subprocess.CompletedProcess(args, 0)
                    with patch('subprocess.run', side_effect=command):
                        self.assertIn(expected, plugin.diagnose(files)[1][0])

    def test_reject_external_tool_locations_and_invalid_columns(self):
        def command(args, **kwargs):
            path = kwargs['cwd'] / 'main.py'
            record = {'code': 'F821', 'filename': str(path), 'location': {'row': 1, 'column': 1},
                      'end_location': {'row': 1, 'column': 5}, 'message': 'undefined'}
            records = [record, dict(record, filename=str(path.parent.parent / 'main.py')),
                       dict(record, location={'row': True, 'column': 1}),
                       dict(record, end_location={'row': 1, 'column': 20})]
            kwargs['stdout'].write(json.dumps(records).encode())
            return subprocess.CompletedProcess(args, 1)

        with patch.object(ruff, 'ruff_executable', return_value=Path('mock.exe')), patch('subprocess.run', command):
            rows, notes = ruff.diagnose({'main.py': 'pass\n'})
            self.assertEqual(1, len(rows))
            self.assertTrue(notes)

    def test_frozen_lookup_only_uses_bundled_tools(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, '_MEIPASS', folder, create=True):
            tools = Path(folder) / 'tools'
            tools.mkdir()
            for name, lookup in (('ruff', ruff.ruff_executable), ('ty', ty.ty_executable)):
                self.assertIsNone(lookup())
                binary = tools / (name + ('.exe' if os.name == 'nt' else ''))
                binary.touch()
                self.assertEqual(binary, lookup())
