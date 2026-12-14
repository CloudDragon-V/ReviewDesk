"""GEN061–GEN085：真实临时工作台、数据库与磁盘；仅网络响应及故障离线注入。"""

from dataclasses import asdict
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from reviewdesk import generation_workflow as generation
from reviewdesk import intent_precompile as intent
from reviewdesk.api import ApiError
from reviewdesk.providers import usage_for_model
from reviewdesk.workbench import Workbench


class GenerationWorkflowBoundaryTests(unittest.TestCase):
    """独立编号测试，不继承其他测试类，不调用真实凭据或付费服务。"""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="generation-boundary-")))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.network = self.enterContext(patch(
            "urllib.request.OpenerDirector.open", side_effect=AssertionError("禁止真实模型网络")))
        self.workspace = Workbench(self.root / "data")
        self.addCleanup(self.workspace.close)
        self.folder = self.root / "project"
        self.folder.mkdir()
        for path, content in intent.DEMO_FILES.items():
            (self.folder / path).write_text(content, encoding="utf-8", newline="")
        self.revision = self.finish(self.workspace.import_folder("生成边界测试", str(self.folder)))
        self.baseline = self.disk()

    def tearDown(self):
        self.network.assert_not_called()

    def finish(self, job_id, status="succeeded"):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.workspace.store.get_job(job_id)
            if job["status"] not in {"running", "queued"}:
                self.assertEqual(status, job["status"], job)
                return job["result"] if status == "succeeded" else job
            time.sleep(.01)
        self.fail(f"临时工作台任务未在20秒内结束：{job_id}")

    def disk(self):
        return {p.relative_to(self.folder).as_posix(): p.read_bytes()
                for p in self.folder.rglob("*") if p.is_file()}

    def job_ids(self):
        return {item["id"] for item in self.workspace.store.list_jobs()}

    def assert_baseline(self):
        self.assertEqual(self.baseline, self.disk())
        project = self.workspace.knowledge.get_project(self.revision["project_id"])
        self.assertEqual(self.revision["revision_id"], project["latest_revision_id"])
        self.assertEqual(1, len(self.workspace.knowledge.list_revisions(self.revision["project_id"])))

    def preview(self, **changes):
        options = dict(revision_id=self.revision["revision_id"], active_path="controller.py",
                       mode="demo", model="deepseek-flash", budget=24000)
        options.update(changes)
        return generation.preview_generation(self.workspace, **options)

    def ai_preview(self, model="deepseek-flash", **changes):
        provider = "openai" if model.startswith("gpt-") else "deepseek"
        self.workspace.set_key("offline-generation-fixture-key", False, provider)
        return self.preview(mode="ai", model=model, **changes)

    def receipt(self, model="deepseek-flash", actual=True):
        receipt = usage_for_model(model, note="离线网络回执夹具，非真实计费")
        if actual:
            receipt.actual = True
            receipt.prompt_tokens = 123
            receipt.completion_tokens = 45
            receipt.estimated_cost_cny = "0.001"
        return receipt

    def proposal(self, response=None, **preview_options):
        if response is None:
            preview = self.preview(**preview_options)
            return self.finish(generation.start_generation(self.workspace, preview["preview_id"]))
        preview = self.ai_preview(**preview_options)
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete",
                   return_value=(response, self.receipt())) as complete:
            proposal = self.finish(generation.start_generation(self.workspace, preview["preview_id"]))
        complete.assert_called_once()
        return proposal

    def apply(self, proposal, status="succeeded"):
        return self.finish(generation.apply_generation(
            self.workspace, proposal["proposal_id"], self.revision["revision_id"]), status)

    def saved_edit(self, path="models.py"):
        opened = self.workspace.open_editor(self.revision["revision_id"], path)
        request = {key: opened[key] for key in ("revision_id", "path", "expected_sha256", "disk_sha256")}
        request["content"] = opened["content"] + "\n# 手工保存的新版本\n"
        return self.finish(self.workspace.save_editor(request))

    def creation_response(self, path="catalog/items.py"):
        module = path[:-3].replace("/", ".")
        return {"summary": "离线夹具：新增数据模块并更新调用", "edits": [
            {"action": "create", "path": path, "old": "", "new": "VALUE = 20\n",
             "reason": "数据模块"},
            {"action": "replace", "path": "controller.py", "old": intent.DEMO_FILES["controller.py"],
             "new": f"from {module} import VALUE\n\ndef main():\n    return VALUE\n",
             "reason": "移除需求块并更新调用"}]}

    def test_GEN061_expired_preview_cannot_submit_or_change_state(self):
        """场景：预览已过十分钟；操作：提交；期望：拒绝且不新增任务、不写源码。"""
        preview = self.preview()
        self.workspace.previews[preview["preview_id"]]["created"] = time.monotonic() - 600
        jobs = self.job_ids()
        with self.assertRaisesRegex(ValueError, "过期"):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(jobs, self.job_ids())
        self.assert_baseline()

    def test_GEN062_input_preview_is_not_an_applicable_proposal(self):
        """场景：只有输入预览；操作：把预览ID用于应用；期望：拒绝且预览仍可正常生成。"""
        preview = self.preview()
        with self.assertRaises(ValueError):
            generation.apply_generation(self.workspace, preview["preview_id"], self.revision["revision_id"])
        proposal = self.finish(generation.start_generation(self.workspace, preview["preview_id"]))
        self.assertTrue(proposal["proposal_id"])
        self.assert_baseline()

    def test_GEN063_duplicate_submit_during_request_calls_model_once(self):
        """场景：首个请求尚未返回；操作：再次提交相同预览；期望：第二次拒绝且网络仅调用一次。"""
        preview = self.ai_preview()
        entered, release = threading.Event(), threading.Event()

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("测试同步等待超时")
            return intent.demo_response(dict(intent.DEMO_FILES)), self.receipt()

        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete", side_effect=blocked) as complete:
            job_id = generation.start_generation(self.workspace, preview["preview_id"])
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(ValueError):
                    generation.start_generation(self.workspace, preview["preview_id"])
            finally:
                release.set()
            self.finish(job_id)
        complete.assert_called_once()
        self.assertEqual(1, len([j for j in self.workspace.store.list_jobs() if j["kind"] == "generation"]))
        self.assert_baseline()

    def test_GEN064_saved_revision_invalidates_pending_preview(self):
        """场景：预览后手工保存新版本；操作：提交旧预览；期望：拒绝并保留新版本与旧快照。"""
        preview = self.preview()
        old = self.workspace.get_revision(self.revision["revision_id"])
        saved = self.saved_edit()
        jobs = self.job_ids()
        with self.assertRaises(ValueError):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(jobs, self.job_ids())
        self.assertEqual(old, self.workspace.get_revision(self.revision["revision_id"]))
        self.assertEqual(saved["revision_id"], self.workspace.knowledge.get_project(saved["project_id"])["latest_revision_id"])

    def test_GEN065_disk_change_before_send_is_preserved(self):
        """场景：预览后外部修改源码；操作：发送生成请求；期望：发送前拒绝且保留外部内容。"""
        preview = self.ai_preview()
        target = self.folder / "models.py"
        target.write_text("EXTERNAL = 1\n", encoding="utf-8")
        changed = self.disk()
        jobs = self.job_ids()
        with self.assertRaises(ValueError):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(changed, self.disk())
        self.assertEqual(jobs, self.job_ids())

    def test_GEN066_new_source_invalidates_frozen_inventory(self):
        """场景：预览后目录增加Python模块；操作：提交；期望：清单冲突被拒绝，不遗漏新模块继续生成。"""
        preview = self.ai_preview()
        (self.folder / "external.py").write_text("VALUE = 99\n", encoding="utf-8", newline="")
        jobs = self.job_ids()
        with self.assertRaisesRegex(ValueError, "清单"):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(jobs, self.job_ids())
        self.assertEqual(b"VALUE = 99\n", (self.folder / "external.py").read_bytes())

    def test_GEN067_queued_job_rechecks_source_before_model_call(self):
        """场景：生成任务排队后源码变化；操作：释放前序任务；期望：执行时再次校验，失败且不请求模型。"""
        preview = self.ai_preview()
        entered, release = threading.Event(), threading.Event()

        def blocker(job):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("测试同步等待超时")
            return {}

        blocking_id = self.workspace.submit("boundary_blocker", blocker)
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete") as complete:
            try:
                self.assertTrue(entered.wait(5))
                job_id = generation.start_generation(self.workspace, preview["preview_id"])
                (self.folder / "models.py").write_text("EXTERNAL = 2\n", encoding="utf-8", newline="")
            finally:
                release.set()
            self.finish(blocking_id)
            failed = self.finish(job_id, "failed")
        complete.assert_not_called()
        self.assertTrue(failed["error"])
        self.assertEqual("not_sent", failed["request_status"])
        self.assertEqual(b"EXTERNAL = 2\n", (self.folder / "models.py").read_bytes())

    def test_GEN068_failed_request_requires_fresh_preview_for_retry(self):
        """场景：模型请求失败；操作：重用预览再重新预览重试；期望：旧ID拒绝，新请求成功且无自动重发。"""
        preview = self.ai_preview()
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete",
                   side_effect=ApiError("network", "离线注入网络故障")) as failed_call:
            self.finish(generation.start_generation(self.workspace, preview["preview_id"]), "failed")
            with self.assertRaises(ValueError):
                generation.start_generation(self.workspace, preview["preview_id"])
        failed_call.assert_called_once()
        proposal = self.proposal(intent.demo_response(dict(intent.DEMO_FILES)))
        self.assertTrue(proposal["proposal_id"])
        self.assertEqual(2, len([j for j in self.workspace.store.list_jobs() if j["kind"] == "generation"]))
        self.assert_baseline()

    def test_GEN069_underfunded_preview_keeps_requirements_but_blocks_send(self):
        """场景：费用上限不足；操作：预览再发送；期望：需求仍可读、发送拒绝且不新增任务。"""
        preview = self.ai_preview(max_cost_usd="0.00000001")
        self.assertTrue(preview["requirements"])
        self.assertFalse(preview["generation_allowed"])
        self.assertTrue(preview["budget_error"])
        jobs = self.job_ids()
        with self.assertRaisesRegex(ValueError, "超过上限"):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(jobs, self.job_ids())
        self.assert_baseline()

    def test_GEN070_ambiguous_currency_cannot_bypass_send_gate(self):
        """场景：美元与人民币上限同时填写；操作：本地识别后发送；期望：展示预算错误并阻止提交。"""
        preview = self.ai_preview(max_cost_usd="1", max_cost_cny="7.2")
        self.assertTrue(preview["requirements"])
        self.assertFalse(preview["generation_allowed"])
        jobs = self.job_ids()
        with self.assertRaisesRegex(ValueError, "其中一种"):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(jobs, self.job_ids())

    def test_GEN071_provider_cannot_fall_back_to_other_provider_key(self):
        """场景：仅配置DeepSeek会话密钥但选择GPT；操作：发送；期望：缺少GPT密钥时拒绝且不跨提供方回退。"""
        self.workspace.set_key("offline-deepseek-only", False, "deepseek")
        preview = self.preview(mode="ai", model="gpt-5.4-mini")
        self.assertTrue(preview["generation_allowed"])
        jobs = self.job_ids()
        with self.assertRaisesRegex(ValueError, "API Key"):
            generation.start_generation(self.workspace, preview["preview_id"])
        self.assertEqual(jobs, self.job_ids())

    def test_GEN072_openai_route_retains_selected_model_and_receipt(self):
        """场景：选择GPT并配置相应密钥；操作：注入离线成功响应；期望：仅走GPT客户端且持久化其模型和回执。"""
        model = "gpt-5.4-mini"
        preview = self.ai_preview(model=model)
        receipt = self.receipt(model)
        with patch("reviewdesk.generation_workflow.OpenAIClient.complete", return_value=(
                intent.demo_response(dict(intent.DEMO_FILES)), receipt)) as complete, patch(
                "reviewdesk.generation_workflow.DeepSeekClient.complete") as other:
            job_id = generation.start_generation(self.workspace, preview["preview_id"])
            proposal = self.finish(job_id)
        complete.assert_called_once()
        other.assert_not_called()
        self.assertEqual(model, complete.call_args.args[2])
        self.assertEqual("edits", complete.call_args.kwargs["list_field"])
        self.assertEqual(asdict(receipt), proposal["usage"])
        self.assertEqual("response_received", self.workspace.store.get_job(job_id)["request_status"])
        self.assert_baseline()

    def test_GEN073_timeout_without_usage_is_unknown_not_free(self):
        """场景：网络超时且无回执；操作：生成；期望：任务失败、用量标为未知，不形成成功提案。"""
        preview = self.ai_preview()
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete",
                   side_effect=ApiError("timeout", "离线注入超时")):
            failed = self.finish(generation.start_generation(self.workspace, preview["preview_id"]), "failed")
        self.assertEqual("outcome_unknown", failed["request_status"])
        self.assertFalse(failed["usage"]["actual"])
        self.assertFalse(failed.get("result"))
        self.assertFalse(any(p["kind"] == "generation_proposal" for p in self.workspace.previews.values()))
        self.assert_baseline()

    def test_GEN074_truncated_response_preserves_returned_usage(self):
        """场景：模型输出截断但返回用量；操作：生成；期望：失败仍保留回执，源码和版本不变化。"""
        preview = self.ai_preview()
        receipt = self.receipt()
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete",
                   side_effect=ApiError("truncated", "离线注入输出截断", receipt)):
            failed = self.finish(generation.start_generation(self.workspace, preview["preview_id"]), "failed")
        self.assertEqual("failed_with_usage", failed["request_status"])
        self.assertEqual(asdict(receipt), failed["usage"])
        self.assertFalse(failed.get("result"))
        self.assert_baseline()

    def test_GEN075_invalid_model_edits_keep_receipt_and_fail_closed(self):
        """场景：模型返回空补丁而需求未实现；操作：生成；期望：本地校验失败、保留回执且无可应用提案。"""
        preview = self.ai_preview()
        receipt = self.receipt()
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete",
                   return_value=({"summary": "上下文不足", "edits": []}, receipt)):
            failed = self.finish(generation.start_generation(self.workspace, preview["preview_id"]), "failed")
        self.assertEqual("response_received", failed["request_status"])
        self.assertEqual(asdict(receipt), failed["usage"])
        self.assertFalse(any(p["kind"] == "generation_proposal" for p in self.workspace.previews.values()))
        self.assert_baseline()

    def test_GEN076_success_with_missing_usage_does_not_invent_actual_tokens(self):
        """场景：补丁有效但模型未提供用量；操作：生成成功提案；期望：提案和任务仍明确保留未知用量。"""
        preview = self.ai_preview()
        receipt = self.receipt(actual=False)
        with patch("reviewdesk.generation_workflow.DeepSeekClient.complete", return_value=(
                intent.demo_response(dict(intent.DEMO_FILES)), receipt)):
            job_id = generation.start_generation(self.workspace, preview["preview_id"])
            proposal = self.finish(job_id)
        self.assertFalse(proposal["usage"]["actual"])
        self.assertEqual(asdict(receipt), self.workspace.store.get_job(job_id)["usage"])
        self.assert_baseline()

    def test_GEN077_generation_does_not_apply_or_execute_source(self):
        """场景：项目带运行时写文件语句；操作：仅生成提案；期望：不执行源码、不改磁盘且不创建源码新版本。"""
        sentinel = self.root / "must-not-exist.txt"
        (self.folder / "probe.py").write_text(
            f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('executed')\n", encoding="utf-8")
        self.revision = self.finish(self.workspace.refresh_project(self.revision["project_id"]))
        before = self.disk()
        revisions = self.workspace.knowledge.list_revisions(self.revision["project_id"])
        proposal = self.proposal(intent.demo_response(dict(intent.DEMO_FILES)))
        self.assertTrue(proposal["edits"])
        self.assertFalse(sentinel.exists())
        self.assertEqual(before, self.disk())
        self.assertEqual(revisions, self.workspace.knowledge.list_revisions(self.revision["project_id"]))

    def test_GEN078_wrong_apply_revision_does_not_consume_valid_proposal(self):
        """场景：应用时传错版本ID；操作：先错后正确应用再重复；期望：错误不消耗提案，成功只产生一个新版本。"""
        proposal = self.proposal()
        with self.assertRaisesRegex(ValueError, "不属于"):
            generation.apply_generation(self.workspace, proposal["proposal_id"], "not-the-source-revision")
        self.assert_baseline()
        applied = self.apply(proposal)
        with self.assertRaises(ValueError):
            generation.apply_generation(self.workspace, proposal["proposal_id"], self.revision["revision_id"])
        self.assertEqual(2, len(self.workspace.knowledge.list_revisions(self.revision["project_id"])))
        self.assertEqual(applied["revision_id"], self.workspace.knowledge.get_project(applied["project_id"])["latest_revision_id"])

    def test_GEN079_manual_save_after_proposal_blocks_stale_apply(self):
        """场景：生成提案后另存手工改动；操作：应用旧提案；期望：拒绝覆盖新版本并保留原历史快照。"""
        proposal = self.proposal()
        old = self.workspace.get_revision(self.revision["revision_id"])
        saved = self.saved_edit()
        current = self.disk()
        with self.assertRaises(ValueError):
            generation.apply_generation(self.workspace, proposal["proposal_id"], self.revision["revision_id"])
        self.assertEqual(current, self.disk())
        self.assertEqual(old, self.workspace.get_revision(self.revision["revision_id"]))
        self.assertEqual(saved["revision_id"], self.workspace.knowledge.get_project(saved["project_id"])["latest_revision_id"])

    def test_GEN080_external_change_to_unpatched_file_blocks_apply(self):
        """场景：模型未修改的文件被外部改写；操作：应用提案；期望：整项目冻结检查拒绝应用且保留外部内容。"""
        (self.folder / "untouched.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.revision = self.finish(self.workspace.refresh_project(self.revision["project_id"]))
        proposal = self.proposal(intent.demo_response(dict(intent.DEMO_FILES)))
        self.assertNotIn("untouched.py", {e["path"] for e in proposal["edits"]})
        (self.folder / "untouched.py").write_text("VALUE = 2\n", encoding="utf-8")
        before = self.disk()
        with self.assertRaises(ValueError):
            generation.apply_generation(self.workspace, proposal["proposal_id"], self.revision["revision_id"])
        self.assertEqual(before, self.disk())
        self.assertEqual(self.revision["revision_id"], self.workspace.knowledge.get_project(self.revision["project_id"])["latest_revision_id"])

    def test_GEN081_second_write_failure_restores_files_and_database(self):
        """场景：多文件应用的第二次写入失败；操作：注入磁盘故障；期望：首个文件回滚且数据库不发布半成品版本。"""
        proposal = self.proposal()
        replace = generation._replace_file
        calls = []

        def fail_second(target, data, mode):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("离线注入第二文件写入失败")
            return replace(target, data, mode)

        with patch("reviewdesk.generation_workflow._replace_file", side_effect=fail_second):
            failed = self.apply(proposal, "failed")
        self.assertIn("第二文件", failed["error"])
        # Rollback may restore the original handle instead of rewriting its bytes.
        self.assertGreaterEqual(len(calls), 2)
        self.assert_baseline()

    def test_GEN082_new_nested_module_is_rolled_back_on_later_failure(self):
        """场景：新目录模块已创建后旧文件写入失败；操作：应用；期望：撤销新文件和空目录，旧源码与版本不变。"""
        proposal = self.proposal(self.creation_response())
        with patch("reviewdesk.generation_workflow._replace_file",
                   side_effect=OSError("离线注入旧文件写入失败")):
            self.apply(proposal, "failed")
        self.assertFalse((self.folder / "catalog").exists())
        self.assert_baseline()

    def test_GEN083_racing_new_destination_preserves_external_writer(self):
        """场景：创建第二模块时外部抢先占用路径；操作：应用；期望：保留外部文件并撤销已创建的首个模块。"""
        response = self.creation_response("items.py")
        response["edits"].append({"action": "create", "path": "other.py", "old": "",
                                  "new": "VALUE = 2\n", "reason": "第二模块"})
        proposal = self.proposal(response)
        publish = generation._publish_new_file

        def race(target, data):
            if target.name == "other.py":
                target.write_text("EXTERNAL = True\n", encoding="utf-8", newline="")
            return publish(target, data)

        with patch("reviewdesk.generation_workflow._publish_new_file", side_effect=race):
            self.apply(proposal, "failed")
        self.assertFalse((self.folder / "items.py").exists())
        self.assertEqual(b"EXTERNAL = True\n", (self.folder / "other.py").read_bytes())
        self.assertEqual({**self.baseline, "other.py": b"EXTERNAL = True\n"}, self.disk())
        self.assertEqual(1, len(self.workspace.knowledge.list_revisions(self.revision["project_id"])))

    def test_GEN084_unrelated_draft_and_new_module_commit_together(self):
        """场景：手写草稿与模型新模块并存；操作：先预览再应用；期望：草稿可见、统一提交且历史快照保持不变。"""
        old = self.workspace.get_revision(self.revision["revision_id"])
        opened = self.workspace.open_editor(self.revision["revision_id"], "models.py")
        draft = {key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}
        draft["content"] += "\ndef manually_added():\n    return 8\n"
        proposal = self.proposal(self.creation_response(), drafts=[draft])
        edits = {e["path"]: e for e in proposal["edits"]}
        self.assertIn("manually_added", edits["models.py"]["after"])
        self.assertEqual("create", edits["catalog/items.py"]["action"])
        self.assert_baseline()
        result = self.apply(proposal)
        self.assertEqual({"models.py", "controller.py", "catalog/items.py"}, set(result["changed_paths"]))
        self.assertEqual(["catalog/items.py"], result["created_paths"])
        self.assertIn("manually_added", (self.folder / "models.py").read_text(encoding="utf-8"))
        self.assertEqual("VALUE = 20\n", (self.folder / "catalog/items.py").read_text(encoding="utf-8"))
        self.assertEqual(old, self.workspace.get_revision(self.revision["revision_id"]))

    def test_GEN085_generation_journal_survives_job_cleanup_and_restart(self):
        """场景：生成已应用且清理任务后重启；操作：重读日记与记事本；期望：来源仍保留，同版本记事本与已保存内容一致。"""
        proposal = self.proposal(self.creation_response())
        self.assertFalse(any(e["kind"] == "generation" for e in
                             self.workspace.project_journal(self.revision["project_id"])["events"]))
        result = self.apply(proposal)
        revision = self.workspace.get_revision(result["revision_id"])
        metadata = revision["program"]["generation"]
        self.assertEqual("python-compile-only", metadata["checked"])
        self.assertEqual(self.revision["revision_id"], metadata["source_revision_id"])
        self.assertEqual("deepseek-flash", metadata["model"])
        with self.workspace.store.connect() as db:
            db.execute("DELETE FROM jobs WHERE kind IN ('generation', 'generation_apply')")
        self.workspace.close()
        restarted = Workbench(self.root / "data")
        self.addCleanup(restarted.close)
        events = [e for e in restarted.project_journal(result["project_id"])["events"] if e["kind"] == "generation"]
        self.assertEqual(1, len(events))
        self.assertEqual(result["revision_id"], events[0]["revision_id"])
        self.assertEqual(metadata["requirements"], events[0]["requirements"])
        self.assertIn("catalog/items.py", events[0]["changed_paths"])
        restored = restarted.get_revision(result["revision_id"])
        self.assertEqual(["catalog/items.py"], restored["program"]["generation"]["created_paths"])
        self.assertEqual("python-compile-only", events[0]["checked"])
        notebook = generation.notebook(restarted, result["revision_id"])
        self.assertEqual([], notebook["requirements"])
        # 约定来源：其它/需求规则目录/需求块生成与最小记事本.md:49，
        # “由当前版本的源码确定性提取”且“随版本保存；旧版本保持旧记事本”。
        # 已复现：保存时新增模块列在末尾，数据库按路径排序后重建却列在首位。
        # 因此保留整段一致性断言，不用排序归一化掩盖同版本内容不一致。
        self.assertEqual(revision["program"]["generation_memory"], notebook["memory"])
        self.assertIn("catalog/items.py", notebook["memory"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
