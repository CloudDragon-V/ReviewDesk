"""Review workflow integration on real temporary SQLite; paid calls remain mocked."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from reviewdesk.api import ApiError
from reviewdesk.models import SourceFile, Usage
from reviewdesk.review_store import ReviewStore
from reviewdesk.review_workflow import ReviewWorkflow
from reviewdesk.ruff_adapter import check_sources, ruff_executable
from reviewdesk.service import ReviewService
from reviewdesk.workbench import Workbench

ReviewWorkbench = Workbench if issubclass(Workbench, ReviewWorkflow) else type(
    "ReviewWorkbench", (ReviewWorkflow, Workbench), {})


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.credentials = patch("reviewdesk.storage.CredentialStore.get_key", return_value="")
        self.credentials.start()
        self.workbench = ReviewWorkbench(self.root)
        self.revision = self.finished(self.workbench.import_files("Review test", [
            {"path": "demo.py", "content": "def run(text, items=[]):\n    return eval(text)\n"},
            {"path": "other.py", "content": "value = 2\n"}]))["revision_id"]
        self.request = {"revision_id": self.revision, "use_ruff": False}

    def tearDown(self):
        self.workbench.close()
        self.credentials.stop()
        self.temp.cleanup()

    def finished(self, identifier):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.workbench.store.get_job(identifier)
            if job["status"] not in {"queued", "running"}:
                self.assertEqual(job["status"], "succeeded", job)
                return job["result"]
            time.sleep(.01)
        self.fail("review task timed out")

    def ai_request(self):
        self.workbench.session_key = "test-only-key"
        preview = self.workbench.preview_review(self.request)
        return self.request | {"use_ai": True, "preview_id": preview["preview_id"]}, preview

    def test_local_report_status_persistence_export_and_deletion(self):
        with patch("reviewdesk.service.DeepSeekClient") as client:
            result = self.finished(self.workbench.generate_review(self.request))
        client.assert_not_called()
        report_id = result["review_id"]
        report = self.workbench.get_review(report_id)
        self.assertEqual(report["report"]["mode"], "local")
        self.assertGreater(len(report["report"]["findings"]), 0)
        self.workbench.update_finding(report_id, 0, "accepted")
        self.assertEqual(ReviewStore(self.root / "reviews.db").get(report_id)["report"]["findings"][0]["status"], "accepted")
        data = json.loads(self.workbench.review_download(report_id, "json"))
        self.assertEqual(data["findings"][0]["status"], "accepted")
        self.assertIn("accepted", self.workbench.review_download(report_id, "md"))
        self.assertEqual(self.workbench.list_reviews(self.revision)[0]["id"], report_id)
        for index, status in [(-1, "new"), (999, "accepted"), (True, "ignored"), (0, "fixed")]:
            with self.assertRaises(ValueError):
                self.workbench.update_finding(report_id, index, status)
        self.workbench.delete_revision_reviews([self.revision])
        self.assertEqual(self.workbench.list_reviews(self.revision), [])
        with self.assertRaises(ValueError):
            self.workbench.get_review(report_id)

    def test_ai_uses_exact_preview_rejects_unproven_findings_and_replay(self):
        request, preview = self.ai_request()
        candidate = {"path": "demo.py", "start_line": 2, "end_line": 2, "category": "correctness",
                     "severity": "high", "confidence": .9, "title": "执行外部输入",
                     "evidence": "eval(text)", "recommendation": "避免执行未经验证的数据。"}
        payload = {"findings": [candidate, candidate | {"path": "missing.py"}], "limitations": []}
        usage = Usage(model="deepseek-flash", actual=True, prompt_tokens=100, completion_tokens=30)
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=(payload, usage)) as complete:
            job_id = self.workbench.generate_review(request)
            result = self.finished(job_id)
            self.assertEqual(complete.call_args.args[1], preview["context"])
            with self.assertRaises(ValueError):
                self.workbench.generate_review(request)
            self.assertEqual(complete.call_count, 1)
        report = self.workbench.get_review(result["review_id"])["report"]
        self.assertEqual(report["mode"], "hybrid")
        self.assertEqual(sum(item["source"] == "llm" for item in report["findings"]), 1)
        self.assertTrue(any("拒绝" in text for text in report["limitations"]))
        job = self.workbench.store.get_job(job_id)
        self.assertEqual(job["request_status"], "response_received")
        self.assertEqual(job["usage"]["prompt_tokens"], 100)

    def test_timeout_preserves_local_report_and_unknown_billing(self):
        request, _ = self.ai_request()
        with patch("reviewdesk.service.DeepSeekClient.complete", side_effect=ApiError("timeout", "超时")):
            job_id = self.workbench.generate_review(request)
            result = self.finished(job_id)
        report = self.workbench.get_review(result["review_id"])["report"]
        self.assertEqual(report["mode"], "partial")
        self.assertTrue(report["findings"])
        self.assertEqual(self.workbench.store.get_job(job_id)["request_status"], "outcome_unknown")
        self.assertIn("估算费用：未知", self.workbench.review_download(result["review_id"], "md"))

    def test_format_failure_retains_returned_usage(self):
        request, _ = self.ai_request()
        usage = Usage(actual=True, prompt_tokens=91, completion_tokens=22)
        with patch("reviewdesk.service.DeepSeekClient.complete", side_effect=ApiError("format", "截断", usage)):
            job_id = self.workbench.generate_review(request)
            result = self.finished(job_id)
        self.assertEqual(self.workbench.get_review(result["review_id"])["report"]["usage"]["completion_tokens"], 22)
        self.assertEqual(self.workbench.store.get_job(job_id)["request_status"], "failed_with_usage")

    def test_cost_invalid_preview_kind_expiration_and_changed_parameters_never_send(self):
        with patch("reviewdesk.service.DeepSeekClient") as client:
            with self.assertRaises(ValueError):
                self.workbench.preview_review(self.request | {"max_cost_cny": "0.000001"})
            request, preview = self.ai_request()
            for change in ({"paths": ["demo.py"]}, {"budget": 7000}, {"category": "redundancy"}):
                with self.assertRaises(ValueError):
                    self.workbench.generate_review(request | change)
            stored = self.workbench.previews[preview["preview_id"]]
            stored["kind"] = "manual"
            with self.assertRaises(ValueError):
                self.workbench.generate_review(request)
            stored["kind"] = "review"
            stored["created"] -= 601
            with self.assertRaises(ValueError):
                self.workbench.generate_review(request)
        client.assert_not_called()

    def test_failed_submission_does_not_consume_confirmation(self):
        request, preview = self.ai_request()
        with patch.object(self.workbench, "submit", side_effect=ValueError("queue full")):
            with self.assertRaises(ValueError):
                self.workbench.generate_review(request)
        self.assertIn(preview["preview_id"], self.workbench.previews)

    def test_scope_is_reflected_in_report_and_preview(self):
        request = self.request | {"paths": ["demo.py"]}
        preview = self.workbench.preview_review(request)
        self.assertEqual(preview["files"], ["demo.py"])
        result = self.finished(self.workbench.generate_review(request))
        report = self.workbench.get_review(result["review_id"])["report"]
        self.assertEqual(report["file_count"], 1)
        self.assertEqual(set(report["source_hashes"]), {"demo.py"})
        with self.assertRaises(ValueError):
            self.workbench.preview_review(self.request | {"paths": ["ghost.py"]})

    def test_forged_prepared_context_rejected_before_call(self):
        service = ReviewService(persist=False)
        analysis = service.analyze_code("value=1\n")
        context = deepcopy(service.preview(analysis))
        context.text += "forged extra source"
        with patch("reviewdesk.service.DeepSeekClient") as client, self.assertRaises(ValueError):
            service.review(analysis, "test", use_api=True, api_key="test", prepared_context=context)
        client.assert_not_called()


class RuffAdapterTests(unittest.TestCase):
    @unittest.skipUnless(ruff_executable(), "Ruff is optional outside the packaged environment")
    def test_ruff_preserves_physical_lines_and_exact_evidence(self):
        for newline in ("\n", "\r\n"):
            for extra in ("", "y = 2" + newline):
                with self.subTest(newline=newline, extra=extra):
                    content = f"x = 1{newline}print(missing){newline}{extra}"
                    findings, notes = check_sources([SourceFile("main.py", content)])
                    self.assertEqual(notes, [])
                    self.assertEqual([(f.rule_id, f.start_line, f.end_line, f.evidence) for f in findings],
                                     [("F821", 2, 2, "print(missing)")])

    def test_absent_binary_explicitly_falls_back(self):
        with patch("reviewdesk.ruff_adapter.ruff_executable", return_value=None):
            findings, notes = check_sources([SourceFile("a.py", "value=unknown\n")])
        self.assertEqual(findings, [])
        self.assertIn("未安装", notes[0])

    @unittest.skipUnless(ruff_executable(), "Ruff is optional outside the packaged environment")
    def test_real_ruff_finds_undefined_name_without_executing_or_modifying_source(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "must-not-exist.txt"
            content = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\nvalue = missing_name\n"
            source = SourceFile("demo.py", content)
            findings, notes = check_sources([source])
            self.assertFalse(marker.exists())
            self.assertEqual(source.content, content)
        self.assertTrue(any(item.rule_id == "F821" and item.start_line == 3 for item in findings), notes)
        self.assertTrue(all(item.source == "ruff" for item in findings))


if __name__ == "__main__":
    unittest.main()
