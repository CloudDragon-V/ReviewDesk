"""GPT review routing and credential isolation against real local HTTP/SQLite."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk.api import ApiError
from reviewdesk.providers import usage_for_model, review_output_tokens
from reviewdesk.quality_dimensions import normalize_review_dimensions, task_prompt
from reviewdesk.service import SYSTEM_PROMPT
from reviewdesk.storage import result_from_dict
from reviewdesk.web_api import create_app


class GptReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.frontend = self.root / 'web'
        self.frontend.mkdir()
        (self.frontend / 'index.html').write_text('<html>ReviewDesk</html>', encoding='utf-8')
        self.stored_keys = {}

        def get_key(credential):
            return self.stored_keys.get(credential.target, '')

        def set_key(credential, value):
            self.stored_keys[credential.target] = value.strip()

        def delete_key(credential):
            self.stored_keys.pop(credential.target, None)

        self.patches = [
            patch('reviewdesk.storage.CredentialStore.get_key', get_key),
            patch('reviewdesk.storage.CredentialStore.set_key', set_key),
            patch('reviewdesk.storage.CredentialStore.delete_key', delete_key),
        ]
        for patcher in self.patches:
            patcher.start()
        self.app = create_app(self.root / 'data', self.frontend)
        self.client = TestClient(self.app, base_url='http://127.0.0.1')
        self.client.__enter__()
        self.workspace = self.app.state.workspace
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        for patcher in reversed(self.patches):
            patcher.stop()
        self.temp.cleanup()

    def post(self, path, body):
        return self.client.post('/api' + path, json=body, headers=self.headers)

    def get(self, path):
        return self.client.get('/api' + path, headers=self.headers)

    def finish(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        identifier = response.json()['job_id']
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.workspace.store.get_job(identifier)
            if job['status'] not in {'queued', 'running'}:
                self.assertEqual(job['status'], 'succeeded', job)
                return job
            time.sleep(.01)
        self.fail('Review task timed out')

    def review_request(self, model='gpt-5.4-mini'):
        imported = self.finish(self.post('/import', {'project_name': 'GPT test', 'files': [
            {'path': 'app.py', 'content': 'def run(text):\n    return eval(text)\n'}]}))
        return {'revision_id': imported['result']['revision_id'], 'model': model,
                'max_cost_cny': '5.00', 'use_ruff': False, 'use_ai': True}

    def configure_keys(self):
        self.assertEqual(self.post('/settings/key', {'key': 'ds-test-key', 'remember': False}).status_code, 200)
        self.assertEqual(self.post('/settings/key', {'key': 'gpt-test-key', 'remember': False,
                                                   'provider': 'openai'}).status_code, 200)

    def test_credentials_are_independent_and_bootstrap_never_returns_keys(self):
        for provider, key in [('deepseek', 'ds-test-key'), ('openai', 'gpt-test-key')]:
            self.assertEqual(self.post('/settings/key', {'key': key, 'remember': True,
                                                        'provider': provider}).status_code, 200)
        self.assertEqual(self.stored_keys, {'ReviewDesk/DeepSeek': 'ds-test-key', 'ReviewDesk/OpenAI': 'gpt-test-key'})
        # Force retrieval from the saved provider-specific Windows targets.
        self.workspace.session_key = self.workspace.openai_session_key = ''
        self.assertEqual(self.workspace.key(), 'ds-test-key')
        self.assertEqual(self.workspace.key('openai'), 'gpt-test-key')
        bootstrap = self.client.get('/api/bootstrap')
        self.assertEqual(bootstrap.json()['keys'], {'deepseek': True, 'openai': True})
        self.assertTrue(bootstrap.json()['has_key'])
        self.assertTrue(all(item.startswith('deepseek') for item in bootstrap.json()['models']))
        gpt_ids = [item['id'] for item in bootstrap.json()['review_models'] if item['provider'] == 'openai']
        self.assertEqual(gpt_ids[0], 'gpt-6.2-sol')
        self.assertTrue({'gpt-6.2-astra', 'gpt-6.1-sol', 'gpt-6-astra', 'gpt-5.4-mini', 'gpt-5.4'} <= set(gpt_ids))
        self.assertNotIn('test-key', bootstrap.text)
        self.assertEqual(self.client.delete('/api/settings/key?provider=openai', headers=self.headers).status_code, 200)
        self.assertEqual(self.workspace.key('openai'), '')
        self.assertEqual(self.workspace.key(), 'ds-test-key')
        self.assertEqual(self.client.delete('/api/settings/key', headers=self.headers).status_code, 200)
        self.assertEqual(self.workspace.key(), '')
        for file in (self.root / 'data').glob('*.db'):
            self.assertNotIn(b'test-key', file.read_bytes())

    def test_session_keys_and_connection_checks_use_selected_provider(self):
        self.configure_keys()
        self.assertEqual(self.stored_keys, {})
        with patch('reviewdesk.openai_api.OpenAIClient') as gpt, patch('reviewdesk.api.DeepSeekClient') as ds:
            gpt.return_value.check_connection.return_value = {'data': [{'id': 'gpt-5.4-mini'}]}
            result = self.post('/settings/check-key', {'provider': 'openai'})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIn('OpenAI', result.json()['message'])
            gpt.assert_called_once_with('gpt-test-key', timeout=15)
            gpt.return_value.complete.assert_not_called()
            ds.assert_not_called()
            ds.return_value.check_connection.return_value = {'is_available': True}
            self.assertEqual(self.post('/settings/check-key', {}).status_code, 200)
            ds.assert_called_once_with('ds-test-key', timeout=15)

    def test_key_input_validation_does_not_echo_secrets(self):
        for body in ({'provider': 'other', 'key': 'secret-should-not-return'},
                     {'provider': 'openai', 'key': 'secret-should-not-return', 'unexpected': True}):
            response = self.post('/settings/key', body)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn('secret-should-not-return', response.text)
        self.assertEqual(self.client.delete('/api/settings/key?provider=other', headers=self.headers).status_code, 422)

    def test_gpt_report_uses_only_openai_key_and_keeps_usage_and_model(self):
        self.configure_keys()
        request = self.review_request()
        preview = self.post('/review/preview', request)
        self.assertEqual(preview.status_code, 200, preview.text)
        data = preview.json()
        self.assertEqual(data['provider'], 'openai')
        self.assertEqual(data['budget_usd_to_cny'], '7.20')
        usage = usage_for_model('gpt-5.4-mini', actual=True, prompt_tokens=100, completion_tokens=60)
        payload = {'findings': [{'path': 'app.py', 'start_line': 2, 'end_line': 2,
                   'category': 'correctness', 'severity': 'high', 'confidence': .9,
                   'title': '执行外部输入', 'evidence': 'eval(text)', 'recommendation': '限制输入格式。'}]}
        with patch('reviewdesk.service.OpenAIClient') as gpt, patch('reviewdesk.service.DeepSeekClient') as ds:
            gpt.return_value.complete.return_value = payload, usage
            job = self.finish(self.post('/review', request | {'preview_id': data['preview_id']}))
            gpt.assert_called_once_with('gpt-test-key')
            ds.assert_not_called()
            args = gpt.return_value.complete.call_args.args
            self.assertEqual(args[1], data['context'])
            self.assertEqual(args[2:], ('gpt-5.4-mini', data['max_output_tokens']))
        report_id = job['result']['review_id']
        report = self.workspace.get_review(report_id)['report']
        self.assertEqual(report['mode'], 'hybrid')
        self.assertEqual(report['usage']['model'], 'gpt-5.4-mini')
        self.assertEqual(report['usage']['provider'], 'openai')
        self.assertEqual(report['usage']['prompt_tokens'], 100)
        self.assertEqual(job['usage']['provider'], 'openai')
        self.assertEqual(result_from_dict(report).usage.model, 'gpt-5.4-mini')
        self.assertIn('gpt-5.4-mini', self.workspace.review_download(report_id))

    def test_preview_model_change_requires_new_confirmation_and_never_falls_back_to_ds_key(self):
        self.post('/settings/key', {'key': 'ds-test-key', 'remember': False})
        request = self.review_request()
        preview = self.post('/review/preview', request).json()
        response = self.post('/review', request | {'preview_id': preview['preview_id']})
        self.assertEqual(response.status_code, 400)
        self.assertIn('GPT', response.json()['detail'])
        self.post('/settings/key', {'key': 'gpt-test-key', 'remember': False, 'provider': 'openai'})
        with patch('reviewdesk.service.OpenAIClient') as gpt, patch('reviewdesk.service.DeepSeekClient') as ds:
            for model in ('gpt-5.4', 'gpt-6.1-sol', 'deepseek-flash'):
                response = self.post('/review', request | {'preview_id': preview['preview_id'], 'model': model})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn('重新预览', response.json()['detail'])
            gpt.assert_not_called()
            ds.assert_not_called()

    def test_frontier_model_preview_and_call_share_output_budget(self):
        self.configure_keys()
        request = self.review_request('gpt-6.1-sol')
        preview = self.post('/review/preview', request)
        self.assertEqual(preview.status_code, 200, preview.text)
        data = preview.json()
        self.assertEqual(data['max_output_tokens'], 8192)
        self.assertEqual(data['max_output_tokens'], review_output_tokens(request['model']))
        with patch('reviewdesk.service.OpenAIClient.complete', return_value=(
                {'findings': []}, usage_for_model(request['model'], actual=True))) as complete:
            self.finish(self.post('/review', request | {'preview_id': data['preview_id']}))
            self.assertEqual(complete.call_args.args[-1], 8192)

    def test_gpt62_reviews_send_previewed_model_and_record_its_priced_usage(self):
        self.configure_keys()
        request = self.review_request()
        response = {
            'status': 'completed',
            'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': '{"findings":[]}'}]}],
            'usage': {'input_tokens': 1000, 'output_tokens': 500,
                      'input_tokens_details': {'cached_tokens': 200, 'cache_write_tokens': 100}},
        }
        # 700 input, 200 cache hits, 100 cache writes and 500 output tokens.
        for model, usd in (('gpt-6.2-sol', '0.00667000'), ('gpt-6.2-astra', '0.02668000')):
            with self.subTest(model=model):
                request['model'] = model
                preview = self.post('/review/preview', request)
                self.assertEqual(preview.status_code, 200, preview.text)
                data = preview.json()
                self.assertEqual(data['model'], model)
                self.assertEqual(data['provider'], 'openai')
                self.assertEqual(data['max_output_tokens'], 8192)
                with patch('reviewdesk.openai_api.OpenAIClient._request', return_value=response) as transport:
                    job = self.finish(self.post('/review', request | {'preview_id': data['preview_id']}))
                transport.assert_called_once()
                path, payload = transport.call_args.args
                self.assertEqual(path, '/responses')
                self.assertEqual(payload['model'], model)
                instructions = SYSTEM_PROMPT + task_prompt(normalize_review_dimensions(None))
                self.assertEqual(payload['input'], [
                    {'role': 'developer', 'content': instructions},
                    {'role': 'user', 'content': data['context']},
                ])
                self.assertNotIn('instructions', payload)
                self.assertEqual(payload['max_output_tokens'], data['max_output_tokens'])
                self.assertEqual(payload['reasoning'], {'effort': 'medium'})
                report = self.get('/reviews/' + job['result']['review_id']).json()['report']
                self.assertEqual(report['mode'], 'hybrid')
                self.assertEqual(report['usage']['model'], model)
                self.assertEqual(report['usage']['estimated_cost_usd'], usd)

    def test_openai_failure_keeps_local_findings_with_openai_usage_metadata(self):
        self.configure_keys()
        request = self.review_request()
        data = self.post('/review/preview', request).json()
        with patch('reviewdesk.service.OpenAIClient.complete', side_effect=ApiError('timeout', 'OpenAI 请求超时。')):
            job = self.finish(self.post('/review', request | {'preview_id': data['preview_id']}))
        report = self.workspace.get_review(job['result']['review_id'])['report']
        self.assertEqual(report['mode'], 'partial')
        self.assertTrue(report['findings'])
        self.assertEqual(report['usage']['provider'], 'openai')
        self.assertEqual(report['usage']['model'], 'gpt-5.4-mini')
        self.assertEqual(job['request_status'], 'outcome_unknown')
        self.assertTrue(any('GPT 审查失败' in item for item in report['limitations']))

    def test_legacy_model_preference_remains_selected_for_review(self):
        self.workspace.store.save_preferences({'model': 'deepseek-v4-pro'})
        saved = self.get('/settings/preferences').json()
        self.assertEqual(saved['model'], 'deepseek-v4-pro')
        self.assertEqual(saved['review_model'], 'deepseek-v4-pro')
        self.assertEqual(saved['openai_max_cost_cny'], '5.00')

    def test_preferences_keep_separate_models_and_caps(self):
        legacy = self.post('/settings/preferences', {'model': 'deepseek-v4-pro', 'max_cost_cny': '0.30'})
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertEqual(legacy.json()['review_model'], 'deepseek-flash')
        self.assertEqual(legacy.json()['openai_max_cost_cny'], '5.00')
        for model in ('gpt-6.1-sol', 'gpt-6.2-sol', 'gpt-6.2-astra'):
            changed = legacy.json() | {'review_model': model, 'openai_max_cost_cny': '2.00'}
            self.assertEqual(self.post('/settings/preferences', changed).json(), changed)
            self.assertEqual(self.get('/settings/preferences').json(), changed)
        for field in ('review_model', 'model'):
            self.assertEqual(self.post('/settings/preferences', changed | {field: 'unknown'}).status_code, 400)
        self.assertEqual(self.post('/settings/preferences', changed | {'model': 'gpt-5.4'}).status_code, 400)
        for value in ('NaN', '0', '101'):
            self.assertEqual(self.post('/settings/preferences', changed | {'openai_max_cost_cny': value}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
