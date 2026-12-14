"""Real loopback HTTP tests against a temporary synthetic Ollama service."""

import json
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from reviewdesk import intent_precompile as compiler
from reviewdesk import ollama_client as client
from reviewdesk.api import ApiError
from reviewdesk.web_api import create_app

MODEL = 'qwen2.5-coder:7b'


class LocalModelTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.status = 200
        self.reply = {
            '/api/tags': {'models': [{'name': MODEL, 'model': MODEL}, {'name': 'example:cloud'},
                                    {'name': 'hidden', 'remote_model': 'example'},
                                    {'name': 'hidden2', 'details': {'remote_host': 'invalid'}},
                                    {'name': 'alias', 'model': 'model:cloud'}]},
            '/api/chat': {'done': True, 'model': MODEL, 'prompt_eval_count': 100, 'eval_count': 20,
                          'message': {'content': json.dumps(compiler.demo_response(compiler.DEMO_FILES))}},
            '/api/embed': {'embeddings': [[1, 0], [1, 0], [0, 1]]},
        }
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                owner.requests.append((self.path, self.headers.get('Authorization'), json.loads(data or b'{}')))
                raw = json.dumps(owner.reply.get(self.path, {})).encode()
                self.send_response(owner.status)
                if owner.status == 302:
                    self.send_header('Location', '/redirect')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_POST = do_GET

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def connect(host, port, timeout):
            self.assertEqual(('127.0.0.1', 11434), (host, port))
            self.assertTrue(0 < timeout <= 120)
            return HTTPConnection(host, server.server_port, timeout=timeout)

        self.enterContext(patch('reviewdesk.ollama_client.http.client.HTTPConnection', side_effect=connect))
        for target in ('reviewdesk.api.DeepSeekClient.complete', 'reviewdesk.openai_api.OpenAIClient.complete',
                       'urllib.request.OpenerDirector.open'):
            call = self.enterContext(patch(target, side_effect=AssertionError('No external calls')))
            self.addCleanup(call.assert_not_called)
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        web = root / 'web'
        web.mkdir()
        (web / 'index.html').write_text('offline', encoding='utf8')
        app = create_app(root / 'data', web)
        self.workspace = app.state.workspace
        self.client = self.enterContext(TestClient(app, base_url='http://127.0.0.1'))
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}

    def post(self, route, **body):
        response = self.client.post('/api/' + route, json=body, headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def finish(self, route, status='succeeded', **body):
        job_id = self.post(route, **body)['job_id']
        for _ in range(1000):
            job = self.workspace.store.get_job(job_id)
            if job['status'] not in ('queued', 'running'):
                self.assertEqual(status, job['status'], job)
                return job['result'] if status == 'succeeded' else job
            time.sleep(.01)
        self.fail('Local job timed out')

    def test_no_preview_network_local_receipt_strict_proposal_and_application(self):
        revision = self.finish('generation/demo')['revision_id']
        preview = self.post('generation/preview', mode='ollama', model=MODEL, revision_id=revision)
        self.assertEqual([], self.requests)
        self.assertEqual('ollama', preview['provider'])
        self.assertEqual(0, float(preview['estimated_cost_usd']))
        proposal = self.finish('generation/generate', preview_id=preview['preview_id'])
        self.assertEqual(['/api/tags', '/api/chat'], [r[0] for r in self.requests])
        self.assertTrue(all(r[1] is None for r in self.requests))
        self.assertEqual('json', self.requests[-1][2]['format'])
        self.assertTrue(proposal['usage']['actual'])
        self.assertEqual(100, proposal['usage']['prompt_tokens'])
        self.assertEqual('ollama', proposal['usage']['provider'])
        result = self.finish('generation/apply', revision_id=revision, proposal_id=proposal['proposal_id'])
        audit = self.workspace.get_revision(result['revision_id'])['program']['generation']
        self.assertEqual(MODEL, audit['model'])
        self.assertEqual('ollama', audit['mode'])
        self.assertEqual(proposal['usage'], audit['usage'])
        self.assertEqual(proposal['checks'], audit['checks'])

    def test_reject_cloud_redirect_missing_tag_and_truncated_content(self):
        self.assertEqual({'models': [MODEL]}, client.list_models())
        for name in ('hidden', 'hidden2', 'missing', 'example:cloud', 'a-cloud:latest', '../bad'):
            with self.subTest(name=name), self.assertRaises((ValueError, ApiError)):
                client.complete(name, 'system', 'context', 10)
        self.status = 302
        with self.assertRaises(ApiError):
            client.list_models()
        self.assertEqual({'/api/tags'}, {r[0] for r in self.requests})
        self.status = 200
        self.reply['/api/chat']['done_reason'] = 'length'
        with self.assertRaises(ApiError) as failure:
            client.complete(MODEL, 'system', 'context', 10)
        self.assertTrue(failure.exception.usage.actual)
        self.assertFalse(client.usage(MODEL, {'prompt_eval_count': True, 'eval_count': 1}).actual)

    def test_both_credentials_masked_before_serialization_and_in_proposal_and_receipts(self):
        first = 'synthetic-"quoted\\value'
        second = first + '-longer'
        self.workspace.set_key(first, False, 'deepseek')
        self.workspace.set_key(second, False, 'openai')
        marker = '## 将值改为 2 ##'
        source = f"# {first}\nexample = r'{second}'\n{marker}\n"
        revision = self.finish('import', project_name='本机脱敏', files=[
            {'path': 'main.py', 'content': source}])['revision_id']
        preview = self.post('generation/preview', mode='ollama', model=MODEL, revision_id=revision,
                            plan_note=f'不要使用 {second}')
        self.assertFalse(self.requests)
        self.reply['/api/chat']['message']['content'] = json.dumps({
            'summary': f'示例 {first}', 'edits': [{'path': 'main.py', 'old': marker,
                                               'new': 'value = 2', 'reason': second}]})
        original = client.usage

        def receipt(*args):
            result = original(*args)
            result.note = f'{first} + {second}'
            return result

        with patch.object(client, 'usage', side_effect=receipt):
            proposal = self.finish('generation/generate', preview_id=preview['preview_id'])
        outbound = self.requests[-1][2]['messages'][1]['content']
        self.assertEqual(preview['context_stats']['context_chars'], len(outbound))
        self.assertEqual(2, json.loads(outbound)['files']['main.py'].count('[REDACTED]'))
        self.assertEqual('[REDACTED] + [REDACTED]', proposal['usage']['note'])
        self.assertEqual('示例 [REDACTED]', proposal['summary'])
        self.assertEqual('[REDACTED]', proposal['edits'][0]['reason'])
        for value in (preview, json.loads(outbound), proposal, self.workspace.store.list_jobs()):
            self.assertNotIn('synthetic-', json.dumps(value))
            self.assertNotIn('-longer', json.dumps(value))

    def test_rotating_credentials_invalidates_local_preview_before_any_http_request(self):
        revision = self.finish('generation/demo')['revision_id']
        preview = self.post('generation/preview', mode='ollama', model=MODEL, revision_id=revision)
        self.workspace.set_key('new-local-fixture', False, 'openai')
        rejected = self.client.post('/api/generation/generate', headers=self.headers,
                                    json={'preview_id': preview['preview_id']})
        self.assertEqual(400, rejected.status_code, rejected.text)
        self.assertIn('脱敏配置', rejected.text)
        self.assertEqual([], self.requests)

    def test_model_cannot_apply_outside_project(self):
        revision = self.finish('generation/demo')['revision_id']
        preview = self.post('generation/preview', mode='ollama', model=MODEL, revision_id=revision)
        response = compiler.demo_response(compiler.DEMO_FILES)
        response['edits'][0]['path'] = '../outside.py'
        self.reply['/api/chat']['message']['content'] = json.dumps(response)
        job = self.finish('generation/generate', 'failed', preview_id=preview['preview_id'])
        self.assertEqual('ollama', job['usage']['provider'])
        self.assertEqual('response_received', job['request_status'])
        self.assertEqual(1, len(self.workspace.knowledge.list_projects()))
        self.assertEqual(revision, self.workspace.knowledge.list_projects()[0]['latest_revision_id'])

    def test_bilingual_retrieval_vector_privacy_and_degradation(self):
        source = 'def discount(price):\n    return price * 0.567891\n'
        revision = self.finish('import', project_name='临时检索', files=[
            {'path': 'shop.py', 'content': source}])['revision_id']
        lexical = self.finish('lab/search', revision_id=revision, query='优惠')
        self.assertEqual([], self.requests)
        self.assertEqual('shop.discount', lexical['results'][0]['name'])
        self.assertEqual('local', lexical['mode'])
        vector = self.finish('lab/search', revision_id=revision, query='别的概念', model=MODEL)
        self.assertEqual('embedding', vector['mode'])
        self.assertEqual('shop.discount', vector['results'][0]['name'])
        self.assertNotIn('0.567891', str(self.requests))
        self.assertEqual('/api/embed', self.requests[-1][0])
        self.reply['/api/embed']['embeddings'][0] = [0, 0]
        fallback = self.finish('lab/search', revision_id=revision, query='优惠', model=MODEL)
        self.assertEqual('local', fallback['mode'])
        self.assertTrue(fallback['warnings'])
        self.assertEqual(lexical['results'], fallback['results'])
