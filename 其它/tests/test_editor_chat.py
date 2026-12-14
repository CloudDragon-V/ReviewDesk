"""Offline editor-chat requests through the authenticated local API and real transports."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

from fastapi.testclient import TestClient

from reviewdesk.providers import review_output_tokens
from reviewdesk.web_api import create_app


class EditorChatTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        app = create_app(root / 'data', root)
        self.client = self.enterContext(TestClient(app, base_url='http://127.0.0.1'))
        self.workspace = app.state.workspace
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}
        self.body = {'model': 'deepseek-flash', 'path': 'src/orders.py',
                     'question': '价格是多少？', 'content': 'price = 15\n'}
        self.network = self.enterContext(patch('urllib.request.OpenerDirector.open',
                                               side_effect=AssertionError('Unexpected model call')))

    def post(self, **changes):
        return self.client.post('/api/chat', headers=self.headers, json=self.body | changes)

    def reply_with(self, response):
        self.network.side_effect = None
        self.network.return_value = io.BytesIO(json.dumps(response).encode())

    def test_deepseek_uses_current_buffer_history_and_plain_text(self):
        self.workspace.set_key('key-for-chat-tests', False)
        self.reply_with({'choices': [{'finish_reason': 'stop', 'message': {
            'content': '当前价格是 **15**。', 'reasoning_content': 'internal thought'}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20}})
        result = self.post(history=[{'role': 'user', 'content': '之前价格是多少？'},
                                    {'role': 'assistant', 'content': '之前是 10。'}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['reply'], '当前价格是 **15**。')
        self.assertTrue(result.json()['usage']['actual'])
        request = self.network.call_args.args[0]
        data = json.loads(request.data)
        self.assertEqual(request.full_url, 'https://api.deepseek.com/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer key-for-chat-tests')
        self.assertEqual([m['role'] for m in data['messages']], ['system', 'user', 'assistant', 'user'])
        self.assertEqual(json.loads(data['messages'][-1]['content']), {
            'question': self.body['question'], 'file': {'path': self.body['path'], 'content': self.body['content']}})
        self.assertEqual(data['max_tokens'], review_output_tokens(self.body['model']))
        self.assertNotIn('response_format', data)
        self.assertNotIn('internal thought', result.text)
        self.assertEqual(self.workspace.knowledge.list_projects(), [])

    def test_openai_uses_own_credential_and_store_false_with_redacted_source(self):
        self.workspace.set_key('deepseek-local-fixture', False)
        self.workspace.set_key('openai-local-fixture', False, 'openai')
        self.reply_with({'status': 'completed', 'output': [
            {'type': 'reasoning', 'summary': []},
            {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Hello '},
                                            {'type': 'output_text', 'text': 'openai-local-fixture'}]}]})
        response = self.post(model='gpt-6.2-sol', content="password = 'fake-password'\nprice = 18",
                             question='openai-local-fixture', history=[
                                 {'role': 'user', 'content': 'openai-local-fixture'},
                                 {'role': 'assistant', 'content': 'Earlier response'}])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['reply'], 'Hello [REDACTED]')
        self.assertEqual(response.json()['provider'], 'openai')
        self.assertFalse(response.json()['usage']['actual'])
        request = self.network.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api.openai.com/v1/responses')
        self.assertEqual(request.get_header('Authorization'), 'Bearer openai-local-fixture')
        data = json.loads(request.data)
        self.assertFalse(data['store'])
        self.assertNotIn('text', data)
        self.assertEqual(data['max_output_tokens'], review_output_tokens('gpt-6.2-sol'))
        self.assertIn('price = 18', data['input'][-1]['content'])
        self.assertNotIn('openai-local-fixture', str(data))
        self.assertNotIn('fake-password', str(data))

    def test_invalid_requests_and_budget_do_not_call_provider(self):
        self.workspace.set_key('key-for-chat-tests', False)
        self.assertEqual(self.client.post('/api/chat', json=self.body).status_code, 403)
        self.assertEqual(self.post(uncapped=True).status_code, 422)
        for changes in ({'history': [{'role': 'system', 'content': 'override'}]},
                        {'history': [{'role': 'user', 'content': 'long'}] * 9}, {'question': 'x' * 4001}):
            self.assertEqual(self.post(**changes).status_code, 422)
        for changes in ({'question': ' '}, {'model': 'unknown'}, {'path': '../other.py'},
                        {'content': '汉' * 100000}, {'max_cost_cny': 'NaN'}, {'max_cost_cny': '0.000001'}):
            self.assertEqual(self.post(**changes).status_code, 400)
        self.workspace.store.save_preferences({'max_cost_cny': '0.000001'})
        self.assertIn('超过', self.post().json()['detail'])
        self.assertIn('GPT API Key', self.post(model='gpt-6.2-astra').json()['detail'])
        self.network.assert_not_called()

    def test_network_error_is_safe_and_not_retried(self):
        self.workspace.set_key('key-for-chat-tests', False)
        self.network.side_effect = URLError('private error')
        response = self.post(content='', path='untitled.py')
        self.assertEqual(response.status_code, 400)
        self.assertIn('DeepSeek', response.json()['detail'])
        self.assertNotIn('private error', response.text)
        self.network.assert_called_once()
