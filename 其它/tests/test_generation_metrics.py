"""Offline telemetry tests spanning proposals, failed calls and immutable revisions."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from reviewdesk.api import ApiError
from reviewdesk import generation_metrics as metrics, generation_workflow as generation
from reviewdesk.knowledge import KnowledgeStore
from reviewdesk.models import Usage
from reviewdesk.workbench import Workbench


SOURCE = '## 按评分返回等级 ##\n'
USAGE = Usage(model='deepseek-flash', actual=True, prompt_tokens=17, completion_tokens=8,
              estimated_cost_usd='0.0004', note='synthetic-receipt-details')


def response(code):
    return ({'summary': 'synthetic-summary', 'edits': [
        {'path': 'grade.py', 'old': SOURCE, 'new': code, 'reason': 'synthetic-reason'}]}, USAGE)


class GenerationMetricsTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix='reviewdesk-metrics-'))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        for target in ('reviewdesk.api.DeepSeekClient._request', 'reviewdesk.openai_api.OpenAIClient._request'):
            blocked = self.enterContext(patch(target, side_effect=AssertionError('Offline test')))
            self.addCleanup(blocked.assert_not_called)
        self.work = Workbench(Path(folder))
        self.addCleanup(self.work.close)
        self.work.session_key = 'synthetic-test-credential'
        self.initial = self.project()
        self.revision = self.initial['revision_id']

    def finish(self, job, expected='succeeded'):
        for _ in range(1000):
            state = self.work.store.get_job(job)
            if state['status'] not in ('running', 'queued'):
                self.assertEqual(expected, state['status'], state)
                return state['result']
            time.sleep(.01)
        self.fail('Temporary job timed out')

    def project(self):
        return self.finish(self.work.import_files('离线评价', [{'path': 'grade.py', 'content': SOURCE}],
                                                  new_project=True))

    def generate(self, answer, status='failed', complete=True):
        preview = generation.preview_generation(self.work, revision_id=self.revision, plan_note='private-plan-note')
        checks = {'complete': complete, 'new': [], 'existing': [], 'resolved': [], 'warnings': []}
        with patch.object(generation.DeepSeekClient, 'complete', side_effect=[answer]) as call, \
                patch.object(generation, 'compare_checks', return_value=checks):
            job = generation.start_generation(self.work, preview['preview_id'])
            result = self.finish(job, status)
            call.assert_called_once()
            return job, result

    def report(self, revision=None):
        return metrics.evaluation(self.work, revision or self.revision)

    def test_validation_and_compile_failures_do_not_lose_receipts_or_leak_source(self):
        self.generate(({'summary': 'synthetic-summary', 'edits': []}, USAGE))
        self.generate(response('def broken(:\n'))
        bad_syntax, rejected = self.report()['attempts']
        self.assertEqual('compile', bad_syntax['stage'])
        self.assertIs(False, bad_syntax['compiled'])
        self.assertEqual('validation', rejected['stage'])
        self.assertIsNone(rejected['compiled'])
        self.assertEqual(rejected['task'], bad_syntax['task'])
        for item in (bad_syntax, rejected):
            self.assertEqual((17, 8, '0.0004'), (item['input'], item['output'], item['cost_usd']))
            self.assertIsNone(item['new'])
            self.assertNotIn('version', item)
        with self.work.knowledge._connection() as db:
            saved = str([row[0] for row in db.execute('SELECT data_json FROM generation_attempts')])
        for text in ('synthetic', 'broken', 'private-plan-note', '按评分', 'grade.py'):
            self.assertNotIn(text, saved)

    def test_request_error_distinguishes_missing_receipt_from_actual_usage(self):
        self.generate(ApiError('connection', 'private-exception-text'))
        self.generate(ApiError('format', 'private-exception-text', USAGE))
        known, absent = self.report()['attempts']
        self.assertEqual(17, known['input'])
        self.assertEqual('request', absent['stage'])
        self.assertTrue(all(absent[key] is None for key in ('input', 'output', 'cost_usd', 'compiled', 'new')))
        self.assertNotIn('private-exception-text', str(self.report()))

    def test_only_applied_attempt_gets_revision_and_last_comparable_test_run(self):
        self.generate(response('result = 0\n'), 'succeeded', complete=False)
        job, proposal = self.generate(response('result = 1\n'), 'succeeded')
        self.assertTrue(all('version' not in item for item in self.report()['attempts']))
        applied = self.finish(generation.apply_generation(self.work, proposal['proposal_id'], self.revision))
        latest = applied['revision_id']
        audit = self.work.knowledge.get_revision(latest)['program']['generation']
        self.assertEqual(job, audit['attempt_id'])
        with self.work.knowledge._connection(write=True) as db:
            for suite in ('one', 'two'):
                db.execute('INSERT INTO acceptance_suites VALUES (?,?,?,?)', (suite, self.revision, '2026', '[]'))
            for i, (suite, rev, values) in enumerate([
                    ('one', self.revision, [True, False]), ('two', latest, [True, True]), ('one', latest, [False, True])]):
                data = json.dumps([{'passed': v, 'actual': 'private-output'} for v in values])
                db.execute('INSERT INTO acceptance_runs VALUES (?,?,?,?,?)', (str(i), rev, suite, str(i), data))
        connection = self.work.knowledge._connection

        @contextmanager
        def no_snapshots():
            with connection() as db:
                db.set_authorizer(lambda op, table, column, *_: sqlite3.SQLITE_DENY if
                                  op == sqlite3.SQLITE_READ and (table == 'source_files' or column == 'program_json')
                                  else sqlite3.SQLITE_OK)
                yield db

        with patch.object(self.work.knowledge, '_connection', no_snapshots):
            first, second = self.report(latest)['attempts']
        self.assertEqual((latest, 1, True, 0), (first['version'], first['files'], first['compiled'], first['new']))
        self.assertEqual({'suite': 'one', 'total': 2, 'passed': 1, 'fixed': 1, 'regressed': 1}, first['tests'])
        self.assertNotIn('private-output', str(first))
        self.assertNotIn('version', second)
        self.assertIsNone(second['new'])
        self.assertEqual([], self.report(self.project()['revision_id'])['attempts'])

    def test_upgrade_and_failed_telemetry_leave_code_generation_usable(self):
        store = self.work.knowledge
        with store._connection(write=True) as db:
            db.execute('DROP TABLE generation_attempts')
        with self.assertLogs(level='WARNING'):
            _, proposal = self.generate(response('result = 1\n'), 'succeeded')
        self.assertIn('指标', str(proposal['warnings']))
        self.work.knowledge = KnowledgeStore(store.path)
        self.assertEqual([], self.report()['attempts'])
        applied = self.finish(generation.apply_generation(self.work, proposal['proposal_id'], self.revision))
        self.assertEqual('result = 1\n', store.get_revision(applied['revision_id'])['sources'][0]['content'])
        self.assertEqual(SOURCE, store.get_revision(self.revision)['sources'][0]['content'])
        report = self.report()
        self.assertEqual([], report['attempts'])
        historical, = report['historical']
        self.assertEqual(applied['revision_id'], historical['version'])
        self.assertEqual(1, historical['files'])
        self.assertIn('按评分', str(historical['requirements']))

    def test_applied_revision_before_attempt_tracking_is_not_a_new_success(self):
        _, proposal = self.generate(response('result = 1\n'), 'succeeded')
        # Simulate the original revision audit before attempt IDs were added.
        self.work.previews[proposal['proposal_id']]['audit'].pop('attempt_id')
        with self.work.knowledge._connection(write=True) as db:
            db.execute('DELETE FROM generation_attempts')
        applied = self.finish(generation.apply_generation(self.work, proposal['proposal_id'], self.revision))
        report = self.report()
        self.assertEqual([], report['attempts'])
        self.assertEqual([applied['revision_id']], [item['version'] for item in report['historical']])

    def test_window_is_bounded_and_deletion_cascades(self):
        with self.work.knowledge._connection(write=True) as db:
            rows = [(str(i), self.revision, f'{i:05}', '{}') for i in range(metrics.WINDOW + 2)]
            db.executemany('INSERT INTO generation_attempts VALUES (?,?,?,?)', rows)
        report = self.report()
        self.assertEqual(metrics.WINDOW, len(report['attempts']))
        self.assertEqual(rows[-1][2], report['attempts'][0]['time'])
        self.work.knowledge.delete_project(self.initial['project_id'])
        with self.work.knowledge._connection() as db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM generation_attempts').fetchone()[0])
        with self.assertRaises(ValueError):
            self.report()
