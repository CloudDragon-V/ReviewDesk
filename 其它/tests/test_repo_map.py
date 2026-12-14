"""Deterministic static relevance and mandatory context selection."""

import unittest
from typing import ClassVar

from reviewdesk import intent_precompile as compiler


class RepoMapTests(unittest.TestCase):
    files: ClassVar[dict[str, str]] = {
        'entry.py': 'from worker import run\n## 修改展示逻辑 ##\ndef main(): return run()\n',
        'worker.py': 'from core import compute\ndef run(): return compute()\n',
        'core.py': 'def compute(): return 3\n',
        'active.py': 'a = 0\n',
        'extra.py': 'x = 0\n',
        'unrelated.py': 'i = 0\n',
    }

    def select(self, files, **kwargs):
        return compiler.select_context(files, compiler.scan_requirements(files), **kwargs)

    def test_deterministic_personalized_order_and_bidirectional_relations(self):
        result = self.select(self.files)
        self.assertEqual(result, self.select(dict(reversed(self.files.items()))))
        scores = {r['path']: r['score'] for r in result['context_map']}
        self.assertAlmostEqual(1, sum(scores.values()))
        self.assertGreater(scores['worker.py'], scores['core.py'])
        self.assertGreater(scores['core.py'], scores['unrelated.py'])
        files = {**self.files, 'entry.py': self.files['entry.py'].replace('## 修改展示逻辑 ##', ''),
                 'core.py': '## 修改输出 ##\n' + self.files['core.py']}
        rows = {r['path']: r for r in self.select(files)['context_map']}
        self.assertIn('直接调用', rows['worker.py']['reason'])
        self.assertIn('间接关联', rows['entry.py']['reason'])

    def test_required_manual_and_active_files_survive_exact_budget(self):
        options = {'active_path': 'active.py', 'include_paths': ['extra.py', 'entry.py']}
        full = self.select(self.files, **options)
        need = {'entry.py', 'active.py', 'extra.py'}
        budget = full['context_chars'] - sum(len(v) for p, v in self.files.items() if p not in need)
        result = self.select(self.files, budget=budget, **options)
        self.assertEqual(need, set(result['files']))
        for row in result['context_map']:
            self.assertEqual(row['path'] in need, row['required'])
            self.assertEqual(row['required'], row['selected'])
            self.assertEqual(row['path'] in options['include_paths'], row['manual'])
        with self.assertRaisesRegex(ValueError, '预算不足'):
            self.select(self.files, budget=budget - 1, **options)

    def test_invalid_manual_paths_never_fall_back_to_optional(self):
        for paths in (['../other.py'], ['missing.py'], ['extra.py'] * 2, [None], 'extra.py'):
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, '手动补充'):
                self.select(self.files, include_paths=paths)
