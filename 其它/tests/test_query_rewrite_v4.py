"""Query-only expansion, preview confirmation and persisted separate receipts."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from reviewdesk.api import ApiError
from reviewdesk.models import Usage
from reviewdesk.query_rewrite import preview_query, rewrite_query
from reviewdesk.workbench import Workbench


class RewriteTests(unittest.TestCase):
    def test_question_only_and_budget(self):
        with self.assertRaisesRegex(ValueError, "超过"):
            preview_query("如何保存结果", "deepseek-flash", "0.000001")
        prepared = preview_query(" 如何保存结果 ", "deepseek-flash", "0.20")
        with patch("reviewdesk.query_rewrite.DeepSeekClient") as client:
            usage = Usage(model="deepseek-flash", actual=True)
            client.return_value.complete.return_value = ({"groups": ["write database", "write database", "中文"]}, usage)
            groups, result_usage = rewrite_query(prepared, "fixture")
            self.assertEqual(groups, ["write database"])
            self.assertIs(result_usage, usage)
            self.assertEqual(client.return_value.complete.call_args.args[1], "如何保存结果")
            client.return_value.complete.return_value = ({"groups": [" "]}, usage)
            with self.assertRaises(ApiError) as caught:
                rewrite_query(prepared, "fixture")
            self.assertIs(caught.exception.usage, usage)

    def test_confirm_once_and_failure_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            workbench = Workbench(Path(directory))
            try:
                workbench.session_key = "fixture"
                preview = workbench.preview_rewrite("谁保存订单", "deepseek-flash", "0.20")
                with patch("reviewdesk.query_rewrite.rewrite_query", side_effect=ApiError("timeout", "用量未知")) as send:
                    identifier = workbench.start_rewrite(preview["preview_id"])
                    for _ in range(200):
                        job = workbench.store.get_job(identifier)
                        if job["status"] == "failed":
                            break
                        time.sleep(.01)
                    self.assertEqual(job["status"], "failed")
                    self.assertEqual(job["request_status"], "outcome_unknown")
                    with self.assertRaises(ValueError):
                        workbench.start_rewrite(preview["preview_id"])
                    send.assert_called_once()
            finally:
                workbench.close()
