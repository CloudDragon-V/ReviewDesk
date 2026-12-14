"""Production review failure boundaries with real SQLite and mocked paid transport."""
import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from reviewdesk.models import Usage
from reviewdesk.workbench import Workbench
from reviewdesk.workbench_store import WorkbenchStore


class DurableSubmissionTests(unittest.TestCase):
    def test_atomic_reservation_across_connections_and_changed_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            stores = [WorkbenchStore(Path(directory)) for _ in range(2)]
            digest = hashlib.sha256(b'fixed input').hexdigest()
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda store: store.reserve_job('review', 'same-request-01', digest), stores))
            self.assertEqual(results[0][0], results[1][0])
            self.assertEqual(sum(created for _, created in results), 1)
            with self.assertRaises(ValueError):
                stores[0].reserve_job('review', 'same-request-01', '0' * 64)
            self.assertEqual(len(stores[0].list_jobs()), 1)

    def test_existing_database_backup_and_interrupted_request_stays_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # A real prior database, without the new v5 tables.
            with closing(sqlite3.connect(root / 'workbench.db')) as connection:
                connection.execute('CREATE TABLE marker(value TEXT)')
                connection.execute("INSERT INTO marker VALUES('old-data')")
                connection.commit()
            store = WorkbenchStore(root)
            job = store.create_job('review')
            store.update_job(job, 'running', 30, 'waiting')
            store.record_usage(job, 'submitted', {'actual': False, 'note': 'unknown'})
            reopened = WorkbenchStore(root)
            reopened.recover_jobs()
            result = reopened.get_job(job)
            self.assertEqual(result['status'], 'interrupted')
            self.assertEqual(result['recovery_action'], 'inspect_request')
            self.assertEqual(result['request_status'], 'submitted')
            backups = list((root / 'backups').glob('*.db'))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as connection:
                self.assertEqual(connection.execute('SELECT value FROM marker').fetchone()[0], 'old-data')


class ReviewV5WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.credential = patch('reviewdesk.storage.CredentialStore.get_key', return_value='')
        self.credential.start()
        self.workspace = Workbench(self.root)
        self.revision = self.wait(self.workspace.import_files('v5 flow', [
            {'path': 'app.py', 'content': 'def run(items=[]):\n    items.append(1)\n    return items\n'}]))['result']['revision_id']
        self.project = self.workspace.get_revision(self.revision)['project_id']
        self.request = {'revision_id': self.revision, 'use_ruff': False}

    def tearDown(self):
        self.workspace.close()
        self.credential.stop()
        self.temp.cleanup()

    def wait(self, identifier, expected='succeeded'):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            job = self.workspace.store.get_job(identifier)
            if job['status'] not in {'queued', 'running'}:
                self.assertEqual(job['status'], expected, job)
                return job
            time.sleep(.01)
        self.fail('Task did not finish')

    def ai_request(self, key='client-request-v5-001'):
        self.workspace.session_key = 'test-only-do-not-store'
        request = self.request | {'use_ai': True, 'client_request_id': key}
        preview = self.workspace.preview_review(request)
        return request | {'preview_id': preview['preview_id']}, preview

    def test_duplicate_submit_survives_consumed_preview_and_restart(self):
        request, _ = self.ai_request()
        usage = Usage(actual=True, prompt_tokens=120, completion_tokens=20)
        with patch('reviewdesk.service.DeepSeekClient.complete', return_value=({'findings': [], 'limitations': []}, usage)) as complete:
            first = self.workspace.generate_review(request)
            second = self.workspace.generate_review(request)
            self.assertEqual(first, second)
            self.wait(first)
            self.assertEqual(complete.call_count, 1)
            with self.assertRaises(ValueError):
                self.workspace.generate_review(request | {'review_dimensions': ['efficiency']})
            self.workspace.close()
            self.workspace = Workbench(self.root)
            self.assertEqual(self.workspace.generate_review(request), first)
            self.assertEqual(complete.call_count, 1)
        self.assertEqual(len(self.workspace.list_reviews(self.revision)), 1)
        for file in self.root.glob('*.db'):
            self.assertNotIn(b'test-only-do-not-store', file.read_bytes())

    def test_report_save_failure_recovers_completed_output_without_model_call(self):
        request, _ = self.ai_request('save-failure-v5-001')
        usage = Usage(actual=True, prompt_tokens=80, completion_tokens=10)
        with patch('reviewdesk.service.DeepSeekClient.complete', return_value=({'findings': [], 'limitations': []}, usage)) as complete:
            with patch.object(self.workspace._review_store(), 'save', side_effect=OSError('disk temporarily unavailable')):
                identifier = self.workspace.generate_review(request)
                failed = self.wait(identifier, 'failed')
            self.assertEqual(failed['recovery_action'], 'save_review')
            self.assertEqual(failed['usage']['prompt_tokens'], 80)
            self.workspace.close()
            self.workspace = Workbench(self.root)
            recovered = self.workspace.recover_review_job(identifier)
            self.assertEqual(recovered['status'], 'succeeded')
            self.assertTrue(recovered['result']['recovered_without_api'])
            self.assertIsNone(self.workspace.store.get_checkpoint(identifier))
            self.assertEqual(complete.call_count, 1)
            self.workspace.recover_review_job(identifier)
        self.assertEqual(len(self.workspace.list_reviews(self.revision)), 1)

    def test_preview_selects_once_and_send_rechecks_without_refetching_sources(self):
        from reviewdesk import service
        with (patch.object(service, 'review_context_evidence', wraps=service.review_context_evidence) as select,
              patch.object(self.workspace, 'get_revision', wraps=self.workspace.get_revision) as read):
            request, preview = self.ai_request('review-single-preview')
            self.assertEqual((read.call_count, select.call_count), (1, 1))
            preview['included_spans'].clear()  # The caller cannot mutate the frozen copy.
            with patch('reviewdesk.service.DeepSeekClient.complete', return_value=({'findings': []}, Usage())) as api:
                job = self.wait(self.workspace.generate_review(request))
            self.assertEqual(api.call_count, 1)
            self.assertEqual(api.call_args.args[1], preview['context'])
            self.assertEqual((read.call_count, select.call_count), (1, 2))
        self.assertIsNone(self.workspace.store.get_checkpoint(job['id']))
        store = self.workspace._review_store()
        with patch.object(store, '_decode', side_effect=AssertionError('full report not needed')):
            row = self.workspace.list_reviews(self.revision)[0]
        self.assertEqual(row['id'], job['result']['review_id'])
        self.assertEqual(row['finding_count'], job['result']['finding_count'])
        self.assertNotIn('report', row)

    def test_project_summary_filters_before_limit_and_avoids_task_details(self):
        store = self.workspace.store
        with store.connect() as db:
            db.executemany("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)", [
                (str(i),'review','succeeded',100,'done',json.dumps({'project_id': 'other'}),None,'2999','2999')
                for i in range(60)])
        with patch.object(store, '_job_details', side_effect=AssertionError('no event queries')):
            self.assertEqual(len(store.job_summaries()), 50)
            jobs = store.project_jobs(self.project, [self.revision])
        self.assertEqual([j['kind'] for j in jobs], ['import'])
        self.assertNotIn('result', jobs[0])

    def test_success_and_checkpoint_cleanup_rollback_together(self):
        store = self.workspace.store
        job = store.create_job('review')
        store.save_checkpoint(job, 'review_result', {'revision_id': self.revision})
        with store.connect() as db:
            db.execute("""CREATE TRIGGER stop_delete BEFORE DELETE ON job_checkpoints
                BEGIN SELECT RAISE(ABORT,'simulated failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.update_job(job, 'succeeded', 100, 'done', {'review_id': 'example'})
        self.assertEqual(store.get_job(job)['status'], 'queued')
        self.assertIsNotNone(store.get_checkpoint(job))

    def test_task_failure_after_report_save_does_not_duplicate_report_on_recovery(self):
        original = self.workspace.store.update_job
        def fail_completion(identifier, status, *args, **kwargs):
            if status == 'succeeded':
                raise OSError('completion record interrupted')
            return original(identifier, status, *args, **kwargs)
        with patch.object(self.workspace.store, 'update_job', side_effect=fail_completion):
            identifier = self.workspace.generate_review(self.request)
            self.wait(identifier, 'failed')
        previous = self.workspace.list_reviews(self.revision)[0]['id']
        result = self.workspace.recover_review_job(identifier)
        self.assertEqual(result['result']['review_id'], previous)
        self.assertEqual(len(self.workspace.list_reviews(self.revision)), 1)

    def test_specification_and_dimension_changes_invalidate_actual_sending(self):
        first = self.workspace.create_specification(self.project, {'text': '返回输入中的所有元素', 'version': '1'})
        second = self.workspace.create_specification(self.project, {'text': '禁止修改输入对象', 'version': '2'})
        self.request.update(specification_id=first['id'])
        request, preview = self.ai_request('specification-v5-001')
        self.assertIn(first['text'], preview['context'])
        with patch('reviewdesk.service.DeepSeekClient.complete') as complete:
            for change in ({'specification_id': second['id']}, {'review_dimensions': ['efficiency']}):
                with self.assertRaises(ValueError):
                    self.workspace.generate_review(request | change)
            complete.assert_not_called()
        self.assertIn(preview['preview_id'], self.workspace.previews)

    def test_cross_project_spec_reference_and_invalid_dimensions_are_rejected(self):
        other_revision = self.wait(self.workspace.import_files('other', [
            {'path': 'other.py', 'content': 'x=1\n'}], new_project=True))['result']['revision_id']
        other_project = self.workspace.get_revision(other_revision)['project_id']
        other_spec = self.workspace.create_specification(other_project, {'text': '仅供另一项目使用'})
        with self.assertRaises(ValueError):
            self.workspace.preview_review(self.request | {'specification_id': other_spec['id']})
        for dimensions in ([], ['robustness', 'robustness'], ['speed'], 'efficiency'):
            with self.assertRaises(ValueError):
                self.workspace.generate_review(self.request | {'review_dimensions': dimensions})


if __name__ == '__main__':
    unittest.main()
