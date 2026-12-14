"""Offline local planning, preview privacy, and the fixed three-file Python demo."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from reviewdesk import generation_workflow as generation
from reviewdesk import intent_precompile as compiler
from reviewdesk.context import estimate_tokens
from reviewdesk.generation_planner import build_plan
from reviewdesk.web_api import create_app


def plan_for(files):
    blocks = compiler.scan_requirements(files)
    context, program = compiler.prepare_context(files, blocks, budget=64000)
    return build_plan(blocks, program, set(context['files']))


class GenerationPlanTests(unittest.TestCase):
    def test_local_target_conditions_and_related_files(self):
        files = {
            'main.py': 'from pricing import total\n\ndef main():\n    return total([])\n',
            'pricing.py': ('def total(items):\n'
                           '    ##\n    # 目标：计算价格\n    # 不能修改输入列表\n'
                           '    # 空列表时返回 0\n    ##\n    return 0\n'),
            'other.py': 'def unrelated():\n    pass\n',
        }
        plan = plan_for(files)
        self.assertEqual(plan, plan_for(files))
        self.assertEqual('local', plan['source'])
        item, = plan['items']
        self.assertEqual('计算价格', item['intent'])
        self.assertEqual(['pricing.py · total'], item['targets'])
        self.assertEqual(['不能修改输入列表'], item['constraints'])
        self.assertEqual(['空列表时返回 0'], item['acceptance'])
        self.assertEqual({'main.py', 'pricing.py'}, {f['path'] for f in plan['files']})
        self.assertIn('main → total', str(plan['steps']))

    def test_named_target_ambiguity_can_be_resolved_by_editing_requirement(self):
        files = {'a.py': 'def price(): return 1\n', 'b.py': 'def price(): return 2\n',
                 'entry.py': '## 请修改 price ##\n'}
        plan = plan_for(files)
        self.assertIn('同名', str(plan['risks']))
        self.assertIn('验收', str(plan['risks']))
        files['entry.py'] = '## 请修改 b.py 的 price，返回 3 ##\n'
        updated = plan_for(files)
        self.assertEqual(['b.py · price'], updated['items'][0]['targets'])
        self.assertFalse(updated['risks'])
        self.assertNotEqual(plan['items'][0]['id'], updated['items'][0]['id'])

    def test_conflict_is_scoped_to_the_same_target(self):
        same = '## sort_rows 输出升序 ##\n## sort_rows 输出降序 ##\ndef sort_rows(): pass\n'
        self.assertIn('排序方向', str(plan_for({'rows.py': same})['risks']))
        separate = '## 输出升序 ##\ndef left(): pass\n## 输出降序 ##\ndef right(): pass\n'
        self.assertNotIn('排序方向', str(plan_for({'rows.py': separate})['risks']))
        incompatible = '## 保持接口不变；增加一个参数 ##\ndef run(): pass\n'
        self.assertIn('可能冲突', str(plan_for({'main.py': incompatible})['risks']))

    def test_unparsed_module_and_non_python_request_are_advisory(self):
        plan = plan_for({'main.py': '## 新建 report.json 并写入汇总结果 ##\ndef broken(\n'})
        self.assertEqual([], plan['items'][0]['targets'])
        self.assertIn('静态解析未完成', str(plan['risks']))
        self.assertIn('仅能创建 Python 文件', str(plan['risks']))

    def test_demo_remains_an_exact_match_only(self):
        with self.assertRaisesRegex(ValueError, '原始'):
            compiler.demo_response({**compiler.DEMO_FILES, 'controller.py': '## 随意修改 ##\n'})


class GenerationPlanHttpTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='reviewdesk-plan-')))
        web = root / 'web'
        web.mkdir()
        (web / 'index.html').write_text('<html></html>', encoding='utf-8')
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        for method in ('urllib.request.OpenerDirector.open', 'reviewdesk.generation_workflow.DeepSeekClient.complete',
                       'reviewdesk.generation_workflow.OpenAIClient.complete'):
            call = self.enterContext(patch(method, side_effect=AssertionError('Offline only')))
            self.addCleanup(call.assert_not_called)
        app = create_app(root / 'data', web)
        self.workspace = app.state.workspace
        self.client = self.enterContext(TestClient(app, base_url='http://127.0.0.1'))
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}

    def post(self, route, **body):
        response = self.client.post('/api/' + route, json=body, headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def finish(self, path, **body):
        job_id = self.post(path, **body)['job_id']
        for _ in range(1000):
            job = self.workspace.store.get_job(job_id)
            if job['status'] not in {'queued', 'running'}:
                self.assertEqual('succeeded', job['status'], job)
                return job['result']
            time.sleep(.01)
        self.fail('Generation job timed out')

    def test_preview_uses_redacted_draft_and_final_context_without_bypassing_budget(self):
        files = [{'path': 'main.py', 'content': 'from helper import value\ndef main(): return value()\n'},
                 {'path': 'helper.py', 'content': 'def value(): return 1\n' + '# padding\n' * 500}]
        revision = self.finish('import', project_name='临时预览', files=files)['revision_id']
        opened = self.post('editor/open', revision_id=revision, path='main.py')
        draft = {k: opened[k] for k in ('path', 'expected_sha256', 'disk_sha256')}
        draft['content'] = '## 让 main 输出 2 ##\n' + opened['content']
        with patch.object(compiler, '_program', wraps=compiler._program) as analyze:
            preview = self.post('generation/preview', revision_id=revision, drafts=[draft],
                                budget=2000, max_cost_usd='0.00000001')
        self.assertEqual(1, analyze.call_count)
        self.assertFalse(preview['generation_allowed'])
        plan = preview['plan']
        self.assertEqual(preview['requirements'][0]['id'], plan['items'][0]['id'])
        self.assertIn('输出 2', plan['items'][0]['intent'])
        self.assertEqual({'main.py': True, 'helper.py': False},
                         {f['path']: f['in_context'] for f in plan['files']})
        self.assertIn('未纳入', str(plan['risks']))
        prepared = self.workspace.previews[preview['preview_id']]['prepared']
        self.assertEqual({'requirements', 'notebook', 'files', 'project_paths'},
                         set(json.loads(prepared['request_json'])))
        self.assertEqual(len(prepared['request_json']), preview['context_stats']['context_chars'])
        self.assertEqual(opened, self.post('editor/open', revision_id=revision, path='main.py'))

    def test_requirement_secrets_do_not_reappear_in_derived_plan(self):
        secret = 'synthetic-local-private-value'
        files = [{'path': 'entry.py', 'content': f'## 保存 password="{secret}"；禁止输出 ##\n'}]
        revision = self.finish('import', project_name='脱敏预览', files=files)['revision_id']
        preview = self.post('generation/preview', revision_id=revision)
        self.assertNotIn(secret, str(preview))
        self.assertIn('REDACTED', str(preview['plan']))

    def test_full_estimate_and_manual_selection_use_actual_escaped_json(self):
        files = {'entry.py': '## 输出提示 ##\n', '手动.py': 'print("你好")\n',
                 'extra.py': '# "提示"\n' * 500}
        revision = self.finish('import', project_name='手选上下文', files=[
            {'path': path, 'content': text} for path, text in files.items()])['revision_id']
        self.workspace.set_key('offline-other-provider-key', False, 'openai')
        options = {'revision_id': revision, 'include_paths': ['手动.py'], 'budget': 2000,
                   'plan_note': '使用中文显示 password="synthetic-private-value" offline-other-provider-key'}
        preview = self.post('generation/preview', **options)
        self.assertIn('使用中文显示', preview['memory'])
        self.assertNotIn('synthetic-private-value', str(preview))
        self.assertNotIn('offline-other-provider-key', str(preview))
        rows = {r['path']: r for r in preview['context_map']}
        self.assertTrue(rows['手动.py']['manual'] and rows['手动.py']['required'])
        self.assertFalse(rows['extra.py']['selected'])
        prepared = self.workspace.previews[preview['preview_id']]['prepared']
        request = json.loads(prepared['request_json'])
        self.assertEqual(preview['memory'], request['notebook'])
        self.assertEqual({p for p, row in rows.items() if row['selected']}, set(request['files']))
        stats = preview['context_stats']
        full = json.dumps({**request, 'files': files}, ensure_ascii=False, separators=(',', ':'))
        self.assertEqual(estimate_tokens(full) + estimate_tokens(generation.INSTRUCTIONS) + 128,
                         stats['full_estimated_tokens'])
        self.assertGreater(stats['full_estimated_tokens'], stats['estimated_tokens'])
        with self.assertRaisesRegex(ValueError, '预算'):
            generation.preview_generation(self.workspace, **{**options, 'include_paths': ['extra.py']})

    def test_memory_change_invalidates_preview_and_plan_note_is_transient(self):
        revision = self.finish('generation/demo')['revision_id']
        with patch.object(generation, 'prompt_memory', return_value='项目约定 abc') as memory:
            preview = self.post('generation/preview', revision_id=revision, mode='demo', plan_note='本次只改筛选')
            self.assertIn('项目约定 abc', preview['memory'])
            self.assertIn('本次只改筛选', preview['memory'])
            memory.return_value = '项目约定 xyz'
            with self.assertRaisesRegex(ValueError, '项目记忆已变化'):
                generation.start_generation(self.workspace, preview['preview_id'])
            updated = self.post('generation/preview', revision_id=revision, mode='demo')
            self.assertNotIn('本次只改筛选', updated['memory'])
            self.assertEqual(updated['context_stats']['estimated_tokens'],
                             updated['context_stats']['full_estimated_tokens'])

    def test_demo_from_preview_to_real_execution_of_the_new_revision(self):
        revision = self.finish('generation/demo')['revision_id']
        preview = self.post('generation/preview', mode='demo', revision_id=revision)
        plan = preview['plan']
        self.assertEqual(set(compiler.DEMO_FILES), {f['path'] for f in plan['files']})
        self.assertEqual(['controller.py · show_results'], plan['items'][0]['targets'])
        self.assertIn('未指定风险时展示全部结果', plan['items'][0]['acceptance'])
        self.assertEqual('blocked', self.post('execution/compile', revision_id=revision)['status'])
        proposal = self.finish('generation/generate', preview_id=preview['preview_id'])
        result = self.finish('generation/apply', proposal_id=proposal['proposal_id'], revision_id=revision)
        saved = result['revision_id']
        self.assertNotEqual(revision, saved)
        audit = self.workspace.get_revision(saved)['program']['generation']
        self.assertIsNone(audit['usage'])
        self.assertEqual(proposal['checks'], audit['checks'])
        self.assertEqual(preview['context_stats'], audit['context_stats'])
        self.assertEqual(proposal['duration_ms'], audit['duration_ms'])
        self.assertGreaterEqual(audit['duration_ms'], 0)
        self.assertEqual(set(compiler.DEMO_FILES), set(result['changed_paths']))
        self.assertEqual('passed', self.post('execution/compile', revision_id=saved)['status'])
        run_id = self.post('execution/start', revision_id=saved, entry_path='controller.py')['run_id']
        for _ in range(1000):
            run = self.workspace.execution().get(run_id)
            if run['status'] != 'running':
                self.assertEqual('succeeded', run['status'], run)
                self.assertEqual(['全部结果: 2', '高风险: 1', '低风险: 1'], run['stdout'].splitlines())
                return
            time.sleep(.01)
        self.fail('Demo run timed out')

    def test_diagnostic_baseline_includes_unsaved_drafts_and_unmasked_requirements(self):
        base = {**compiler.DEMO_FILES, 'controller.py': 'def archived(): pass\n'}
        revision = self.finish('import', project_name='草稿诊断', files=[
            {'path': path, 'content': text} for path, text in base.items()])['revision_id']
        opened = self.post('editor/open', revision_id=revision, path='controller.py')
        draft = {k: opened[k] for k in ('path', 'expected_sha256', 'disk_sha256')}
        draft['content'] = compiler.DEMO_FILES['controller.py']
        preview = self.post('generation/preview', mode='demo', revision_id=revision, drafts=[draft])
        with patch('reviewdesk.generation_checks._diagnose', return_value=([], [])) as check:
            proposal = self.finish('generation/generate', preview_id=preview['preview_id'])
        self.assertEqual(4, check.call_count)
        self.assertEqual(compiler.DEMO_FILES, check.call_args_list[0].args[1])
        self.assertEqual(compiler.DEMO_FILES, check.call_args_list[2].args[1])
        self.assertEqual([], proposal['checks']['new'])
        self.assertIn('archived', str(proposal['symbol_changes']))
