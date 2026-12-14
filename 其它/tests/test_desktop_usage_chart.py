"""Synthetic local billing receipts, including interrupted and unpriced requests."""

import json
import tempfile
import time
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from reviewdesk import generation_workflow
from reviewdesk.api import ApiError
from reviewdesk.editor_chat import editor_reply, prepare_editor_request
from reviewdesk.intent_precompile import DEMO_FILES, demo_response
from reviewdesk.models import Usage
from reviewdesk.usage_chart import weekly_usage
from reviewdesk.workbench import Workbench

MONDAY = date(2025, 12, 29)
DEEPSEEK = "deepseek-flash"
GPT = "gpt-6.2-sol"


def timestamp(offset, *, end=False):
    """Build local midnight boundaries, then store them exactly as UTC receipts."""
    day = MONDAY + timedelta(days=offset)
    clock = datetime.max.time() if end else datetime.min.time()
    return datetime.combine(day, clock).astimezone(UTC).isoformat()


class DesktopUsageChartTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        network = self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline")))
        self.addCleanup(network.assert_not_called)
        self.work = Workbench(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.addCleanup(self.work.close)
        self.store = self.work.store

    def record(self, kind, offset, status="response_received", *, end=False, **values):
        identifier = self.store.create_job(kind)
        usage = {"model": DEEPSEEK, "actual": True, "prompt_tokens": 15, "completion_tokens": 4,
                 "estimated_cost_cny": "0.10", "recorded_at": timestamp(offset, end=end), **values}
        self.store.record_usage(identifier, "submitted", {"actual": False})
        self.store.record_usage(identifier, status, usage)
        # A duplicate result/usage in the task must not be interpreted as a separate bill.
        self.store.update_job(identifier, "succeeded", 100, "fixture", {"usage": usage})
        return identifier

    def test_week_boundaries_model_filter_and_decimal_totals(self):
        self.record("manual", -1, end=True, model="deepseek-v4-pro")
        self.record("review", 0)
        self.record("generation", 0, model=GPT, provider="openai", estimated_cost_cny="0.20", estimated_cost_usd="0.03")
        self.record("rewrite", 6, "failed_with_usage", end=True, estimated_cost_cny="0.00000001")
        self.record("chat", 7)
        result = weekly_usage(self.work, MONDAY + timedelta(days=4))
        self.assertEqual("2025-12-29", result["monday"])
        self.assertEqual("2025-12-28", result["earliest"])
        self.assertEqual(sorted([GPT, DEEPSEEK, "deepseek-v4-pro"]), result["models"])
        self.assertEqual([(MONDAY + timedelta(days=i)).isoformat() for i in range(7)],
                         [day["date"] for day in result["days"]])
        self.assertEqual([2, 0, 0, 0, 0, 0, 1], [day["count"] for day in result["days"]])
        self.assertEqual("0.30", result["days"][0]["cny"])
        self.assertIsNone(result["days"][1]["tokens"])
        self.assertEqual({"count": 3, "input": 45, "output": 12, "tokens": 57, "cny": "0.30000001",
                          "usd": "0.03", "unknown_usage": 0, "unknown_price": 0}, result["total"])
        filtered = weekly_usage(self.work, MONDAY, DEEPSEEK)
        self.assertEqual(result["models"], filtered["models"])
        self.assertEqual(2, filtered["total"]["count"])
        self.assertIsNone(filtered["total"]["usd"])
        self.assertEqual(1, weekly_usage(self.work, MONDAY + timedelta(days=7))["total"]["count"])

    def test_missing_usage_and_unknown_price_preserve_known_subtotals(self):
        self.record("generation", 1, "submitted", actual=False, estimated_cost_cny="0")
        self.record("chat", 1, "outcome_unknown", actual=False, estimated_cost_cny="999")
        self.record("review", 2, estimated_cost_cny="未知")
        self.record("review", 2, prompt_tokens=True, estimated_cost_cny="3")
        self.record("review", 3, estimated_cost_cny="0", prompt_tokens=0, completion_tokens=0)
        self.record("generation", 3, estimated_cost_cny="NaN", estimated_cost_usd="-1")
        self.record("chat", 4, estimated_cost_cny="1e999999")
        result = weekly_usage(self.work, MONDAY)
        self.assertEqual(3, result["total"]["unknown_usage"])
        self.assertEqual(3, result["total"]["unknown_price"])
        self.assertEqual(57, result["total"]["tokens"])
        self.assertEqual("0", result["total"]["cny"])
        self.assertIsNone(result["total"]["usd"])
        self.assertIsNone(result["days"][1]["tokens"])
        self.assertIsNone(result["days"][1]["cny"])
        self.assertEqual(19, result["days"][2]["tokens"])
        self.assertIsNone(result["days"][2]["cny"])

    def test_local_tasks_demo_and_ollama_do_not_create_cloud_totals(self):
        self.store.create_job("review")
        self.store.create_job("generation")
        self.record("generation", 0, "not_sent")
        self.record("generation", 0, model="local:7b", provider="ollama")
        result = weekly_usage(self.work, MONDAY)
        self.assertEqual([], result["models"])
        self.assertIsNone(result["earliest"])
        self.assertEqual(0, result["total"]["count"])
        self.assertIsNone(result["total"]["cny"])
        self.assertEqual(7, len(result["days"]))

    def test_calendar_reads_only_selected_week_and_updates_after_late_receipt(self):
        from reviewdesk import usage_chart
        job = self.record('review', -30, actual=False)
        self.record('chat', 1)
        self.assertEqual(1, weekly_usage(self.work, MONDAY)['total']['count'])
        with patch.object(usage_chart, '_receipt', wraps=usage_chart._receipt) as decode:
            self.assertEqual(1, weekly_usage(self.work, MONDAY)['total']['count'])
            self.assertEqual(1, decode.call_count)
        self.store.record_usage(job, 'response_received', {'model': GPT, 'recorded_at': timestamp(2)})
        self.assertEqual(1, weekly_usage(self.work, MONDAY, GPT)['total']['count'])
        self.assertEqual(2, weekly_usage(self.work, MONDAY)['total']['count'])
        with self.store.connect() as db:
            db.execute("DELETE FROM usage_receipts WHERE job_id=?", (job,))
        self.assertNotIn(GPT, weekly_usage(self.work, MONDAY)['models'])

    def test_calendar_backfills_legacy_rows_and_tracks_out_of_band_updates(self):
        from reviewdesk.workbench_store import WorkbenchStore
        with self.store.connect() as db:
            db.executemany("INSERT INTO usage_receipts VALUES(?,?,?,?)", [
                (f"legacy-{i}", "submitted", "{}", timestamp(0)) for i in range(520)])
            db.execute("DELETE FROM receipt_calendar")
        WorkbenchStore(self.work.directory)
        self.assertEqual(520, weekly_usage(self.work, MONDAY)['total']['count'])
        with self.store.connect() as db:
            db.execute("UPDATE usage_receipts SET status='not_sent' WHERE job_id='legacy-7'")
        self.assertEqual(519, weekly_usage(self.work, MONDAY)['total']['count'])

    def test_all_receipts_including_deleted_project_history_without_reading_job_results(self):
        with self.store.connect() as db:
            usage = json.dumps({"actual": True, "model": GPT, "prompt_tokens": 1, "completion_tokens": 2,
                                "estimated_cost_cny": "0.01", "note": "private-fixture"})
            db.executemany("INSERT INTO usage_receipts VALUES(?,?,?,?)", [
                (f"archived-{i}", "response_received", usage, timestamp(5)) for i in range(160)])
            db.execute("INSERT INTO usage_receipts VALUES(?,?,?,?)", ("damaged", "submitted", "{", timestamp(5)))
        with patch.object(self.store, "list_jobs", side_effect=AssertionError("Do not fetch job results")):
            result = weekly_usage(self.work, MONDAY)
        self.assertEqual(161, result["total"]["count"])
        self.assertEqual(1, result["total"]["unknown_usage"])
        self.assertEqual("1.60", result["total"]["cny"])
        self.assertNotIn("private-fixture", json.dumps(result))

    def test_chat_records_usage_only_for_confirmed_sends_without_persisting_text(self):
        args = {"path": "private-name.py", "content": "private-source", "history": [],
                "question": "private-question", "model": DEEPSEEK, "uncapped": True, "max_cost_cny": None}
        with self.assertRaises(ValueError):
            editor_reply(self.work, **args)
        self.work.set_key("private-credential", False)
        prepare_editor_request(self.work, **args)
        self.assertEqual([], self.store.list_jobs())
        receipt = Usage(actual=True, prompt_tokens=10, completion_tokens=5, estimated_cost_cny="0.07",
                        recorded_at=timestamp(0), note="private-note")
        replies = [("private-answer", receipt), ApiError("format", "private-error", receipt),
                   ApiError("timeout", "private-timeout")]
        with patch("reviewdesk.api.DeepSeekClient.chat", side_effect=replies) as send:
            self.assertEqual("private-answer", editor_reply(self.work, **args)["reply"])
            with self.assertRaises(ApiError):
                editor_reply(self.work, **args)
            with self.assertRaises(ApiError):
                editor_reply(self.work, **args)
            self.assertEqual(3, send.call_count)
        jobs = self.store.list_jobs()
        self.assertEqual(3, len(jobs))
        self.assertEqual({"response_received", "failed_with_usage", "outcome_unknown"},
                         {job["request_status"] for job in jobs})
        self.assertNotIn("private-", json.dumps(jobs))
        total = weekly_usage(self.work, MONDAY)["total"]
        self.assertEqual("0.14", total["cny"])
        self.assertEqual(30, total["tokens"])

    def test_review_generation_and_apply_count_only_two_model_requests(self):
        def finish(identifier):
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                job = self.store.get_job(identifier)
                if job["status"] not in {"queued", "running"}:
                    self.assertEqual("succeeded", job["status"], job)
                    return job["result"]
                time.sleep(.01)
            self.fail("Temporary Workbench job timed out")

        self.work.set_key("offline-only", False)
        files = [{"path": path, "content": code} for path, code in DEMO_FILES.items()]
        revision = finish(self.work.import_files("临时测试", files))["revision_id"]
        request = {"revision_id": revision, "model": DEEPSEEK, "use_ruff": False, "use_ai": True, "max_cost_cny": None}
        review = self.work.preview_review(request)
        preview = generation_workflow.preview_generation(self.work, revision_id=revision, uncapped=True)
        self.assertEqual(0, weekly_usage(self.work, MONDAY)["total"]["count"])
        receipt = Usage(actual=True, model=DEEPSEEK, prompt_tokens=20, completion_tokens=5,
                        estimated_cost_cny="0.06", recorded_at=timestamp(4))
        replies = [({"findings": []}, receipt), (demo_response(DEMO_FILES), receipt)]
        with patch("reviewdesk.api.DeepSeekClient.complete", side_effect=replies) as send:
            finish(self.work.generate_review(dict(request, preview_id=review["preview_id"])))
            proposal = finish(generation_workflow.start_generation(self.work, preview["preview_id"]))
            finish(generation_workflow.apply_generation(self.work, proposal["proposal_id"], revision))
            self.assertEqual(2, send.call_count)
        total = weekly_usage(self.work, MONDAY, DEEPSEEK)["total"]
        self.assertEqual(2, total["count"])
        self.assertEqual("0.12", total["cny"])
        self.assertEqual(50, total["tokens"])
