"""Offline API checks for version-specific suggestions, consent, persistence and comparisons."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from reviewdesk.intent_precompile import _program
from reviewdesk.knowledge import KnowledgeStore
from reviewdesk.models import SourceFile
from reviewdesk.web_api import create_app

SOURCE = ('def grade(score):\n    return "优秀" if score >= 90 else "合格"\n'
          'if __name__ == "__main__":\n    print(int(input()) * 2)\n')
CASE = {'mode': 'function', 'path': 'main.py', 'function': 'grade', 'input': '95', 'expected': '优秀'}


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        web = root / 'web'
        web.mkdir()
        (web / 'index.html').write_text('offline', encoding='utf8')
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        network = self.enterContext(patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('offline')))
        self.addCleanup(network.assert_not_called)
        app = create_app(root / 'data', web)
        self.workspace = app.state.workspace
        self.store = self.workspace.knowledge
        self.client = self.enterContext(TestClient(app, base_url='http://127.0.0.1'))
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}
        self.original = self.save()
        self.revision = self.original['revision_id']

    def save(self, source=SOURCE, **options):
        program = _program({'main.py': source})
        program['generation'] = {'requirements': [{'text': '输入95，返回优秀；输入 5，输出 10。',
                                                    'path': 'main.py', 'start_line': 1}]}
        return self.store.save_revision('验收示例', [SourceFile('main.py', source)], program,
                                        new_project=not options, **options)

    def history(self, revision=None):
        response = self.client.get('/api/acceptance/' + (revision or self.revision), headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def post(self, action, status=200, **kwargs):
        response = self.client.post('/api/acceptance/' + action,
                                    json={'revision_id': self.revision, **kwargs}, headers=self.headers)
        self.assertEqual(status, response.status_code, response.text)
        return response.json()

    def execute(self, suite_id, revision):
        job_id = self.post('run', revision_id=revision, suite_id=suite_id, confirmed=True)['job_id']
        for _ in range(1000):
            state = self.workspace.store.get_job(job_id)
            if state['status'] not in ('queued', 'running'):
                self.assertEqual('succeeded', state['status'], state)
                return state['result']
            time.sleep(.01)
        self.fail('Acceptance took too long')

    def test_examples_consent_and_immutable_suites(self):
        data = self.history()
        self.assertEqual([CASE, {'mode': 'stdio', 'function': '', 'path': 'main.py',
                                 'input': '5', 'expected': '10'}], data['suggestions'])
        first = self.post('confirm', cases=data['suggestions'])
        second = self.post('confirm', cases=[{**CASE, 'input': '80'}])
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual([second, first], self.history()['suites'])
        self.post('run', 400, suite_id=first['id'], confirmed=False)
        self.post('run', 422, suite_id=first['id'], confirmed=1)
        self.post('run', 422, suite_id=first['id'])
        self.assertFalse(self.history()['runs'])
        self.assertFalse(self.workspace.store.list_jobs())

    def test_project_boundary_and_input_validation(self):
        suite = self.post('confirm', cases=[CASE])
        other = self.save()['revision_id']
        self.assertEqual([], self.history(other)['suites'])
        self.post('run', 400, revision_id=other, suite_id=suite['id'], confirmed=True)
        self.workspace.set_key('synthetic-sensitive-value', False)
        for invalid in ({'function': 'obj.method'}, {'path': '../main.py'}, {'function': '__builtins__'},
                        {'input': 'synthetic-sensitive-value'}, {'expected': 'password="example-value"'}):
            failure = self.post('confirm', 400, cases=[{**CASE, **invalid}])
            self.assertNotIn('synthetic-sensitive-value', str(failure))
        self.post('confirm', 422, cases=[CASE] * 11)
        self.post('confirm', 422, cases=[{**CASE, 'expected': 'x' * 2001}])
        self.assertEqual([suite], self.history()['suites'])

    def test_upgrade_adds_tables_without_rewriting_revisions(self):
        original = self.store.get_revision(self.revision)
        with self.store._connection(write=True) as db:
            db.execute('DROP TABLE acceptance_runs')
            db.execute('DROP TABLE acceptance_suites')
        reopened = KnowledgeStore(self.store.path)
        self.assertEqual(original, reopened.get_revision(self.revision))
        self.assertEqual([], self.history()['runs'])

    def test_real_runs_compare_only_same_suite_across_revisions(self):
        suite = self.post('confirm', cases=self.history()['suggestions'])
        first = self.execute(suite['id'], self.revision)
        self.assertEqual(2, first['passed'], first)
        self.assertIsNone(first['previous'])
        other = self.post('confirm', cases=[CASE])
        self.assertIsNone(self.execute(other['id'], self.revision)['previous'])
        updated = self.save(SOURCE.replace('>= 90', '>= 99'), project_id=self.original['project_id'],
                            force_new=True, expected_revision_id=self.revision)['revision_id']
        self.post('run', 400, suite_id=suite['id'], confirmed=True)
        second = self.execute(suite['id'], updated)
        self.assertEqual(1, second['passed'])
        self.assertEqual('合格', second['results'][0]['actual'])
        self.assertEqual(self.revision, second['previous']['revision_id'])
        self.assertEqual(suite['id'], second['previous']['suite_id'])
        self.assertEqual(3, len(self.history(updated)['runs']))
        self.workspace.delete_project(self.original['project_id'])
        with self.store._connection() as db:
            self.assertFalse(db.execute('SELECT * FROM acceptance_suites').fetchall())
            self.assertFalse(db.execute('SELECT * FROM acceptance_runs').fetchall())
