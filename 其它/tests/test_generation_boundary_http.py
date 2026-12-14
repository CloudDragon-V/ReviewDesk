"""GEN086–GEN100: generation HTTP boundary tests against the real ASGI app."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from reviewdesk.analysis import MAX_FILES
from reviewdesk.web_api import create_app


class GenerationHttpBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='generation-http-boundary-')))
        frontend = self.root / 'web'
        frontend.mkdir()
        (frontend / 'index.html').write_text('<html>Offline test</html>', encoding='utf-8')
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.network = self.enterContext(patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('Network forbidden in boundary suite')))
        self.app = create_app(self.root / 'data', frontend)
        self.client = self.enterContext(TestClient(self.app, base_url='http://127.0.0.1'))
        self.workspace = self.app.state.workspace
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}
        job = self.post('/import', {'project_name': 'HTTP边界', 'files': [{'path': 'main.py', 'content': '## 返回整数一 ##\n'}]}).json()['job_id']
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = self.workspace.store.get_job(job)
            if state['status'] not in {'queued', 'running'}:
                self.assertEqual('succeeded', state['status'], state)
                self.revision = state['result']['revision_id']
                break
            time.sleep(.01)
        else:
            self.fail('Import timed out')
        self.addCleanup(self.network.assert_not_called)

    def post(self, route, body, **kwargs):
        return self.client.post('/api' + route, json=body, headers=kwargs.pop('headers', self.headers), **kwargs)

    def preview_body(self, **overrides):
        return {'revision_id': self.revision, 'mode': 'ai', 'model': 'deepseek-flash', 'max_cost_usd': '10', **overrides}

    def inventory(self):
        return (self.client.get('/api/projects', headers=self.headers).json(),
                sorted(job['id'] for job in self.client.get('/api/jobs', headers=self.headers).json()['jobs']),
                len(self.workspace.previews))

    def rejected(self, body, status=422):
        before = self.inventory()
        response = self.post('/generation/preview', body)
        self.assertEqual(status, response.status_code, response.text)
        self.assertEqual(before, self.inventory(), '拒绝请求不应创建任务、预览或版本')
        return response

    def test_GEN086_missing_session_header(self):
        """无会话凭证：提交有效生成预览；应返回403且不创建预览或任务。"""
        before = self.inventory()
        response = self.post('/generation/preview', self.preview_body(), headers={})
        self.assertEqual(403, response.status_code)
        self.assertEqual(before, self.inventory())

    def test_GEN087_wrong_session_cannot_consume_preview(self):
        """错误会话令牌：发送已有预览；应返回403且有效预览仍保留。"""
        preview = self.post('/generation/preview', self.preview_body()).json()['preview_id']
        before = self.inventory()
        response = self.post('/generation/generate', {'preview_id': preview}, headers={'X-ReviewDesk-Token': 'invalid-session'})
        self.assertEqual(403, response.status_code)
        self.assertIn(preview, self.workspace.previews)
        self.assertEqual(before, self.inventory())

    def test_GEN088_cross_origin_cannot_submit(self):
        """跨来源请求：携带有效会话提交生成；应返回403且不消耗已登记预览。"""
        preview = self.post('/generation/preview', self.preview_body()).json()['preview_id']
        before = self.inventory()
        response = self.post('/generation/generate', {'preview_id': preview}, headers={**self.headers, 'Origin': 'https://untrusted.invalid'})
        self.assertEqual(403, response.status_code)
        self.assertIn(preview, self.workspace.previews)
        self.assertEqual(before, self.inventory())

    def test_GEN089_non_json_body(self):
        """错误媒体类型：以文本提交生成预览；应返回415且状态不变。"""
        before = self.inventory()
        response = self.client.post('/api/generation/preview', content='{}', headers={**self.headers, 'Content-Type': 'text/plain'})
        self.assertEqual(415, response.status_code)
        self.assertEqual(before, self.inventory())

    def test_GEN090_malformed_json(self):
        """截断JSON：提交未闭合对象；应返回422且不得把内容回显为异常堆栈。"""
        before = self.inventory()
        response = self.client.post('/api/generation/preview', content='{"private_source":"synthetic-confidential"', headers={**self.headers, 'Content-Type': 'application/json'})
        self.assertEqual(422, response.status_code)
        self.assertNotIn('synthetic-confidential', response.text)
        self.assertEqual(before, self.inventory())

    def test_GEN091_unknown_field_no_echo(self):
        """额外字段：在预览请求夹带无关私密文本；应拒绝且不回显字段值。"""
        response = self.rejected(self.preview_body(unexpected='synthetic-confidential-source'))
        self.assertNotIn('synthetic-confidential-source', response.text)
        self.rejected(self.preview_body(uncapped=True))

    def test_GEN092_boolean_budget_is_not_integer(self):
        """布尔预算：budget=true不应被当成整数；HTTP层应返回422。"""
        self.rejected(self.preview_body(budget=True))

    def test_GEN093_float_budget_is_not_integer(self):
        """浮点预算：budget=2000.0不应被静默强转；HTTP层应返回422。"""
        self.rejected(self.preview_body(budget=2000.0))

    def test_GEN094_context_budget_below_minimum(self):
        """上下文下界减一：提交1999字符预算；应拒绝且不生成缓存。"""
        self.rejected(self.preview_body(budget=1999))

    def test_GEN095_context_budget_above_maximum(self):
        """上下文上界加一：提交64001字符预算；应拒绝且不生成缓存。"""
        self.rejected(self.preview_body(budget=64001))

    def test_GEN096_context_budget_exact_minimum(self):
        """最小合法预算：小需求以2000字符预览；应识别需求且上下文不超预算。"""
        response = self.post('/generation/preview', self.preview_body(budget=2000))
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual(1, len(result['requirements']))
        self.assertLessEqual(result['context_stats']['context_chars'], 2000)
        self.assertTrue(result['generation_allowed'])

    def test_GEN097_context_budget_exact_maximum(self):
        """最大合法预算：小需求以64000字符预览；应成功且尚无生成任务或新版本。"""
        before = self.inventory()
        response = self.post('/generation/preview', self.preview_body(budget=64000))
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertLessEqual(result['context_stats']['context_chars'], 64000)
        after = self.inventory()
        self.assertEqual(before[:2], after[:2])
        self.assertEqual(before[2] + 1, after[2])

    def test_GEN098_malformed_draft_hash_no_source_echo(self):
        """非法草稿哈希：提交带源码的错误哈希；应拒绝且不回显源码内容。"""
        response = self.rejected(self.preview_body(drafts=[{'path': 'main.py', 'content': 'synthetic-private-code', 'expected_sha256': 'x' * 64}]))
        self.assertNotIn('synthetic-private-code', response.text)

    def test_GEN099_draft_count_above_maximum(self):
        """草稿数量超界：提交超过文件上限一项的草稿；应在HTTP层拒绝而不开始冻结源码。"""
        drafts = [{'path': f'f{i}.py', 'content': '', 'expected_sha256': '0' * 64} for i in range(MAX_FILES + 1)]
        response = self.rejected(self.preview_body(drafts=drafts))
        self.assertIn('drafts', response.json()['detail'])

    def test_GEN100_unknown_proposal_apply_is_read_only(self):
        """不存在的方案：向有效版本应用未知proposal_id；应返回400且版本和任务不变。"""
        before = self.inventory()
        original = self.workspace.get_revision(self.revision)
        response = self.post('/generation/apply', {'proposal_id': 'missing-proposal', 'revision_id': self.revision})
        self.assertEqual(400, response.status_code, response.text)
        self.assertEqual(before, self.inventory())
        self.assertEqual(original, self.workspace.get_revision(self.revision))


if __name__ == '__main__':
    unittest.main()
