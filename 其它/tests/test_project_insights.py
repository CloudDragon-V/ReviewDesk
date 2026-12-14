"""Architecture is static. Only explicit profile tests execute our synthetic Python fixtures."""

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from reviewdesk import project_insights as insights
from reviewdesk.workbench import Workbench


class ProjectInsightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.work = Workbench(self.root / 'workspace')
        self.addCleanup(self.work.close)

    def finish(self, identifier, status='succeeded'):
        for _ in range(1500):
            job = self.work.store.get_job(identifier)
            if job['status'] not in ('queued', 'running'):
                self.assertEqual(status, job['status'], job)
                return job['result'] if status == 'succeeded' else job['error']
            time.sleep(.01)
        self.fail('Synthetic project job timed out')

    def project(self, files):
        identifier = self.work.import_files('架构样例', [{'path': k, 'content': v} for k, v in files.items()],
                                            new_project=True)
        return self.finish(identifier)['revision_id']

    def profile(self, revision_id, **changes):
        body = {'entry_path': 'main.py', 'confirmed': True, 'stdin': '', **changes}
        return insights.start_profile(self.work, revision_id=revision_id, **body)

    def test_architecture_aliases_relative_imports_and_unconnected_files_without_running(self):
        marker = self.root / 'must-not-be-created'
        revision = self.project({
            'main.py': ('from pkg.maths import total as price\nfrom pathlib import Path\n'
                        f'Path({str(marker)!r}).touch()\n'
                        'if __name__ == "__main__":\n    print(price(), price())\n'),
            'pkg/__init__.py': 'from . import maths\n',
            'pkg/maths.py': 'from .const import RATE\n\ndef total():\n    return RATE\n',
            'pkg/const.py': 'RATE = 8\n',
            'unused.py': 'pass\n',
        })
        graph = insights.architecture(self.work, revision)
        self.assertFalse(marker.exists())
        self.assertEqual([], graph['warnings'])
        nodes = {node['path']: node for node in graph['nodes']}
        self.assertTrue(nodes['main.py']['entry'])
        self.assertEqual('根目录', nodes['main.py']['group'])
        self.assertIn('unused.py', nodes)
        self.assertEqual('pkg', nodes['pkg/maths.py']['group'])
        self.assertEqual(1, nodes['pkg/maths.py']['symbols'])
        edges = {(e['source'], e['target']): (e['calls'], e['imports']) for e in graph['edges']}
        self.assertEqual({('main.py', 'pkg/maths.py'): (2, 1), ('pkg/maths.py', 'pkg/const.py'): (0, 1),
                          ('pkg/__init__.py', 'pkg/maths.py'): (0, 1)}, edges)

    def test_large_architecture_is_bounded_and_every_endpoint_is_present(self):
        files = {f'module{i}.py': 'value = 1\n' for i in range(90)}
        files.update({f'caller{i}.py': ''.join(f'import module{n}\n' for n in range(25)) for i in range(10)})
        files['main.py'] = 'if __name__ == "__main__": pass\n'
        files['broken.py'] = 'def nope(:\n'
        graph = insights.architecture(self.work, self.project(files))
        paths = {item['path'] for item in graph['nodes']}
        self.assertEqual(80, len(paths))
        self.assertIn('main.py', paths)
        self.assertEqual(180, len(graph['edges']))
        self.assertTrue(all({edge['source'], edge['target']} <= paths for edge in graph['edges']))
        self.assertIn('解析', str(graph['warnings']))
        self.assertIn('最多', str(graph['warnings']))

    def test_profile_requires_consent_latest_entry_and_no_pending_requirements(self):
        revision = self.project({'main.py': '## 请计算结果 ##\n'})
        for body in ({'confirmed': False}, {'confirmed': 1}, {'entry_path': 'missing.py'},
                     {'entry_path': '../main.py'}, {'stdin': '中文' * 11000}):
            with self.assertRaises(ValueError):
                self.profile(revision, **body)
        self.assertIn('需求块', self.finish(self.profile(revision), 'failed'))
        self.assertFalse(self.work.execution_active())
        draft = self.work.open_editor(revision, 'main.py')
        self.finish(self.work.save_editor({**draft, 'content': 'print(1)\n'}))
        with self.assertRaisesRegex(ValueError, '最新'):
            self.profile(revision)

    def test_real_profile_on_local_copy_measures_calls_without_exposing_io(self):
        source = self.root / 'example'
        source.mkdir()
        (source / 'main.py').write_text('''from helper import weight
from pathlib import Path
Path("side-effect.txt").touch()
print(input())
for index in range(41):
    weight(index)
''', encoding='utf-8')
        (source / 'helper.py').write_text('def weight(index):\n    return sum(range(index))\n', encoding='utf-8')
        revision = self.finish(self.work.import_folder('运行测试', str(source)))['revision_id']
        result = self.finish(self.profile(revision, stdin='synthetic-private-stdin\n'))
        self.assertEqual('main.py', result['entry_path'])
        self.assertEqual(revision, result['revision_id'])
        self.assertGreater(result['elapsed_ms'], 0)
        self.assertNotIn('synthetic-private-stdin', str(result))
        self.assertNotIn(str(source), str(result))
        self.assertFalse((source / 'side-effect.txt').exists())
        self.assertEqual([], self.work.execution().list_runs()['runs'])
        row, = [item for item in result['hotspots'] if item['name'] == 'weight']
        self.assertEqual(('helper.py', 1, 41), (row['path'], row['line'], row['calls']))
        self.assertGreaterEqual(row['total_ms'], row['self_ms'])
        self.assertTrue(all(h['path'] in ('main.py', 'helper.py') for h in result['hotspots']))

    def test_only_top_fifty_project_locations_are_retained(self):
        text = ''.join(f'def f{i}(): return {i}\nf{i}()\n' for i in range(60))
        result = self.finish(self.profile(self.project({'main.py': text})))
        self.assertEqual(50, len(result['hotspots']))
        times = [h['self_ms'] for h in result['hotspots']]
        self.assertEqual(sorted(times, reverse=True), times)
        self.assertIn('50', str(result['warnings']))

    def test_failures_timeout_and_modified_report_stream_never_publish_fake_timings(self):
        cases = [('raise ValueError("private-marker")\n', '失败'),
                 ('import sys\nsys.__stdout__.write("fake profile")\n', '格式'),
                 ('import time\ntime.sleep(30)\n', '超时')]
        for source, message in cases:
            with self.subTest(message=message), patch.object(insights, 'PROFILE_TIMEOUT', 2):
                error = self.finish(self.profile(self.project({'main.py': source})), 'failed')
                self.assertIn(message, error)
                self.assertNotIn('private-marker', error)
                self.assertFalse(self.work.execution_active())

    def test_untrusted_json_needs_known_source_location_and_bounded_numbers(self):
        revision = self.project({'main.py': 'def task(): return 0\n'})
        row = dict(path='main.py', line=1, name='task', calls=1, self_ms=1, total_ms=2)
        for invalid in ({'path': '../other.py'}, {'line': 99}, {'name': 'other'}, {'calls': True},
                        {'self_ms': float('nan')}, {'self_ms': 3}, {'total_ms': 999}, {'details': 'secret'}):
            payload = json.dumps({'hotspots': [row | invalid], 'more': False, 'elapsed_ms': 4}).encode()
            record = dict(status='succeeded', truncated=False, started=0, ended=1, stdout_bytes=payload)
            with self.assertRaisesRegex(ValueError, '数据格式'):
                insights._report(self.work, revision, 'main.py', record, {'main.py'})
