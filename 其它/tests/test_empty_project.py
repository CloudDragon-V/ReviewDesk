"""Real HTTP/SQLite contracts for distinct, persistent zero-file projects."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from reviewdesk.web_api import create_app


class EmptyProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.frontend = self.root / 'web'
        self.frontend.mkdir()
        (self.frontend / 'index.html').write_text('<html>fixture</html>', encoding='utf-8')
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.openai = self.enterContext(patch('reviewdesk.openai_api.OpenAIClient._request',
                                            side_effect=AssertionError('No paid API calls')))
        self.deepseek = self.enterContext(patch('reviewdesk.api.DeepSeekClient._request',
                                              side_effect=AssertionError('No paid API calls')))
        self.spawn = self.enterContext(patch('reviewdesk.execution_workflow.spawn_owned',
                                           side_effect=AssertionError('No source execution')))
        self.open_app()

    def open_app(self):
        self.app = create_app(self.root / 'data', self.frontend)
        self.client = TestClient(self.app, base_url='http://127.0.0.1')
        self.client.__enter__()
        self.workspace = self.app.state.workspace
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.openai.assert_not_called()
        self.deepseek.assert_not_called()
        self.spawn.assert_not_called()

    def post(self, path, body):
        return self.client.post('/api' + path, headers=self.headers, json=body)

    def get(self, path):
        response = self.client.get('/api' + path, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def finish(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        identifier = response.json()['job_id']
        for _ in range(300):
            job = self.get('/jobs/' + identifier)
            if job['status'] not in {'queued', 'running'}:
                self.assertEqual(job['status'], 'succeeded', job)
                return job
            time.sleep(.01)
        self.fail('Fixture job did not complete')

    def create(self, name='空白项目'):
        return self.finish(self.post('/projects', {'project_name': name}))

    def test_same_name_creates_distinct_zero_file_snapshots_with_creation_provenance(self):
        first, second = self.create(), self.create()
        self.assertEqual(first['kind'], 'create_project')
        self.assertNotEqual(first['result']['project_id'], second['result']['project_id'])
        self.assertNotEqual(first['result']['revision_id'], second['result']['revision_id'])
        self.assertEqual(len(self.get('/projects')['projects']), 2)
        for job in (first, second):
            result = job['result']
            self.assertTrue(result['created'])
            self.assertTrue(result['empty_project'])
            self.assertIsNone(result['source_path'])
            revision = self.get('/revisions/' + result['revision_id'])
            self.assertEqual(revision['sources'], [])
            self.assertEqual(revision['file_count'], 0)
            self.assertEqual(revision['findings'], [])
            self.assertEqual(revision['program']['creation'], {'kind': 'empty_project', 'source': 'new_project'})
            history = self.get('/projects/' + result['project_id'] + '/revisions')['revisions']
            self.assertEqual([item['id'] for item in history], [result['revision_id']])
            event = self.get('/projects/' + result['project_id'] + '/journal')['events'][0]
            self.assertEqual((event['kind'], event['title'], event['file_count']),
                             ('create_project', '创建空白项目', 0))
            self.assertEqual(event['job_id'], job['id'])

    def test_empty_snapshot_survives_restart_and_refresh_without_creating_a_file(self):
        result = self.create('持久化空项目')['result']
        self.client.__exit__(None, None, None)
        self.open_app()
        project = self.get('/projects')['projects'][0]
        self.assertEqual(project['id'], result['project_id'])
        self.assertEqual(project['latest_revision_id'], result['revision_id'])
        self.assertEqual(self.get('/revisions/' + result['revision_id'])['sources'], [])
        refreshed = self.finish(self.post('/projects/' + project['id'] + '/refresh', {}))['result']
        self.assertEqual(refreshed['revision_id'], result['revision_id'])
        self.assertTrue(refreshed['unchanged'])
        event = self.get('/projects/' + project['id'] + '/journal')['events'][0]
        self.assertEqual(event['kind'], 'create_project')

    def test_add_empty_python_file_then_edit_compile_and_review_without_executing(self):
        original = self.create()['result']
        added = self.finish(self.post('/revisions/' + original['revision_id'] + '/files', {
            'files': [{'path': 'main.py', 'content_base64': ''}]}))['result']
        self.assertEqual(added['project_id'], original['project_id'])
        opened = self.post('/editor/open', {'revision_id': added['revision_id'], 'path': 'main.py'}).json()
        self.assertEqual(opened['content'], '')
        trap = self.root / 'must-not-execute.txt'
        content = f'from pathlib import Path\nPath({str(trap)!r}).write_text("executed")\nvalue = 1\n'
        body = {key: opened[key] for key in ('revision_id', 'path', 'expected_sha256', 'disk_sha256')}
        saved = self.finish(self.post('/editor/save', {**body, 'content': content}))['result']
        compiled = self.post('/execution/compile', {'revision_id': saved['revision_id']})
        self.assertEqual(compiled.status_code, 200, compiled.text)
        self.assertTrue(compiled.json()['ok'])
        self.assertEqual(compiled.json()['files_checked'], 1)
        reviewed = self.finish(self.post('/review', {'revision_id': saved['revision_id'],
                              'use_ai': False, 'use_ruff': False}))
        self.assertIn('review_id', reviewed['result'])
        self.assertFalse(trap.exists())
        self.assertEqual(self.get('/revisions/' + original['revision_id'])['sources'], [])
        self.assertEqual(self.get('/revisions/' + saved['revision_id'])['sources'][0]['content'], content)
        self.client.__exit__(None, None, None)
        self.open_app()
        self.assertEqual(self.get('/projects')['projects'][0]['latest_revision_id'], saved['revision_id'])

    def test_empty_compile_run_generation_and_review_reject_without_success_or_spawning(self):
        result = self.create()['result']
        for path, body in (
            ('/execution/compile', {'revision_id': result['revision_id']}),
            ('/execution/start', {'revision_id': result['revision_id'], 'entry_path': 'main.py'}),
            ('/generation/preview', {'revision_id': result['revision_id']}),
            ('/review/preview', {'revision_id': result['revision_id'], 'use_ruff': False}),
            ('/editor/open', {'revision_id': result['revision_id'], 'path': 'main.py'}),
        ):
            with self.subTest(path=path):
                response = self.post(path, body)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertTrue(response.json()['detail'])
        self.assertEqual(self.get('/execution/runs'), {'runs': [], 'active_id': None})
        self.assertEqual(self.get('/revisions/' + result['revision_id'])['sources'], [])

    def test_authorization_names_and_nonempty_import_policy_are_preserved(self):
        self.assertEqual(self.client.post('/api/projects', json={}).status_code, 403)
        for body in ({'project_name': ''}, {'project_name': '   '}, {'project_name': 'bad\x00name'},
                     {'project_name': 'x' * 151}, {'files': []}, {'project_id': 'existing'},
                     {'language': 'python'}):
            with self.subTest(body=body):
                self.assertIn(self.post('/projects', body).status_code, (400, 422))
        self.assertEqual(self.get('/projects')['projects'], [])
        self.assertEqual(self.post('/import', {'project_name': 'empty import', 'files': [],
                                             'new_project': True}).status_code, 422)
        with self.assertRaises(ValueError):
            self.workspace.import_files('empty import', [], new_project=True)
        with self.assertRaises(ValueError):
            self.workspace.knowledge.save_revision('empty legacy', [], {'language': 'python'})
        default = self.finish(self.post('/projects', {}))['result']
        self.assertEqual(self.get('/revisions/' + default['revision_id'])['project_name'], '未命名 Python 项目')


if __name__ == '__main__':
    unittest.main()
