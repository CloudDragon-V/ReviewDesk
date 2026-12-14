"""Project-scoped, opt-in generation memory, tested with a temporary offline service."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk.knowledge import KnowledgeStore
from reviewdesk.project_memory import prompt_memory, record_applied
from reviewdesk.web_api import create_app


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        frontend = root / 'web'
        frontend.mkdir()
        (frontend / 'index.html').write_text('offline', encoding='utf-8')
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        for target in ('reviewdesk.api.DeepSeekClient._request', 'reviewdesk.openai_api.OpenAIClient._request'):
            mock = self.enterContext(patch(target, side_effect=AssertionError('Offline test')))
            self.addCleanup(mock.assert_not_called)
        app = create_app(root / 'data', frontend)
        self.workspace = app.state.workspace
        self.store = self.workspace.knowledge
        self.client = self.enterContext(TestClient(app, base_url='http://127.0.0.1'))
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}
        self.demo = self.finish('demo')
        self.revision = self.demo['revision_id']

    def post(self, route, status=200, **body):
        response = self.client.post('/api/generation/' + route, json=body, headers=self.headers)
        self.assertEqual(status, response.status_code, response.text)
        return response.json()

    def finish(self, route, expected='succeeded', **body):
        job_id = self.post(route, **body)['job_id']
        for _ in range(1000):
            state = self.workspace.store.get_job(job_id)
            if state['status'] not in ('queued', 'running'):
                self.assertEqual(expected, state['status'], state)
                return state.get('result')
            time.sleep(.01)
        self.fail('Offline generation timed out')

    def read(self, revision=None):
        response = self.client.get('/api/generation/memory/' + (revision or self.revision), headers=self.headers)
        self.assertEqual(200, response.status_code)
        return response.json()

    def save(self, status=200, **changes):
        body = {'revision_id': self.revision, 'requirements': '按风险展示', 'conventions': '只用标准库',
                'enabled': False, 'version': 0, **changes}
        return self.post('memory', status, **body)

    def test_revision_project_isolation_persistence_and_optimistic_lock(self):
        other = self.finish('demo')['revision_id']
        self.assertEqual({'revision_id': self.revision, 'version': 0, 'enabled': False,
                          'requirements': '', 'conventions': '', 'history': []}, self.read())
        saved = self.save()
        self.assertEqual(1, saved['version'])
        self.workspace.knowledge = KnowledgeStore(self.store.path)
        self.assertEqual(saved, self.read())
        self.assertEqual('', self.read(other)['requirements'])
        self.assertIn('重新读取', self.save(400, enabled=True)['detail'])
        self.assertEqual(saved, self.read())
        self.assertEqual('', prompt_memory(self.workspace, self.revision))
        cleared = self.save(version=1, requirements='', conventions='')
        self.assertEqual(2, cleared['version'])
        self.assertEqual('', self.read()['conventions'])
        self.save(400, version=1)

    def test_existing_v2_knowledge_opens_without_rewriting_old_snapshots(self):
        before = self.store.get_revision(self.revision)
        # Recreate the schema prior to the two additive memory tables in this temporary fixture.
        with self.store._connection(write=True) as db:
            db.execute('DROP TABLE applied_requirements')
            db.execute('DROP TABLE project_memory')
            self.assertEqual(2, db.execute('PRAGMA user_version').fetchone()[0])
        self.workspace.knowledge = KnowledgeStore(self.store.path)
        self.assertEqual([], self.read()['history'])
        self.assertEqual('', prompt_memory(self.workspace, self.revision))
        self.save(enabled=True)
        self.assertEqual(before, self.store.get_revision(self.revision))

    def test_opt_in_redaction_and_preview_invalidation_before_use(self):
        secret = 'synthetic-credential-placeholder'
        self.workspace.session_key = secret
        value = self.save(requirements='演示仅本地 ' + secret, conventions='password="synthetic-value"')
        self.assertNotIn(secret, str(value))
        self.assertNotIn('synthetic-value', str(self.read()))
        self.assertNotIn('演示仅本地', self.post('preview', revision_id=self.revision)['memory'])
        self.save(version=1, enabled=True, requirements='演示仅本地 ' + secret)
        preview = self.post('preview', revision_id=self.revision, include_paths=['models.py'], plan_note='补充边界条件')
        payload = self.workspace.previews[preview['preview_id']]['prepared']['request_json']
        self.assertNotIn(secret, payload)
        for text in ('演示仅本地', '只用标准库', '补充边界条件'):
            self.assertIn(text, preview['memory'])
            self.assertIn(text, payload)
        self.assertNotIn('补充边界条件', str(self.read()))
        self.save(version=2, enabled=False)
        self.post('generate', 400, preview_id=preview['preview_id'])

    def test_history_published_only_with_successful_apply_and_removed_on_delete(self):
        def propose():
            preview = self.post('preview', revision_id=self.revision, mode='demo')
            return self.finish('generate', preview_id=preview['preview_id'])['proposal_id']

        proposal = propose()
        self.assertEqual([], self.read()['history'])

        def fail_after_record(*args):
            record_applied(*args)
            raise ValueError('injected write failure')

        with patch('reviewdesk.knowledge.record_applied', side_effect=fail_after_record):
            self.finish('apply', 'failed', revision_id=self.revision, proposal_id=proposal)
        self.assertEqual([], self.read()['history'])
        self.assertEqual(1, len(self.store.list_revisions(self.demo['project_id'])))
        applied = self.finish('apply', revision_id=self.revision, proposal_id=propose())
        latest = applied['revision_id']
        item, = self.read(latest)['history']
        self.assertEqual(latest, item['revision_id'])
        self.assertEqual(set(applied['changed_paths']), set(item['paths']))
        self.assertIn('风险级别筛选', item['text'])
        self.assertEqual('', prompt_memory(self.workspace, latest))
        self.save(400)
        self.save(revision_id=latest, enabled=True)
        self.assertIn('风险级别筛选', prompt_memory(self.workspace, latest))
        self.assertEqual([], self.read(self.finish('demo')['revision_id'])['history'])
        self.store.delete_project(self.demo['project_id'])
        with self.store._connection() as db:
            for table in ('project_memory', 'applied_requirements'):
                self.assertEqual(0, db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0])

    def test_only_three_bounded_history_entries_sent_without_paths(self):
        self.save(enabled=True, requirements='', conventions='')
        audit = {'requirements': [{'text': f'第{i}条' + '甲' * 800} for i in range(28)],
                 'changed_paths': ['private.py']}
        with self.store._connection(write=True) as db:
            record_applied(db, self.demo['project_id'], self.revision, '2026-01-01T00:00:00+00:00', audit)
        self.assertEqual(20, len(self.read()['history']))
        prompt = prompt_memory(self.workspace, self.revision)
        self.assertIn('第2条', prompt)
        self.assertNotIn('第3条', prompt)
        self.assertNotIn('private.py', prompt)
        self.assertLess(len(prompt), 1250)

    def test_validation_no_unknown_fields_or_implicit_opt_in(self):
        for changes in ({'version': False}, {'enabled': 'true'}, {'version': -1}, {'requirements': '文' * 2001},
                        {'conventions': 'c' * 2001}, {'history': []}):
            self.save(422, **changes)
        self.save(400, requirements='bad\x00')
        self.post('preview', 422, revision_id=self.revision, plan_note='x' * 1001)
        self.post('preview', 422, revision_id=self.revision, include_paths=[False])
        self.assertEqual(0, self.read()['version'])
        self.assertEqual(403, self.client.get('/api/generation/memory/' + self.revision).status_code)
