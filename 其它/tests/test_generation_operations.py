"""Offline create/replace protocol coverage for requirement-block generation."""

import copy
import unittest
from unittest.mock import patch

from reviewdesk import intent_precompile as intent


FILES = {
    'main.py': ('from pricing import total\n\n'
                'items = [{"name": "tea", "price": 20}]\n'
                '## 主函数输出优惠价格为50%之后的价格，items新建一个数据文件存起来 ##\n'
                'def main():\n    return total(items)\n'),
    'pricing.py': 'def total(items):\n    return sum(item["price"] for item in items)\n',
}


def response():
    """Return a synthetic model result, with no API request or credentials."""
    return {
        'summary': '商品迁入独立数据模块，新增折扣函数并更新主函数调用。',
        'edits': [
            {'action': 'replace', 'path': 'main.py', 'old': FILES['main.py'],
             'new': ('from items import get_items\nfrom pricing import discounted_total\n\n'
                     'def main():\n    return discounted_total(get_items(), discount=0.5)\n'),
             'reason': '读取独立商品数据并返回五折价格。'},
            {'action': 'replace', 'path': 'pricing.py', 'old': FILES['pricing.py'],
             'new': FILES['pricing.py'] + '\ndef discounted_total(items, discount=0.5):\n    return total(items) * (1 - discount)\n',
             'reason': '新增可复用的折扣函数。'},
            {'action': 'create', 'path': 'items.py', 'old': '',
             'new': 'ITEMS = [{"name": "tea", "price": 20}]\n\ndef get_items():\n    return list(ITEMS)\n',
             'reason': '在新文件中保存商品数据。'},
        ],
    }


class GenerationOperationTests(unittest.TestCase):
    def test_create_data_module_add_function_and_resolve_new_calls(self):
        original = dict(FILES)
        proposal = intent.make_proposal(FILES, response(), allowed_paths=set(FILES))
        self.assertEqual(original, FILES)
        created = next(edit for edit in proposal['edits'] if edit['path'] == 'items.py')
        self.assertEqual('create', created['action'])
        self.assertEqual('', created['before'])
        after = {**FILES, **{edit['path']: edit['after'] for edit in proposal['edits']}}
        comparison = intent.compare_programs(FILES, after)
        changes = {(item['path'], item['name']): item for item in comparison['symbol_changes']}
        self.assertEqual('added', changes[('items.py', 'items.get_items')]['kind'])
        discount = changes[('pricing.py', 'pricing.discounted_total')]
        self.assertEqual('added', discount['kind'])
        self.assertTrue(any('discount' in value for value in discount['parameters']))
        program = comparison['program_after']
        symbols = {item['id']: item for item in program['symbols']}
        called = {symbols[item['target']]['name'] for item in program['calls']
                  if item.get('resolved') and symbols[item['source']]['name'] == 'main'}
        self.assertTrue({'get_items', 'discounted_total'}.issubset(called))
        self.assertIn('items.py', comparison['memory_after'])

    def test_old_responses_default_to_replace_and_allow_new_functions(self):
        proposal = intent.make_proposal(intent.DEMO_FILES, intent.demo_response(intent.DEMO_FILES))
        self.assertEqual({'replace'}, {edit['action'] for edit in proposal['edits']})
        after = {**intent.DEMO_FILES, **{edit['path']: edit['after'] for edit in proposal['edits']}}
        comparison = intent.compare_programs(intent.DEMO_FILES, after)
        self.assertTrue(any(change['name'] == 'models.matches_risk' and change['kind'] == 'added'
                            for change in comparison['symbol_changes']))

    def test_cannot_create_over_existing_file_even_when_omitted_from_context(self):
        files = {**FILES, 'items.py': 'ORIGINAL = True\n'}
        with self.assertRaisesRegex(ValueError, '占用'):
            intent.make_proposal(files, response(), allowed_paths=set(FILES))

    def test_create_paths_reject_traversal_reserved_and_excluded_locations(self):
        bad_paths = ('../items.py', '/items.py', 'C:/items.py', 'data\\items.py',
                     '.private/items.py', 'node_modules/items.py', 'build/items.py',
                     'secrets.py', 'credentials_local.py', 'items.json', 'data/NUL.py',
                     'CON/items.py', 'items.py:payload', 'folder./items.py')
        for path in bad_paths:
            candidate = response()
            candidate['edits'][2]['path'] = path
            with self.subTest(path=path), self.assertRaises(ValueError):
                intent.make_proposal(FILES, candidate)

    def test_creation_rejects_case_insensitive_file_and_directory_conflicts(self):
        cases = [({'ITEMS.PY': 'value = 1\n'}, 'items.py'),
                 ({'folder.py': 'value = 1\n'}, 'FOLDER.PY/items.py'),
                 ({'items.py/child.py': 'value = 1\n'}, 'ITEMS.PY')]
        for extra, path in cases:
            candidate = response()
            candidate['edits'][2]['path'] = path
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, '冲突'):
                intent.make_proposal({**FILES, **extra}, candidate)

    def test_creation_rejects_duplicate_and_conflicting_new_paths_in_any_order(self):
        for path in ('ITEMS.PY', 'items.py/child.py'):
            candidate = response()
            extra = copy.deepcopy(candidate['edits'][2])
            extra['path'] = path
            for creations in ([candidate['edits'][2], extra], [extra, candidate['edits'][2]]):
                candidate['edits'] = response()['edits'][:2] + creations
                with self.subTest(path=path, order=creations[0]['path']), self.assertRaisesRegex(ValueError, '冲突'):
                    intent.make_proposal(FILES, candidate)

    def test_new_package_uses_existing_import_exclusion_exception(self):
        candidate = response()
        candidate['edits'][2]['path'] = 'build/items.py'
        candidate['edits'].append({'action': 'create', 'path': 'build/__init__.py', 'old': '',
                                   'new': '# Python package\n', 'reason': '建立模块包。'})
        proposal = intent.make_proposal(FILES, candidate)
        self.assertEqual({'build/items.py', 'build/__init__.py'},
                         {edit['path'] for edit in proposal['edits'] if edit['action'] == 'create'})

    def test_empty_package_module_remains_a_file_creation(self):
        candidate = response()
        candidate['edits'].append({'action': 'create', 'path': 'data/__init__.py', 'old': '',
                                   'new': '', 'reason': '建立可导入的数据包。'})
        proposal = intent.make_proposal(FILES, candidate)
        created = next(edit for edit in proposal['edits'] if edit['path'] == 'data/__init__.py')
        self.assertEqual('create', created['action'])
        self.assertEqual('', created['before'])
        self.assertEqual('', created['after'])
        after = {**FILES, **{edit['path']: edit['after'] for edit in proposal['edits']}}
        self.assertIn('data/__init__.py', intent.build_notebook(after))

    def test_create_requires_explicit_action_empty_old_and_complete_source(self):
        alterations = ({'action': 'delete'}, {'action': None}, {'old': 'existing'},
                       {'new': 'value = "\x00"\n'}, {'new': 'def broken(:\n'})
        for alteration in alterations:
            candidate = response()
            candidate['edits'][2].update(alteration)
            with self.subTest(alteration=alteration), self.assertRaises(ValueError):
                intent.make_proposal(FILES, candidate)
        candidate = response()
        del candidate['edits'][2]['action']
        with self.assertRaisesRegex(ValueError, '源码内'):
            intent.make_proposal(FILES, candidate)

    def test_new_file_is_compiled_but_never_executed(self):
        candidate = response()
        candidate['edits'][2]['new'] += '\nraise AssertionError("must never execute")\n'
        self.assertEqual(3, len(intent.make_proposal(FILES, candidate)['edits']))

    def test_new_file_must_not_leave_pending_requirements(self):
        candidate = response()
        candidate['edits'][2]['new'] += '\n## 未完成的第二个需求 ##\n'
        with self.assertRaisesRegex(ValueError, '未实现需求块'):
            intent.make_proposal(FILES, candidate)

    def test_creation_obeys_aggregate_file_count_and_size_limits(self):
        with patch.object(intent, 'MAX_FILES', 2), self.assertRaisesRegex(ValueError, 'Python 源码文件'):
            intent.make_proposal(FILES, response())
        size = sum(len(value.encode('utf-8')) for value in FILES.values())
        with patch.object(intent, 'MAX_TOTAL_BYTES', size), self.assertRaisesRegex(ValueError, '项目 8 MiB'):
            intent.make_proposal(FILES, response())
        candidate = response()
        candidate['edits'][2]['new'] += '\n#' + 'x' * 513
        with patch.object(intent, 'MAX_FILE_BYTES', 512), self.assertRaises(ValueError):
            intent.make_proposal(FILES, candidate)

    def test_empty_edits_has_actionable_error_without_echoing_model_summary(self):
        with self.assertRaises(ValueError) as result:
            intent.make_proposal(FILES, {'summary': 'PRIVATE_SUMMARY', 'edits': []})
        self.assertIn('没有返回可应用的代码改动', str(result.exception))
        self.assertNotIn('精确替换', str(result.exception))
        self.assertNotIn('PRIVATE_SUMMARY', str(result.exception))

    def test_syntax_failure_never_echoes_source_literals(self):
        candidate = response()
        candidate['edits'][2]['new'] = 'PRIVATE_LITERAL = "unterminated'
        with self.assertRaises(ValueError) as result:
            intent.make_proposal(FILES, candidate)
        self.assertIn('编译检查失败', str(result.exception))
        self.assertNotIn('PRIVATE_LITERAL', str(result.exception))


if __name__ == '__main__':
    unittest.main()
