"""Offline differential diagnostics and public API compatibility tests."""

import unittest
from unittest.mock import patch

from reviewdesk import generation_checks as checks
from reviewdesk import intent_precompile as compiler


def finding(line, message='unknown'):
    return {'tool': 'Ruff', 'code': 'F821', 'message': message, 'severity': 'error',
            'path': 'm.py', 'line': line, 'column': 1, 'end_line': line, 'end_column': 2,
            'suggestion': '检查定义。'}


def compare(before, after, outputs=None):
    left, right = {'m.py': before}, {'m.py': after}
    programs = compiler.compare_programs(left, right)
    with patch.object(checks, '_diagnose', side_effect=outputs or [([], [])] * 4):
        return checks.compare_checks(left, right, programs['program_before'], programs['program_after'])


class GenerationCheckTests(unittest.TestCase):
    def test_line_movement_and_repeated_findings_are_paired_once(self):
        result = compare('a\na\nb\n', '\n\na\nc\n', [
            ([finding(1), finding(2), finding(3, 'b')], []),
            ([finding(3), finding(4, 'c')], []), ([], []), ([], [])])
        self.assertTrue(result['complete'])
        self.assertEqual([finding(3)], result['existing'])
        self.assertEqual([finding(4, 'c')], result['new'])
        self.assertEqual([finding(2), finding(3, 'b')], result['resolved'])

    def test_public_changes_include_call_sites_and_skip_private_definitions(self):
        before = ('class Item:\n    def total(self, n=1): return n\n'
                  'def show(): pass\ndef removed(): pass\ndef _local(): pass\nshow()\n')
        after = ('class Item:\n    def total(self, n=2): return n\n'
                 'def show(value): pass\nshow()\n')
        result = compare(before, after)
        self.assertEqual(3, len(result['new']))
        self.assertIn('默认值', str(result['new']))
        self.assertIn('必填', str(result['new']))
        self.assertIn('m.py:4', str(result['new']))
        self.assertIn('removed', str(result['new']))
        self.assertNotIn('_local', str(result['new']))
        self.assertTrue(all(item['tool'] == 'API' for item in result['new']))

    def test_backward_compatible_extension_is_not_new_breakage(self):
        result = compare('def run(value): pass\n', 'def run(value, *, risk=None): pass\n')
        self.assertEqual([], result['new'])
        self.assertTrue(result['complete'])

    def test_incomplete_runs_do_not_claim_a_fix_or_echo_exception(self):
        result = compare('x\n', 'y\n', [([finding(1)], []), ([], ['超时']), RuntimeError('private-value')])
        self.assertFalse(result['complete'])
        self.assertEqual([], result['resolved'])
        self.assertIn('超时', str(result['warnings']))
        self.assertIn('ty', str(result['warnings']))
        self.assertNotIn('private-value', str(result))

    def test_limit_is_explicit(self):
        rows = [finding(1)] * (checks.MAX_PER_GROUP + 1)
        result = compare('1\n', 'x\n', [([], []), (rows, []), ([], []), ([], [])])
        self.assertFalse(result['complete'])
        self.assertEqual(checks.MAX_PER_GROUP, len(result['new']))
        self.assertIn('仅保留', str(result['warnings']))
