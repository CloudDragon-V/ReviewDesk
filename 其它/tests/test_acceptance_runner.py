"""Real acceptance subprocesses; all programs and credentials are synthetic."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from reviewdesk.acceptance_runner import run_cases
from reviewdesk.workbench import Workbench


def case(raw, expected, function='grade', path='main.py'):
    return {'mode': 'function' if function else 'stdio', 'path': path, 'function': function,
            'input': raw, 'expected': expected}


class AcceptanceRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.work = Workbench(self.root / 'workspace')
        self.addCleanup(self.work.close)

    def finish(self, job_id):
        for _ in range(1000):
            job = self.work.store.get_job(job_id)
            if job['status'] not in ('queued', 'running'):
                self.assertEqual('succeeded', job['status'], job)
                return job['result']['revision_id']
            time.sleep(.01)
        self.fail('Synthetic import timed out')

    def imported(self, text):
        return self.finish(self.work.import_files('验收样例', [{'path': 'main.py', 'content': text}], new_project=True))

    def test_grade_boundaries_and_no_expected_in_harness(self):
        revision = self.imported('''def grade(value):
    print('调试信息不参与比较')
    if value > 100: return '无效'
    if value >= 90: return '优秀'
    if value >= 80: return '良好'
    if value >= 60: return '及格'
    return '不及格'

def inspect_input():
    import sys, __main__
    return sorted(__main__.data.keys()) + [sys.stdin.read(), len(sys.argv)]
''')
        examples = [case('95', '优秀'), case('80', '良好'), case('60', '及格'),
                    case('59', '不及格'), case('101', '无效'), case('95', 'wrong'),
                    case('[]', '["function","input","path","",1]', 'inspect_input')]
        rows = run_cases(self.work, revision, examples)
        self.assertEqual([True] * 5 + [False, True], [row['passed'] for row in rows], rows)
        self.assertEqual('优秀', rows[5]['actual'])
        self.assertEqual([], self.work.execution().list_runs()['runs'])

    def test_console_and_each_case_uses_a_fresh_copy_of_local_files(self):
        folder = self.root / 'local'
        folder.mkdir()
        (folder / 'helper.py').write_text('LABEL = "结果"\n', encoding='utf-8')
        (folder / 'main.py').write_text('''from pathlib import Path
from helper import LABEL
assert not Path("case.txt").exists()
Path("case.txt").touch()
print(LABEL + input() + " ")
''', encoding='utf-8')
        revision = self.finish(self.work.import_folder('本机验收', str(folder)))
        rows = run_cases(self.work, revision, [case('甲\n', '结果甲 \r\n', ''), case('乙', '结果乙', '')])
        self.assertTrue(rows[0]['passed'], rows)
        self.assertFalse(rows[1]['passed'])
        self.assertEqual('结果乙 ', rows[1]['actual'])
        self.assertFalse((folder / 'case.txt').exists())

    def test_json_arguments_unicode_failure_redaction_and_limits(self):
        revision = self.imported('''def add(a, b): return a + b
def echo(x): return x
def fail(): raise ValueError("sensitive-marker")
def huge(): return 'a' * 2048
def flood(): print('b' * 150000)
def slow():
    import time
    time.sleep(30)
''')
        examples = [case('[95,1]', '96', 'add'), case('中文', '中文', 'echo'),
                    case('[[1,2]]', '[1, 2]', 'echo'), case('true', '1', 'echo'),
                    case('[]', '', 'fail'), case('[]', '', 'huge'), case('[]', '', 'flood'),
                    case('[]', '', 'slow'), case('[]', '', 'missing'), case('1', '1', 'echo')]
        with patch('reviewdesk.acceptance_runner.CASE_TIMEOUT', 1.5):
            rows = run_cases(self.work, revision, examples)
        self.assertEqual([True] * 3 + [False] * 6 + [True], [r['passed'] for r in rows], rows)
        self.assertIn('ValueError', rows[4]['error'])
        self.assertNotIn('sensitive-marker', str(rows))
        self.assertIn('超过', rows[5]['error'])
        self.assertIn('输出过多', rows[6]['error'])
        self.assertIn('超时', rows[7]['error'])
        self.assertIn('顶层函数', rows[8]['error'])
        self.assertFalse(self.work.execution_active())

    def test_invalid_entry_unresolved_requirement_and_run_conflict(self):
        blocked = self.imported('## 请输出结果 ##\n')
        with self.assertRaisesRegex(ValueError, '需求块'):
            run_cases(self.work, blocked, [case('', '', '')])
        revision = self.imported('def grade(x): return x\n')
        for invalid in [case('0', '0', '__builtins__'), case('0', '0', 'grade()'),
                        case('0', '0', path='../main.py')]:
            with self.assertRaises(ValueError):
                run_cases(self.work, revision, [invalid])
        with self.work.execution().snapshot_runner(revision):
            self.assertTrue(self.work.execution_active())
            with self.assertRaisesRegex(ValueError, '正在运行'):
                self.work.execution().start(revision, 'main.py')
            with self.assertRaisesRegex(ValueError, '正在运行'):
                run_cases(self.work, revision, [case('0', '0')])
        with patch('reviewdesk.execution_workflow.spawn_owned', side_effect=OSError('sensitive-marker')):
            with self.assertRaisesRegex(ValueError, '资源限制'):
                run_cases(self.work, revision, [case('0', '0')])
        self.assertFalse(self.work.execution_active())
