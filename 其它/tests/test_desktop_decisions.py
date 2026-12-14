"""Decisions API transport and answer checks use mocked bytes only."""

import io
import json
import unittest
import urllib.error
import urllib.request
from decimal import Decimal
from email.message import Message
from unittest.mock import patch

from reviewdesk import openai_decisions as decisions

_KEY = "unit_test_placeholder"
_OPTIONS = ["保留 JSON", "改用 CSV"]


def _choice() -> dict:
    return {"type": "choice", "choice": _OPTIONS[0], "confidence": .75, "probabilities": [
        {"value": _OPTIONS[1], "probability": .2}, {"value": _OPTIONS[0], "probability": .8}]}


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.transport = self.enterContext(patch("urllib.request.OpenerDirector.open", autospec=True))
        self.usage = {"input_tokens": 100, "output_tokens": 8, "total_tokens": 108,
                      "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10}}

    def supply(self, *answers, **fields):
        response = {"model": decisions.MODEL, "usage": self.usage, "answers": answers, **fields}
        self.transport.return_value = io.BytesIO(json.dumps(response).encode())

    def request(self):
        opener, req = self.transport.call_args.args
        self.assertEqual(req.full_url, "https://api.openai.com/v1/decisions")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + _KEY)
        self.assertEqual(self.transport.call_args.kwargs["timeout"], 45)
        redirect = next(h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
        self.assertIsNone(redirect.redirect_request(req, None, 302, "redirect", {}, "https://example.org/"))
        self.assertNotIn(_KEY.encode(), req.data)
        return json.loads(req.data)

    def test_choice_only_known_fields_and_input_only_rates(self):
        self.supply(dict(_choice(), arbitrary=_KEY))
        result = decisions.decide(_KEY, "保存文具清单", _OPTIONS, "优先保留嵌套数据")
        self.assertEqual({"model": "gpt-6-luna", "input": "保存文具清单", "questions": [
            {"type": "choice", "instructions": "优先保留嵌套数据", "choices": [{"value": v} for v in _OPTIONS]}]},
            self.request())
        self.assertEqual("保留 JSON", result["choice"])
        self.assertEqual(.75, result["confidence"])
        self.assertEqual([.8, .2], [row["probability"] for row in result["probabilities"]])
        self.assertNotIn(_KEY, str(result))
        usage = result["usage"]
        self.assertTrue(usage["actual"])
        self.assertEqual(("openai", 100, 8), (usage["provider"], usage["prompt_tokens"], usage["completion_tokens"]))
        # 70 ordinary inputs, 20 cache hits, 10 cache writes, no output charge.
        self.assertEqual(Decimal("0.00000845"), Decimal(usage["estimated_cost_usd"]))
        self.assertEqual(Decimal("0.00006084"), Decimal(usage["estimated_cost_cny"]))

    def test_predicate_and_score(self):
        self.supply({"type": "predicate", "probability": .3})
        result = decisions.probability(_KEY, "有一个附件", "输入是否包含提问？")
        self.assertEqual(.3, result["probability"])
        self.assertEqual("predicate", self.request()["questions"][0]["type"])
        levels = ["低", "中", "高"]
        self.supply({"type": "score", "score": 1.1, "confidence": .55, "probabilities": [
            {"label": label, "value": i, "probability": p}
            for i, (label, p) in enumerate(zip(levels, [.1, .7, .2]))]})
        result = decisions.score(_KEY, "请求间歇性超时", levels)
        self.assertEqual(1.1, result["score"])
        self.assertEqual([{"label": v} for v in levels], self.request()["questions"][0]["levels"])

    def test_missing_or_inconsistent_usage_is_unknown(self):
        for raw in (None, {}, dict(self.usage, total_tokens=0), dict(self.usage, input_tokens=False)):
            self.supply(_choice(), usage=raw)
            receipt = decisions.decide(_KEY, "交换数据", _OPTIONS)["usage"]
            self.assertFalse(receipt["actual"])
            self.assertIsNone(receipt["estimated_cost_usd"])
            self.assertEqual("未知", receipt["estimated_cost_cny"])
        self.supply(_choice(), usage={"input_tokens": 8, "output_tokens": 0})
        receipt = decisions.decide(_KEY, "保存记录", _OPTIONS)["usage"]
        self.assertTrue(receipt["actual"])
        self.assertEqual(8, receipt["prompt_tokens"])
        self.assertEqual("未知", receipt["estimated_cost_cny"])

    def test_invalid_answers_and_refusal_keep_usage_and_expose_no_echo(self):
        for result in [None, {"type": "refusal", "message": _KEY}, dict(_choice(), choice="其他"),
                       dict(_choice(), confidence=True), dict(_choice(), confidence=float("nan")),
                       dict(_choice(), probabilities=[]), dict(_choice(), probabilities=[None, {}]),
                       dict(_choice(), probabilities=[{"value": _OPTIONS[0], "probability": .5}] * 2)]:
            self.supply(result)
            with self.assertRaises(decisions.DecisionError) as caught:
                decisions.decide(_KEY, "保存记录", _OPTIONS)
            self.assertNotIn(_KEY, str(caught.exception))
            self.assertTrue(caught.exception.usage["actual"])
        self.supply(_choice(), _choice())
        with self.assertRaises(decisions.DecisionError):
            decisions.decide(_KEY, "保存记录", _OPTIONS)

    def test_bad_requests_never_open_connections(self):
        for task, options in (("", _OPTIONS), (_KEY, _OPTIONS), ("选择", ["a", "a "]),
                              ("选择", ["a"]), ("选择", ["a\nb", "c"]), ("选择", json.loads("[true,false]")),
                              ("选择", [str(i) for i in range(256)])):
            with self.assertRaises(ValueError):
                decisions.decide(_KEY, task, options)
        with self.assertRaises(ValueError):
            decisions.score(_KEY, "打分", [str(i) for i in range(11)])
        with self.assertRaises(ValueError):
            decisions.probability("invalid\nkey", "内容", "合适吗？")
        self.transport.assert_not_called()

    def test_bounded_network_failures_are_safe_and_not_retried(self):
        for error in (TimeoutError(_KEY), urllib.error.URLError(_KEY),
                      urllib.error.HTTPError("https://api.openai.com/v1/decisions", 403, _KEY, Message(),
                                             io.BytesIO(json.dumps({"error": {"message": _KEY}}).encode()))):
            self.transport.reset_mock()
            self.transport.side_effect = error
            with self.assertRaises(ValueError) as caught:
                decisions.decide(_KEY, "保存记录", _OPTIONS)
            self.assertNotIn(_KEY, str(caught.exception))
            self.assertEqual(1, self.transport.call_count)
        self.transport.side_effect = None
        for raw in (b"x" * 2_000_001, b"not json", b"[]"):
            self.transport.return_value = io.BytesIO(raw)
            with self.assertRaises(ValueError):
                decisions.decide(_KEY, "保存记录", _OPTIONS)
