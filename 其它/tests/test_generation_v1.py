"""Offline generation protocol tests; all projects and app stores are temporary."""

import ast
import copy
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk import intent_precompile as intent
from reviewdesk import generation_workflow
from reviewdesk.providers import REVIEW_MODELS, provider_for_model, usage_for_model
from reviewdesk.web_api import create_app


class RequirementProtocolTests(unittest.TestCase):
    def test_single_and_multiline_blocks_keep_exact_source_locations(self):
        source = "## 返回当前用户 ##\ndef current():\n    ##\n    # 根据参数返回结果，即使描述里有未配对的 ' 引号。\n    ##\n    return None\n"
        blocks = intent.scan_requirements({"app.py": source})
        self.assertEqual(2, len(blocks))
        self.assertEqual((1, 1), (blocks[0]["start_line"], blocks[0]["end_line"]))
        self.assertEqual((3, 5), (blocks[1]["start_line"], blocks[1]["end_line"]))
        self.assertIn("返回当前用户", blocks[0]["text"])
        self.assertIn("未配对", blocks[1]["text"])
        self.assertEqual("    ", blocks[1]["indent"])
        for block in blocks:
            self.assertEqual(block["raw"], source[block["offset"]:block["end_offset"]])

    def test_python_division_comments_and_strings_are_not_requirements(self):
        source = (
            'a = 10 // 2\n'
            '# ## 只是一条注释 ##\n'
            '## 普通章节标题没有关闭标记\n'
            'url = "https://example.invalid/a//b"\n'
            'text = "## 字符串里的需求 ##"\n'
            'doc = """\n##\n# 字符串里的正文\n##\n"""\n'
            'message = f"value={10 // 2}, ## not a task ##"\n'
            'matrix = [[1], [2]]\n'
            '[[1]]\n'
            'x = 1  ## 行尾注释不算需求 ##\n'
        )
        ast.parse(source)
        self.assertEqual([], intent.scan_requirements({"app.py": source}))

    def test_division_on_a_separate_continuation_line_is_not_a_block(self):
        for source in ("value = (\n 10\n //\n 2\n)\n", "value = 10 \\\n    // 2\n"):
            with self.subTest(source=source):
                ast.parse(source)
                self.assertEqual([], intent.scan_requirements({"app.py": source}))

    def test_nested_lists_in_brackets_or_explicit_continuation_are_not_blocks(self):
        for source in ("value = (\n [[\n 1\n ]]\n)\n", "value = \\\n [[\n 1\n ]]\n"):
            with self.subTest(source=source):
                ast.parse(source)
                self.assertEqual([], intent.scan_requirements({"app.py": source}))

    def test_standalone_statement_marker_is_reserved_even_for_parseable_body(self):
        source = "##\n# 1\n##\n"
        ast.parse(source)
        blocks = intent.scan_requirements({"app.py": source})
        self.assertEqual(1, len(blocks))
        self.assertEqual("1", blocks[0]["text"].strip())

    def test_triple_quoted_fstring_delimiters_are_not_blocks(self):
        source = 'text = f"""\n##\n# 仅作为字符串 {10 // 2}\n##\n"""\n'
        ast.parse(source)
        self.assertEqual([], intent.scan_requirements({"app.py": source}))

    def test_unclosed_requirement_is_rejected(self):
        for source in ("##\n# 实现筛选\n", "def f():\n    ##\n    # 实现筛选\n"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                intent.scan_requirements({"app.py": source})

    def test_multiline_body_must_remain_python_comments(self):
        with self.assertRaises(ValueError):
            intent.scan_requirements({"app.py": "##\n这是没有井号的裸正文\n##\n"})

    def test_crlf_offsets_ignore_unicode_separators_inside_strings(self):
        source = 'banner = "a\u2028b\u0085c"\r\n## 返回用户 ##\r\n'
        ast.parse(source)
        blocks = intent.scan_requirements({"app.py": source})
        self.assertEqual(1, len(blocks))
        block = blocks[0]
        self.assertEqual((2, 2), (block["start_line"], block["end_line"]))
        self.assertEqual("## 返回用户 ##\r\n", block["raw"])
        self.assertEqual(block["raw"], source[block["offset"]:block["end_offset"]])

    def test_mask_preserves_lines_and_original_text_without_execution(self):
        source = "raise RuntimeError('never execute')\n\ndef value():\n    ##\n    # 返回值2\n    ##\n"
        files = {"app.py": source}
        original = dict(files)
        masked = intent.mask_requirements(files)
        self.assertEqual(original, files)
        self.assertEqual(source.count("\n"), masked["app.py"].count("\n"))
        ast.parse(masked["app.py"])
        self.assertIn("raise RuntimeError", masked["app.py"])

    def test_notebook_is_bounded_and_recovers_symbols_around_requirement_blocks(self):
        files = {"app.py": "## 返回结果 ##\ndef value(flag: bool = False):\n    return flag\n"}
        notebook = intent.build_notebook(files)
        self.assertIsInstance(notebook, str)
        self.assertLessEqual(len(notebook), 6000)
        self.assertIn("app.py", notebook)
        self.assertIn("value", notebook)
        self.assertIn("flag", notebook)
        self.assertIn("需求块临时替换为 pass", notebook)
        completed = intent.build_notebook({"app.py": "def value(flag: bool = False):\n    return flag\n"})
        self.assertNotIn("需求块临时替换为 pass", completed)

    def test_context_keeps_whole_requirement_files_and_respects_budget(self):
        files = {"active.py": "value = 1\n", "required.py": "## 生成一个返回数字的函数 ##\n", "large.py": "# long unrelated file\n" * 4000}
        blocks = intent.scan_requirements(files)
        context = intent.select_context(files, blocks, budget=12000, active_path="active.py")
        self.assertEqual(files["active.py"], context["files"]["active.py"])
        self.assertEqual(files["required.py"], context["files"]["required.py"])
        self.assertLessEqual(context["context_chars"], 12000)
        self.assertIn("large.py", context["omitted_files"])
        with self.assertRaises(ValueError):
            intent.select_context(files, blocks, budget=1, active_path="active.py")

    def test_demo_proposal_changes_three_files_and_removes_all_requirement_blocks(self):
        files = dict(intent.DEMO_FILES)
        original = dict(files)
        proposal = intent.make_proposal(files, intent.demo_response(files), allowed_paths=set(files))
        self.assertEqual(original, files)
        self.assertEqual({"models.py", "result_view.py", "controller.py"}, {e["path"] for e in proposal["edits"]})
        after = {**files, **{e["path"]: e["after"] for e in proposal["edits"]}}
        self.assertEqual([], intent.scan_requirements(after))
        for text in after.values():
            ast.parse(text)
        comparison = intent.compare_programs(files, after)
        self.assertNotEqual(comparison["memory_before"], comparison["memory_after"])
        self.assertTrue(any("risk" in str(change) for change in comparison["symbol_changes"]))

    def test_proposal_rejects_outside_context_invalid_code_and_unfinished_blocks(self):
        files = dict(intent.DEMO_FILES)
        valid = intent.demo_response(files)
        cases = []
        outside = copy.deepcopy(valid)
        outside["edits"][0]["path"] = "../escape.py"
        cases.append(outside)
        invalid = copy.deepcopy(valid)
        invalid["edits"][0]["new"] = "def invalid(\n"
        cases.append(invalid)
        unfinished = copy.deepcopy(valid)
        for edit in unfinished["edits"]:
            if edit["path"] == "controller.py":
                edit["new"] += "\n## 这个需求还未实现 ##\n"
        cases.append(unfinished)
        for response in cases:
            with self.subTest(response=response["edits"][0]["path"]), self.assertRaises(ValueError):
                intent.make_proposal(files, response, allowed_paths=set(files))
        with self.assertRaises(ValueError):
            intent.make_proposal(files, valid, allowed_paths={"controller.py"})


class GenerationHttpTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="reviewdesk-generation-test-")))
        frontend = self.root / "web"
        frontend.mkdir()
        (frontend / "index.html").write_text("<html>Generation test</html>", encoding="utf-8")
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.app = create_app(self.root / "data", frontend)
        self.client = self.enterContext(TestClient(self.app, base_url="http://127.0.0.1"))
        self.workspace = self.app.state.workspace
        self.headers = {"X-ReviewDesk-Token": self.client.get("/api/bootstrap").json()["token"]}
        self.network = self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("Unexpected paid model call")))

    def post(self, path, body):
        return self.client.post("/api" + path, json=body, headers=self.headers)

    def finish(self, response, status="succeeded"):
        self.assertEqual(response.status_code, 200, response.text)
        job_id = response.json()["job_id"]
        for _ in range(1000):
            job = self.workspace.store.get_job(job_id)
            if job["status"] not in {"queued", "running"}:
                self.assertEqual(status, job["status"], job)
                return job["result"] if status == "succeeded" else job
            time.sleep(.01)
        self.fail("Generation job timed out")

    def demo(self):
        return self.finish(self.post("/generation/demo", {}))

    def opened(self, revision, path="controller.py"):
        response = self.post("/editor/open", {"revision_id": revision["revision_id"], "path": path})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def preview(self, revision, drafts=None, mode="demo", model="deepseek-flash", max_cost_cny=None):
        if drafts is None:
            opened = self.opened(revision)
            drafts = [{key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}]
        return self.post("/generation/preview", {"revision_id": revision["revision_id"], "active_path": "controller.py", "drafts": drafts,
            "model": model, "max_cost_cny": max_cost_cny if max_cost_cny is not None else "10.00" if mode == "ai" else "0.20", "budget": 24000, "mode": mode})

    def proposal(self, revision):
        response = self.preview(revision)
        self.assertEqual(200, response.status_code, response.text)
        return self.finish(self.post("/generation/generate", {"preview_id": response.json()["preview_id"]}))

    def local_demo(self, additions=None, extra_files=None):
        folder = self.root / "local-project"
        folder.mkdir()
        for name, text in intent.DEMO_FILES.items():
            (folder / name).write_text(text + (additions or {}).get(name, ""), encoding="utf-8", newline="")
        for name, text in (extra_files or {}).items():
            (folder / name).write_text(text, encoding="utf-8", newline="")
        revision = self.finish(self.post("/import-folder", {"project_name": "Local generation test", "path": str(folder)}))
        return folder, revision

    def ai_proposal(self, revision, response, drafts=None):
        self.workspace.set_key("key-for-generation-tests", False)
        preview = self.preview(revision, drafts, mode="ai")
        self.assertEqual(200, preview.status_code, preview.text)
        receipt = usage_for_model("deepseek-flash", note="Offline test transport")
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete", return_value=(response, receipt)) as complete:
            result = self.finish(self.post("/generation/generate", {"preview_id": preview.json()["preview_id"]}))
        complete.assert_called_once()
        self.network.assert_not_called()
        return result, complete.call_args

    def creation_response(self, path='items.py'):
        module = path[:-3].replace('/', '.')
        return {'summary': '商品数据移入新模块，主函数输出五折后的价格。', 'edits': [
            {'action': 'create', 'path': path, 'old': '',
             'new': 'ITEMS = [{"name": "tea", "price": 40}]\n\ndef load_items():\n    return ITEMS\n',
             'reason': '新建商品数据模块和读取函数。'},
            {'action': 'replace', 'path': 'controller.py', 'old': intent.DEMO_FILES['controller.py'],
             'new': f'from {module} import load_items\n\ndef discounted_price(price, discount=0.5):\n    return price * discount\n\ndef main():\n    for item in load_items():\n        print(discounted_price(item["price"]))\n\nif __name__ == "__main__":\n    main()\n',
             'reason': '新增折扣函数并更新主函数调用。'}]}

    def test_create_data_module_and_functions_preview_apply_and_run(self):
        folder, original = self.local_demo()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        proposal, call = self.ai_proposal(original, self.creation_response())
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        created = next(edit for edit in proposal['edits'] if edit['path'] == 'items.py')
        self.assertEqual('create', created['action'])
        self.assertEqual('', created['before'])
        self.assertIn('/dev/null', created['diff'])
        self.assertIn('project_paths', json.loads(call.args[1]))
        added = {change['name'].rsplit('.', 1)[-1] for change in proposal['symbol_changes'] if change['kind'] == 'added'}
        self.assertTrue({'load_items', 'discounted_price', 'main'} <= added)
        result = self.finish(self.post('/generation/apply', {'proposal_id': proposal['proposal_id'], 'revision_id': original['revision_id']}))
        self.assertEqual(['items.py'], result['created_paths'])
        self.assertEqual('file', result['save_target'])
        self.assertIn('items.py', result['memory'])
        old_paths = {s['path'] for s in self.workspace.get_revision(original['revision_id'])['sources']}
        self.assertNotIn('items.py', old_paths)
        completed = subprocess.run([sys.executable, str(folder/'controller.py')], cwd=folder,
                                   capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual('20.0', completed.stdout.strip())
        self.network.assert_not_called()

    def test_openai_creates_file_in_uploaded_workspace_and_keeps_old_revision(self):
        original = self.demo()
        self.workspace.set_key('fixture-openai-generation-key', False, 'openai')
        preview = self.preview(original, mode='ai', model='gpt-6-astra', max_cost_cny='72')
        self.assertEqual(200, preview.status_code, preview.text)
        with patch('reviewdesk.generation_workflow.OpenAIClient.complete', return_value=(
                self.creation_response(), usage_for_model('gpt-6-astra', note='Offline test'))):
            proposal = self.finish(self.post('/generation/generate', {'preview_id': preview.json()['preview_id']}))
        result = self.finish(self.post('/generation/apply', {'proposal_id': proposal['proposal_id'], 'revision_id': original['revision_id']}))
        self.assertEqual('workspace', result['save_target'])
        self.assertEqual(['items.py'], result['created_paths'])
        self.assertNotIn('items.py', {s['path'] for s in self.workspace.get_revision(original['revision_id'])['sources']})
        self.assertIn('items.py', {s['path'] for s in self.workspace.get_revision(result['revision_id'])['sources']})
        self.network.assert_not_called()

    def test_created_nested_module_and_directory_roll_back_on_later_write_failure(self):
        folder, original = self.local_demo()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        proposal, _ = self.ai_proposal(original, self.creation_response('catalog/items.py'))
        with patch('reviewdesk.generation_workflow._replace_file', side_effect=OSError('fixture write failure')):
            self.finish(self.post('/generation/apply', {'proposal_id': proposal['proposal_id'], 'revision_id': original['revision_id']}), 'failed')
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertFalse((folder/'catalog').exists())
        self.assertEqual(original['revision_id'], self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'])

    def test_create_does_not_overwrite_an_untracked_destination(self):
        folder, original = self.local_demo()
        proposal, _ = self.ai_proposal(original, self.creation_response())
        (folder/'items.py').mkdir()
        (folder/'items.py'/'keep.txt').write_text('keep', encoding='utf-8')
        self.finish(self.post('/generation/apply', {'proposal_id': proposal['proposal_id'], 'revision_id': original['revision_id']}), 'failed')
        self.assertEqual('keep', (folder/'items.py'/'keep.txt').read_text())
        self.assertEqual(intent.DEMO_FILES['controller.py'], (folder/'controller.py').read_text(encoding='utf-8'))

    def test_racing_destination_is_preserved_and_prior_addition_rolled_back(self):
        folder, original = self.local_demo()
        response = self.creation_response()
        response['edits'].append({'action': 'create', 'path': 'other.py', 'old': '', 'new': 'VALUE = 2\n', 'reason': 'Add module'})
        proposal, _ = self.ai_proposal(original, response)
        publish = generation_workflow._publish_new_file
        def race(target, data):
            if target.name == 'other.py':
                target.write_text('EXTERNAL = True\n', encoding='utf-8')
            return publish(target, data)
        with patch('reviewdesk.generation_workflow._publish_new_file', side_effect=race):
            self.finish(self.post('/generation/apply', {'proposal_id': proposal['proposal_id'], 'revision_id': original['revision_id']}), 'failed')
        self.assertFalse((folder/'items.py').exists())
        self.assertEqual('EXTERNAL = True\n', (folder/'other.py').read_text())
        self.assertEqual(intent.DEMO_FILES['controller.py'], (folder/'controller.py').read_text(encoding='utf-8'))

    def test_preview_and_recheck_read_the_snapshot_once_each(self):
        files = {**intent.DEMO_FILES, **{f"extra_{i}.py": f"VALUE = {i}\n" for i in range(36)}}
        imported = self.finish(self.post("/import", {
            "project_name": "查询次数", "new_project": True,
            "files": [{"path": path, "content": text} for path, text in files.items()],
        }))
        store = self.workspace.knowledge
        with (patch.object(store, "get_revision", wraps=store.get_revision) as read_revision,
              patch.object(store, "get_project", wraps=store.get_project) as read_project,
              patch.object(store, "list_projects", wraps=store.list_projects) as list_projects):
            preview = generation_workflow.preview_generation(self.workspace, revision_id=imported["revision_id"])
            frozen = self.workspace.previews[preview["preview_id"]]["prepared"]["frozen"]
            self.assertEqual(files, frozen["base_files"])
            self.assertEqual((1, 1), (read_revision.call_count, read_project.call_count))
            with self.workspace.lock:
                generation_workflow._check_frozen(self.workspace, frozen)
            self.assertEqual((2, 2), (read_revision.call_count, read_project.call_count))
            list_projects.assert_not_called()
        self.network.assert_not_called()

    def test_recheck_still_rejects_unedited_file_whose_only_change_is_bom(self):
        folder, imported = self.local_demo(extra_files={"untouched.py": "VALUE = 1\n"})
        preview = generation_workflow.preview_generation(self.workspace, revision_id=imported["revision_id"])
        target = folder / "untouched.py"
        # Decoded text and the redacted snapshot hash are identical after adding a BOM.
        target.write_bytes(b"\xef\xbb\xbf" + target.read_bytes())
        with self.assertRaisesRegex(ValueError, "项目源码已变化"):
            generation_workflow.start_generation(self.workspace, preview["preview_id"])
        self.network.assert_not_called()

    def test_preview_and_demo_generation_do_not_write_source_or_create_revision(self):
        folder, original = self.local_demo()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        proposal = self.proposal(original)
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertEqual(original["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])
        self.assertTrue(proposal["edits"])
        self.network.assert_not_called()

    def test_apply_updates_real_files_and_version_notebook(self):
        folder, original = self.local_demo()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        proposal = self.proposal(original)
        result = self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]}))
        self.assertNotEqual(original["revision_id"], result["revision_id"])
        self.assertEqual(set(intent.DEMO_FILES), set(result["changed_paths"]))
        after = {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir() if p.suffix == ".py"}
        self.assertEqual([], intent.scan_requirements(after))
        for name, text in after.items():
            self.assertNotEqual(before[name], (folder / name).read_bytes())
            ast.parse(text)
        latest = self.workspace.get_revision(result["revision_id"])
        self.assertIn("generation_memory", latest["program"])
        note = self.client.get("/api/generation/notebook/" + result["revision_id"], headers=self.headers)
        self.assertEqual(200, note.status_code, note.text)
        self.assertEqual(latest["program"]["generation_memory"], note.json()["memory"])
        self.assertEqual([], note.json()["requirements"])
        self.network.assert_not_called()

    def test_uploaded_apply_keeps_old_revision_and_needs_no_local_folder(self):
        original = self.demo()
        before = self.workspace.get_revision(original["revision_id"])
        proposal = self.proposal(original)
        result = self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]}))
        self.assertEqual(before["sources"], self.workspace.get_revision(original["revision_id"])["sources"])
        self.assertEqual(original["project_id"], result["project_id"])
        self.assertEqual([], intent.scan_requirements({s["path"]: s["content"] for s in self.workspace.get_revision(result["revision_id"])["sources"]}))

    def test_unclosed_draft_is_refused_without_saving_or_calling_model(self):
        original = self.demo()
        opened = self.opened(original)
        draft = {key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}
        draft["content"] += "\n##\n# 没有闭合的需求\n"
        response = self.preview(original, [draft])
        self.assertEqual(400, response.status_code, response.text)
        self.assertEqual(opened["content"], self.opened(original)["content"])
        self.network.assert_not_called()

    def test_apply_refuses_external_changes_to_any_original_source(self):
        folder, original = self.local_demo()
        proposal = self.proposal(original)
        (folder / "models.py").write_text("# external edit must survive\n", encoding="utf-8")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        response = self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]})
        if response.status_code == 200:
            self.finish(response, "failed")
        else:
            self.assertEqual(400, response.status_code, response.text)
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertEqual(original["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])

    def test_apply_refuses_stale_revision_and_reused_proposal(self):
        original = self.demo()
        proposal = self.proposal(original)
        body = {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]}
        result = self.finish(self.post("/generation/apply", body))
        response = self.post("/generation/apply", body)
        if response.status_code == 200:
            self.finish(response, "failed")
        else:
            self.assertEqual(400, response.status_code, response.text)
        self.assertEqual(result["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])

    def test_apply_refuses_changed_unpatched_source(self):
        folder, original = self.local_demo(extra_files={"untouched.py": "VALUE = 1\n"})
        proposal, _ = self.ai_proposal(original, intent.demo_response(dict(intent.DEMO_FILES)))
        self.assertNotIn("untouched.py", {e["path"] for e in proposal["edits"]})
        (folder / "untouched.py").write_text("VALUE = 99\n", encoding="utf-8")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        response = self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]})
        if response.status_code == 200:
            self.finish(response, "failed")
        else:
            self.assertEqual(400, response.status_code, response.text)
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})

    def test_apply_refuses_new_project_source_after_preview(self):
        folder, original = self.local_demo()
        proposal = self.proposal(original)
        (folder / "new_module.py").write_text("VALUE = 99\n", encoding="utf-8")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        response = self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]})
        if response.status_code == 200:
            self.finish(response, "failed")
        else:
            self.assertEqual(400, response.status_code, response.text)
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})

    def test_second_source_write_failure_restores_all_files_and_revision(self):
        folder, original = self.local_demo()
        proposal = self.proposal(original)
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        real_replace = generation_workflow._replace_file
        calls = 0

        def fail_second(target, data, mode):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("synthetic second source write failure")
            return real_replace(target, data, mode)

        with patch("reviewdesk.generation_workflow._replace_file", side_effect=fail_second):
            self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]}), "failed")
        # Windows restores the held original by handle, without a third content write.
        self.assertGreaterEqual(calls, 2, "must fail after one completed publication")
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertEqual(original["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])

    def test_generation_endpoints_require_local_authentication(self):
        response = self.client.post("/api/generation/demo", json={})
        self.assertEqual(403, response.status_code, response.text)

    def test_raw_secret_survives_locally_but_never_enters_public_proposal_or_notebook(self):
        secret = "fixture-generation-local-secret-value"
        helper = '\n\ndef local_secret(api_key="' + secret + '"):\n    return bool(api_key)\n'
        folder, original = self.local_demo({"models.py": helper})
        response = intent.demo_response(dict(intent.DEMO_FILES))
        with patch.object(intent, '_program', wraps=intent._program) as analyze:
            proposal, call = self.ai_proposal(original, response)
        self.assertTrue(analyze.call_count)
        for invocation in analyze.call_args_list:
            self.assertNotIn(secret, json.dumps(invocation.args[0]))
        self.assertNotIn(secret, json.dumps(proposal, ensure_ascii=False))
        self.assertNotIn(secret, call.args[1])
        result = self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]}))
        self.assertIn(secret, (folder / "models.py").read_text(encoding="utf-8"))
        latest = self.workspace.get_revision(result["revision_id"])
        self.assertNotIn(secret, json.dumps(latest, ensure_ascii=False))
        self.assertNotIn(secret, latest["program"]["generation_memory"])

    def test_preview_symbol_changes_include_manual_drafts_that_apply_will_save(self):
        original = self.demo()
        opened = self.opened(original, "models.py")
        draft = {key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}
        draft["content"] += "\n\ndef manual_helper(flag: bool = False):\n    return flag\n"
        proposal, _ = self.ai_proposal(original, intent.demo_response(dict(intent.DEMO_FILES)), [draft])
        self.assertTrue(any("manual_helper" in change["name"] for change in proposal["symbol_changes"]))
        self.assertNotIn("manual_helper", proposal["memory_before"])
        self.assertIn("manual_helper", proposal["memory_after"])

    def test_normal_editor_save_refreshes_version_notebook(self):
        original = self.demo()
        opened = self.opened(original, "models.py")
        request = {key: opened[key] for key in ("revision_id", "path", "expected_sha256", "disk_sha256")}
        request["content"] = opened["content"] + "\n\ndef ordinary_saved_function(name: str):\n    return name\n"
        saved = self.finish(self.post("/editor/save", request))
        revision = self.workspace.get_revision(saved["revision_id"])
        self.assertIn("ordinary_saved_function", revision["program"]["generation_memory"])
        note = self.client.get("/api/generation/notebook/" + saved["revision_id"], headers=self.headers)
        self.assertEqual(200, note.status_code, note.text)
        self.assertEqual(revision["program"]["generation_memory"], note.json()["memory"])
        self.assertEqual(1, len(note.json()["requirements"]))

    def test_generate_rejects_unmodified_invalid_source_before_proposal_or_write(self):
        folder, original = self.local_demo(extra_files={"broken.py": "def incomplete(\n"})
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.workspace.set_key("key-for-generation-tests", False)
        preview = self.preview(original, mode="ai")
        self.assertEqual(200, preview.status_code, preview.text)
        response = intent.demo_response(dict(intent.DEMO_FILES))
        receipt = usage_for_model("deepseek-flash", note="Offline test transport")
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete", return_value=(response, receipt)):
            failed = self.finish(self.post("/generation/generate", {"preview_id": preview.json()["preview_id"]}), "failed")
        self.assertIn("broken.py", failed["error"])
        self.assertFalse(any(entry["kind"] == "generation_proposal" for entry in self.workspace.previews.values()))
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertEqual(original["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])
        self.network.assert_not_called()

    def test_model_cannot_reveal_redacted_literal_by_renaming_its_assignment(self):
        secret = "synthetic-private-value-421"
        folder, original = self.local_demo({"models.py": "\nPASSWORD = '" + secret + "'\n"})
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.workspace.set_key("key-for-generation-tests", False)
        preview = self.preview(original, mode="ai")
        self.assertEqual(200, preview.status_code, preview.text)
        response = intent.demo_response(dict(intent.DEMO_FILES))
        response["edits"].append({"path": "models.py", "old": "PASSWORD", "new": "caption", "reason": "rename"})
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete", return_value=(response, usage_for_model("deepseek-flash"))):
            failed = self.finish(self.post("/generation/generate", {"preview_id": preview.json()["preview_id"]}), "failed")
        self.assertNotIn(secret, json.dumps(failed, ensure_ascii=False))
        self.assertFalse(any(entry["kind"] == "generation_proposal" for entry in self.workspace.previews.values()))
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.network.assert_not_called()

    def test_draft_rename_cannot_reintroduce_known_local_secret_into_context(self):
        secret = "synthetic-draft-private-value-422"
        _, original = self.local_demo({"models.py": "\nPASSWORD = '" + secret + "'\n"})
        opened = self.opened(original, "models.py")
        draft = {key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}
        draft["content"] = draft["content"].replace("PASSWORD", "caption")
        preview = self.preview(original, [draft], mode="ai")
        self.assertIn(preview.status_code, (200, 400), preview.text)
        self.assertNotIn(secret, preview.text)
        if preview.status_code == 200:
            prepared = self.workspace.previews[preview.json()["preview_id"]]["prepared"]
            self.assertNotIn(secret, prepared["request_json"])
        self.network.assert_not_called()

    def test_actual_serialized_model_context_respects_character_budget(self):
        source = '## return value ##\ndef value():\n    return 1\n' + '# padding\n' * 350
        files = {"controller.py": source}
        revision = self.finish(self.post("/import", {"project_name": "Budget test", "new_project": True,
            "files": [{"path": path, "content": text} for path, text in files.items()]}))
        payload = {"revision_id": revision["revision_id"], "active_path": "controller.py", "drafts": [],
                   "model": "deepseek-flash", "max_cost_cny": "10.00", "mode": "ai", "budget": 10000}
        preview = self.post("/generation/preview", payload)
        self.assertEqual(200, preview.status_code, preview.text)
        prepared = self.workspace.previews[preview.json()["preview_id"]]["prepared"]
        self.assertLessEqual(len(prepared["request_json"]), payload["budget"])
        self.assertEqual(len(prepared["request_json"]), preview.json()["context_stats"]["context_chars"])
        context = intent.select_context(files, intent.scan_requirements(files), budget=10000, active_path="controller.py")
        payload["budget"] = context["context_chars"]
        intent.select_context(files, intent.scan_requirements(files), budget=payload["budget"], active_path="controller.py")
        rejected = self.post("/generation/preview", payload)
        self.assertEqual(400, rejected.status_code, rejected.text)
        self.network.assert_not_called()

    def test_all_supported_models_recognize_identical_requirements_before_cost_gate(self):
        folder, original = self.local_demo()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        expected = intent.scan_requirements(dict(intent.DEMO_FILES))
        baseline = None
        for model in REVIEW_MODELS:
            with self.subTest(model=model):
                response = self.preview(original, mode="ai", model=model, max_cost_cny="0.20")
                self.assertEqual(200, response.status_code, response.text)
                result = response.json()
                self.assertEqual(expected, result["requirements"])
                comparable = {key: result[key] for key in ("requirements", "memory", "files", "omitted_files", "context_stats")}
                if baseline is None:
                    baseline = comparable
                self.assertEqual(baseline, comparable)
                self.assertEqual(not bool(result["budget_error"]), result["generation_allowed"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertEqual(original["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])
        self.network.assert_not_called()

    def test_gpt_over_budget_keeps_requirements_visible_and_raised_budget_repreviews(self):
        original = self.demo()
        model = "gpt-6.2-sol"
        blocked = self.preview(original, mode="ai", model=model, max_cost_cny="0.20")
        self.assertEqual(200, blocked.status_code, blocked.text)
        body = blocked.json()
        self.assertEqual(1, len(body["requirements"]))
        self.assertFalse(body["generation_allowed"])
        self.assertIn("超过", body["budget_error"])
        with patch.object(self.workspace, "key", side_effect=AssertionError("Budget rejection must precede credential access")):
            rejected = self.post("/generation/generate", {"preview_id": body["preview_id"]})
        self.assertEqual(400, rejected.status_code, rejected.text)
        self.assertIn("超过", rejected.json()["detail"])
        self.network.assert_not_called()

        allowed = self.preview(original, mode="ai", model=model, max_cost_cny="10.00")
        self.assertEqual(200, allowed.status_code, allowed.text)
        accepted = allowed.json()
        self.assertTrue(accepted["generation_allowed"])
        self.assertEqual("", accepted["budget_error"])
        self.assertEqual(body["requirements"], accepted["requirements"])
        self.assertNotEqual(body["preview_id"], accepted["preview_id"])
        self.workspace.set_key("openai-offline-generation-test-key", False, "openai")
        with patch("reviewdesk.generation_workflow.OpenAIClient.complete", return_value=(intent.demo_response(dict(intent.DEMO_FILES)), usage_for_model(model))) as complete:
            proposal = self.finish(self.post("/generation/generate", {"preview_id": accepted["preview_id"]}))
        complete.assert_called_once()
        self.assertEqual(3, len(proposal["edits"]))
        self.network.assert_not_called()

    def test_invalid_cost_limits_do_not_hide_scanned_requirements_or_start_jobs(self):
        original = self.demo()
        for cap in ("NaN", "0", "101", "invalid"):
            with self.subTest(cap=cap):
                response = self.preview(original, mode="ai", model="gpt-6.2-sol", max_cost_cny=cap)
                self.assertEqual(200, response.status_code, response.text)
                body = response.json()
                self.assertEqual(1, len(body["requirements"]))
                self.assertFalse(body["generation_allowed"])
                self.assertTrue(body["budget_error"])
                with patch.object(self.workspace, "key", side_effect=AssertionError("Invalid budget must not read credentials")), \
                     patch.object(self.workspace, "submit", side_effect=AssertionError("Invalid budget must not queue a job")):
                    rejected = self.post("/generation/generate", {"preview_id": body["preview_id"]})
                self.assertEqual(400, rejected.status_code, rejected.text)
        self.network.assert_not_called()

    def test_mocked_deepseek_and_openai_each_generate_and_apply_real_files(self):
        for index, model in enumerate(("deepseek-flash", "gpt-6.2-sol")):
            with self.subTest(model=model):
                folder = self.root / f"provider-project-{index}"
                folder.mkdir()
                for path, source in intent.DEMO_FILES.items():
                    (folder / path).write_text(source, encoding="utf-8", newline="")
                original = self.finish(self.post("/import-folder", {"project_name": model, "path": str(folder)}))
                before = {p.name: p.read_bytes() for p in folder.iterdir()}
                provider = provider_for_model(model)
                self.workspace.set_key(provider + "-offline-generation-test-key", False, provider)
                preview = self.preview(original, mode="ai", model=model, max_cost_cny="10.00")
                self.assertEqual(200, preview.status_code, preview.text)
                self.assertTrue(preview.json()["generation_allowed"])
                reply = (intent.demo_response(dict(intent.DEMO_FILES)), usage_for_model(model, note="Offline mocked provider"))
                with patch("reviewdesk.generation_workflow.DeepSeekClient.complete", return_value=reply) as deepseek, \
                     patch("reviewdesk.generation_workflow.OpenAIClient.complete", return_value=reply) as openai:
                    proposal = self.finish(self.post("/generation/generate", {"preview_id": preview.json()["preview_id"]}))
                selected, other = (openai, deepseek) if provider == "openai" else (deepseek, openai)
                selected.assert_called_once()
                other.assert_not_called()
                self.assertEqual(model, selected.call_args.args[2])
                self.assertEqual("edits", selected.call_args.kwargs["list_field"])
                self.assertEqual(provider, proposal["usage"]["provider"])
                self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
                saved = self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"], "revision_id": original["revision_id"]}))
                self.assertEqual(set(intent.DEMO_FILES), set(saved["changed_paths"]))
                for edit in proposal["edits"]:
                    self.assertEqual(edit["after"], (folder / edit["path"]).read_text(encoding="utf-8"))
                    self.assertNotEqual(before[edit["path"]], (folder / edit["path"]).read_bytes())
                after = {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()}
                self.assertEqual([], intent.scan_requirements(after))
        self.network.assert_not_called()

    def test_no_requirement_and_unclosed_drafts_never_save_for_either_provider(self):
        folder, original = self.local_demo()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        opened = self.opened(original)
        base_draft = {key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}
        for model in ("deepseek-flash", "gpt-6.2-sol"):
            for content in ("def manually_written():\n    return 9\n", opened["content"] + "\n##\n# unfinished request\n"):
                with self.subTest(model=model, unclosed="unfinished" in content):
                    response = self.preview(original, [dict(base_draft, content=content)], mode="ai", model=model, max_cost_cny="0.20")
                    self.assertEqual(400, response.status_code, response.text)
                    self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
                    self.assertEqual(original["revision_id"], self.workspace.knowledge.get_project(original["project_id"])["latest_revision_id"])
        self.network.assert_not_called()

    def test_generation_defaults_to_ten_usd_and_accepts_lower_or_legacy_limits(self):
        original = self.demo()
        base = {"revision_id": original["revision_id"], "active_path": "controller.py",
                "mode": "ai", "model": "gpt-6.2-sol"}
        cases = [({}, Decimal("10")), ({"max_cost_usd": "1.25"}, Decimal("1.25")),
                 ({"max_cost_cny": "72"}, Decimal("10"))]
        for limits, expected in cases:
            with self.subTest(limits=limits):
                preview = self.post("/generation/preview", base | limits)
                self.assertEqual(200, preview.status_code, preview.text)
                body = preview.json()
                self.assertEqual("USD", body["budget_currency"])
                self.assertEqual(expected, Decimal(body["max_cost_usd"]))
                self.assertEqual(Decimal("7.20"), Decimal(body["budget_usd_to_cny"]))
                self.assertEqual((Decimal(body["estimated_cost_cny"]) / Decimal("7.20")).quantize(Decimal("0.00000001")),
                                 Decimal(body["estimated_cost_usd"]))
                self.assertTrue(body["generation_allowed"])
                self.assertEqual("", body["budget_error"])
                self.assertEqual(1, len(body["requirements"]))
        self.network.assert_not_called()

    def test_generation_rejects_above_ten_usd_and_ambiguous_currency_before_send(self):
        original = self.demo()
        base = {"revision_id": original["revision_id"], "active_path": "controller.py",
                "mode": "ai", "model": "gpt-6.2-sol"}
        cases = [{"max_cost_usd": "10.01"}, {"max_cost_usd": "NaN"}, {"max_cost_usd": "0"},
                 {"max_cost_usd": "Infinity"}, {"max_cost_cny": "72.01"},
                 {"max_cost_usd": "10", "max_cost_cny": "72"}]
        for limits in cases:
            with self.subTest(limits=limits):
                preview = self.post("/generation/preview", base | limits)
                self.assertEqual(200, preview.status_code, preview.text)
                body = preview.json()
                self.assertFalse(body["generation_allowed"])
                self.assertTrue(body["budget_error"])
                self.assertEqual(1, len(body["requirements"]))
                with patch.object(self.workspace, "key", side_effect=AssertionError("Budget rejection must precede key access")), \
                     patch.object(self.workspace, "submit", side_effect=AssertionError("Budget rejection must precede job submission")):
                    rejected = self.post("/generation/generate", {"preview_id": body["preview_id"]})
                self.assertEqual(400, rejected.status_code, rejected.text)
        self.network.assert_not_called()

    def test_generation_rechecks_estimated_cost_against_usd_ceiling_at_send(self):
        original = self.demo()
        base = {"revision_id": original["revision_id"], "active_path": "controller.py",
                "mode": "ai", "model": "gpt-6.2-sol", "max_cost_usd": "10"}
        preview = self.post("/generation/preview", base)
        self.assertEqual(200, preview.status_code, preview.text)
        self.assertTrue(preview.json()["generation_allowed"])
        with patch("reviewdesk.generation_workflow.review_estimate_cost", return_value=Decimal("72.01")), \
             patch.object(self.workspace, "key", side_effect=AssertionError("Repriced over-budget request must not read credentials")), \
             patch.object(self.workspace, "submit", side_effect=AssertionError("Repriced over-budget request must not start a job")):
            rejected = self.post("/generation/generate", {"preview_id": preview.json()["preview_id"]})
        self.assertEqual(400, rejected.status_code, rejected.text)
        self.assertIn("超过", rejected.json()["detail"])
        self.network.assert_not_called()

    def test_applied_generation_journal_and_notebook_survive_job_cleanup_and_restart(self):
        secret = "journal-local-secret-fixture-439"
        _, original = self.local_demo({"models.py": "\nPASSWORD = '" + secret + "'\n"})
        baseline = self.workspace.get_revision(original["revision_id"])
        endpoint = "/api/projects/" + original["project_id"] + "/journal"
        events_before = self.client.get(endpoint, headers=self.headers).json()["events"]
        self.assertFalse(any(event["kind"] == "generation" for event in events_before))
        response = intent.demo_response(dict(intent.DEMO_FILES))
        proposal, _ = self.ai_proposal(original, response)
        self.assertEqual(events_before, self.client.get(endpoint, headers=self.headers).json()["events"])

        result = self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"],
                                                           "revision_id": original["revision_id"]}))
        latest = self.workspace.get_revision(result["revision_id"])
        self.assertEqual(baseline, self.workspace.get_revision(original["revision_id"]))
        self.assertEqual(proposal["memory_after"], latest["program"]["generation_memory"])
        self.assertNotEqual(baseline["program"]["generation_memory"], latest["program"]["generation_memory"])
        self.assertEqual(latest["program"]["generation_memory"], result["memory"])
        metadata = latest["program"]["generation"]
        self.assertEqual(response["summary"], metadata["summary"])
        self.assertEqual(original["revision_id"], metadata["source_revision_id"])
        self.assertEqual(1, metadata["requirement_count"])
        self.assertEqual({"models.py", "result_view.py", "controller.py"}, set(metadata["changed_paths"]))
        self.assertEqual("deepseek-flash", metadata["model"])
        self.assertEqual("ai", metadata["mode"])
        self.assertEqual("python-compile-only", metadata["checked"])
        expected_requirements = [{key: block[key] for key in ("id", "path", "start_line", "end_line", "text")}
                                 for block in intent.scan_requirements(dict(intent.DEMO_FILES))]
        self.assertEqual(expected_requirements, metadata["requirements"])
        events = self.client.get(endpoint, headers=self.headers).json()["events"]
        generated = [event for event in events if event["kind"] == "generation"]
        self.assertEqual(1, len(generated))
        event = generated[0]
        self.assertEqual("应用需求生成", event["title"])
        self.assertEqual(result["revision_id"], event["revision_id"])
        self.assertEqual(3, event["file_count"])
        self.assertEqual(metadata["summary"], event["detail"])
        for key in ("source_revision_id", "requirement_count", "changed_paths", "requirements", "model", "mode", "checked"):
            self.assertEqual(metadata[key], event[key])
        self.assertNotIn(secret, json.dumps([latest, events], ensure_ascii=False))

        # The immutable version owns provenance; clearing completed jobs cannot erase it.
        with self.workspace.store.connect() as db:
            db.execute("DELETE FROM jobs WHERE kind IN ('generation', 'generation_apply')")
        retained = dict(event)
        retained.pop("job_id", None)
        self.assertEqual([retained], [item for item in self.client.get(endpoint, headers=self.headers).json()["events"]
                                     if item["kind"] == "generation"])

        opened = self.opened(result, "controller.py")
        request = {key: opened[key] for key in ("revision_id", "path", "expected_sha256", "disk_sha256")}
        request["content"] = opened["content"] + "\n\ndef after_generation_manual_save(value: str):\n    return value\n"
        saved = self.finish(self.post("/editor/save", request))
        ordinary = self.workspace.get_revision(saved["revision_id"])
        self.assertNotIn("generation", ordinary["program"])
        self.assertIn("after_generation_manual_save", ordinary["program"]["generation_memory"])
        self.assertEqual(baseline, self.workspace.get_revision(original["revision_id"]))

        with TestClient(create_app(self.root / "data", self.root / "web"), base_url="http://127.0.0.1") as restarted:
            headers = {"X-ReviewDesk-Token": restarted.get("/api/bootstrap").json()["token"]}
            restored = restarted.get(endpoint, headers=headers)
            self.assertEqual(200, restored.status_code, restored.text)
            self.assertEqual([retained], [item for item in restored.json()["events"] if item["kind"] == "generation"])
            note = restarted.get("/api/generation/notebook/" + saved["revision_id"], headers=headers)
            self.assertEqual(200, note.status_code, note.text)
            self.assertEqual(ordinary["program"]["generation_memory"], note.json()["memory"])
            self.assertEqual([], note.json()["requirements"])
            self.assertNotIn(secret, restored.text + note.text)
        self.network.assert_not_called()

    def test_legacy_generation_journal_recovers_paths_or_marks_them_unknown(self):
        original = self.demo()
        proposal = self.proposal(original)
        result = self.finish(self.post("/generation/apply", {"proposal_id": proposal["proposal_id"],
                                                           "revision_id": original["revision_id"]}))
        program = self.workspace.get_revision(result["revision_id"])["program"]
        program["generation"] = {key: program["generation"][key]
                                 for key in ("summary", "requirement_count", "source_revision_id", "checked")}
        with self.workspace.knowledge._connection(write=True) as db:
            db.execute("UPDATE revisions SET program_json = ? WHERE id = ?",
                       (json.dumps(program, ensure_ascii=False), result["revision_id"]))
        endpoint = "/api/projects/" + original["project_id"] + "/journal"
        response = self.client.get(endpoint, headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        entries = [event for event in response.json()["events"] if event["kind"] == "generation"]
        self.assertEqual(1, len(entries))
        self.assertEqual(set(intent.DEMO_FILES), set(entries[0]["changed_paths"]))
        self.assertEqual(original["revision_id"], entries[0]["source_revision_id"])
        with self.workspace.store.connect() as db:
            db.execute("DELETE FROM jobs WHERE kind = 'generation_apply'")
        response = self.client.get(endpoint, headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        entries = [event for event in response.json()["events"] if event["kind"] == "generation"]
        self.assertEqual(1, len(entries))
        self.assertIsNone(entries[0]["changed_paths"])
        self.assertEqual(1, entries[0]["requirement_count"])
        self.assertEqual(program["generation"]["summary"], entries[0]["detail"])
        self.network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
