"""Offline OpenAI transport, accounting and provider isolation contracts."""

import io
import json
import unittest
from decimal import Decimal
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from reviewdesk.api import ApiError, estimate_cost
from reviewdesk.models import ReviewResult
from reviewdesk.openai_api import OpenAIClient, estimate_cost_usd, parse_usage
from reviewdesk.providers import (OPENAI_MODELS, REVIEW_MODELS, pricing_info, provider_for_model,
                                  review_estimate_cost, review_model_options, review_output_tokens,
                                  usage_for_model)
from reviewdesk.storage import result_from_dict


KEY = "test-only-openai-credential"


def response(content=None, **overrides):
    result = {"status": "completed", "output": [
        {"type": "reasoning", "summary": []},
        {"type": "message", "role": "assistant", "status": "completed", "content": [
            {"type": "output_text", "text": json.dumps(content or {"findings": []})}]}],
        "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 200, "cache_write_tokens": 100},
                  "output_tokens": 500, "output_tokens_details": {"reasoning_tokens": 400}, "total_tokens": 1500}}
    result.update(overrides)
    return result


class OpenAIPricingTests(unittest.TestCase):
    def test_usd_rates_and_cny_budget_include_cache_write_and_all_output(self):
        receipt = parse_usage(response()["usage"], "gpt-6.1-sol")
        self.assertTrue(receipt.actual)
        self.assertEqual(receipt.completion_tokens, 500)
        self.assertEqual(receipt.cache_write_tokens, 100)
        self.assertEqual(receipt.estimated_cost_usd, "0.00667000")
        self.assertEqual(receipt.estimated_cost_cny, "0.04802400")
        self.assertEqual(receipt.budget_usd_to_cny, "7.20")
        self.assertIn("固定预算系数", receipt.pricing_note)
        self.assertEqual(receipt.provider, "openai")

    def test_preview_prices_uncached_input_at_cache_write_rate(self):
        self.assertEqual(review_estimate_cost("gpt-6.2-astra", 1000, 100, peak=True), Decimal("0.10080000"))
        self.assertEqual(review_estimate_cost("gpt-6.2-sol", 1000, 100, peak=True), Decimal("0.02520000"))
        self.assertEqual(estimate_cost_usd("gpt-6-astra", 1000, 100, peak=True), Decimal("0.0175"))
        self.assertEqual(review_estimate_cost("gpt-6-astra", 1000, 100, peak=True), Decimal("0.12600000"))
        self.assertEqual(estimate_cost_usd("gpt-5.4-mini", 1000, 100, 200), Decimal("0.001065"))

    def test_missing_or_incoherent_usage_is_unknown_with_correct_provider(self):
        for data in (None, {}, {"input_tokens": True, "output_tokens": 20},
                     {"input_tokens": 10, "output_tokens": -1},
                     {"input_tokens": 10, "output_tokens": 1, "input_tokens_details": []},
                     {"input_tokens": 10, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 11}},
                     {"input_tokens": 10, "output_tokens": 1, "input_tokens_details": {"cache_write_tokens": 11}},
                     {"input_tokens": 10, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 4}},
                     {"input_tokens": 10, "output_tokens": 1, "total_tokens": 12}):
            with self.subTest(data=data):
                receipt = parse_usage(data, "gpt-6.1-sol")
                self.assertFalse(receipt.actual)
                self.assertIsNone(receipt.estimated_cost_usd)
                self.assertEqual(receipt.provider, "openai")
                self.assertIn("openai.com", receipt.price_source)

    def test_legacy_reports_and_new_receipts_round_trip(self):
        old = ReviewResult("legacy").to_dict()
        for field in ("provider", "estimated_cost_usd", "budget_usd_to_cny", "pricing_note", "cache_write_tokens"):
            old["usage"].pop(field)
        self.assertEqual(result_from_dict(old).usage.estimated_cost_cny, "0")
        report = ReviewResult("GPT", usage=parse_usage(response()["usage"], "gpt-6.1-sol"))
        self.assertEqual(result_from_dict(report.to_dict()).usage, report.usage)

    def test_provider_routing_retains_deepseek_pricing(self):
        self.assertEqual(provider_for_model("deepseek-flash"), "deepseek")
        self.assertEqual(review_estimate_cost("deepseek-flash", 300, 100, peak=True),
                         estimate_cost("deepseek-flash", 300, 100, peak=True))
        self.assertEqual(review_output_tokens("deepseek-flash"), 2500)
        self.assertEqual(review_output_tokens("gpt-6.1-sol"), 8192)
        self.assertEqual(review_output_tokens("gpt-6-astra"), 8192)
        self.assertEqual(review_output_tokens("gpt-5.4-mini"), 2500)
        self.assertEqual(usage_for_model("gpt-6-astra", note="待返回").note, "待返回")
        self.assertEqual(pricing_info("gpt-6-astra")["provider_label"], "GPT")
        self.assertTrue(set(OPENAI_MODELS) <= set(REVIEW_MODELS))
        self.assertEqual({item["id"] for item in review_model_options()}, set(REVIEW_MODELS))
        with self.assertRaises(ValueError):
            provider_for_model("unpriced-model")


class OpenAITransportTests(unittest.TestCase):
    def test_responses_request_uses_official_host_and_keeps_key_out_of_body(self):
        raw = json.dumps(response()).encode()
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(raw)) as request:
            result, usage = OpenAIClient(KEY).complete("Return json findings", "source code")
        sent = request.call_args.args[0]
        payload = json.loads(sent.data)
        self.assertEqual(sent.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(sent.get_header("Authorization"), "Bearer " + KEY)
        self.assertNotIn(KEY, str(payload))
        self.assertEqual(payload["model"], "gpt-6.2-sol")
        self.assertEqual(payload["reasoning"], {"effort": "medium"})
        self.assertEqual(payload["max_output_tokens"], 8192)
        self.assertEqual(payload["service_tier"], "default")
        self.assertFalse(payload["store"])
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["text"], {"format": {"type": "json_object"}})
        self.assertEqual(request.call_args.kwargs["timeout"], 120)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(result, {"findings": []})
        self.assertTrue(usage.actual)

    def test_both_latest_models_use_supported_reasoning_and_cap(self):
        for model in ("gpt-6.1-sol", "gpt-6-astra"):
            with self.subTest(model=model), patch.object(OpenAIClient, "_request", return_value=response()) as request:
                OpenAIClient(KEY).complete("json", "code", model)
                self.assertEqual(request.call_args.args[1]["reasoning"], {"effort": "medium"})
                self.assertEqual(request.call_args.args[1]["max_output_tokens"], 8192)

    def test_lightweight_model_none_and_explicit_reasoning_are_supported(self):
        with patch.object(OpenAIClient, "_request", return_value=response()) as request:
            OpenAIClient(KEY).complete("json", "code", "gpt-5.4-mini", 3000)
            self.assertEqual(request.call_args.args[1]["reasoning"], {"effort": "none"})
            self.assertEqual(request.call_args.args[1]["max_output_tokens"], 3000)
            OpenAIClient(KEY).complete("json", "code", "gpt-6.1-sol", reasoning=True)
            self.assertEqual(request.call_args.args[1]["reasoning"], {"effort": "high"})

    def test_connection_reads_models_without_paid_generation(self):
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(b'{"data":[]}')) as request:
            self.assertEqual(OpenAIClient(KEY, timeout=15).check_connection(), {"data": []})
        self.assertEqual(request.call_args.args[0].full_url, "https://api.openai.com/v1/models")
        self.assertIsNone(request.call_args.args[0].data)
        self.assertEqual(request.call_args.kwargs["timeout"], 15)

    def test_malformed_models_response_is_an_error(self):
        with patch.object(OpenAIClient, "_request", return_value={"data": "invalid"}):
            with self.assertRaises(ApiError) as raised:
                OpenAIClient(KEY).check_connection()
            self.assertEqual(raised.exception.kind, "format")

    def test_truncation_and_refusal_retain_usage(self):
        fixtures = [(response(status="incomplete"), "incomplete"),
                    (response(output=[{"type": "message", "content": [{"type": "refusal", "refusal": "private"}]}]), "refusal")]
        for data, kind in fixtures:
            with self.subTest(kind=kind), patch.object(OpenAIClient, "_request", return_value=data):
                with self.assertRaises(ApiError) as raised:
                    OpenAIClient(KEY).complete("json", "code")
                self.assertEqual(raised.exception.kind, kind)
                self.assertTrue(raised.exception.usage.actual)
                self.assertEqual(raised.exception.usage.completion_tokens, 500)
                self.assertNotIn("private", str(raised.exception))

    def test_malformed_output_retains_usage(self):
        for output in (None, {}, [], [None], [{"type": "message", "content": None}],
                       [{"type": "message", "content": [{"type": "output_text", "text": "{"}]}],
                       [{"type": "message", "content": [{"type": "output_text", "text": '{"findings":1}'}]}]):
            with self.subTest(output=output), patch.object(OpenAIClient, "_request", return_value=response(output=output)):
                with self.assertRaises(ApiError) as raised:
                    OpenAIClient(KEY).complete("json", "code")
                self.assertEqual(raised.exception.kind, "format")
                self.assertTrue(raised.exception.usage.actual)

    def test_all_message_text_parts_are_collected_after_reasoning(self):
        fixture = response()
        fixture["output"][1]["content"] = [
            {"type": "output_text", "text": '{"find'}, {"type": "output_text", "text": 'ings":[]}'}]
        with patch.object(OpenAIClient, "_request", return_value=fixture):
            result, _ = OpenAIClient(KEY).complete("json", "code")
            self.assertEqual(result, {"findings": []})

    def test_encoded_key_echo_is_redacted_in_json_content(self):
        fixture = response({"findings": [], "note": KEY})
        fixture["output"][1]["content"][0]["text"] = fixture["output"][1]["content"][0]["text"].replace(
            KEY, "".join("\\u%04x" % ord(char) for char in KEY))
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(json.dumps(fixture).encode())):
            result, _ = OpenAIClient(KEY).complete("json", "code")
            self.assertEqual(result["note"], "[REDACTED]")

    def test_http_statuses_have_safe_messages_and_do_not_retry(self):
        for code, kind in ((401, "authentication"), (403, "authentication"), (429, "rate_limit"),
                           (503, "server"), (400, "request"), (302, "request")):
            with self.subTest(code=code), patch("urllib.request.OpenerDirector.open",
                    side_effect=HTTPError("https://api.openai.com", code, KEY, {}, None)) as request:
                with self.assertRaises(ApiError) as raised:
                    OpenAIClient(KEY).check_connection()
                self.assertEqual(raised.exception.kind, kind)
                self.assertNotIn(KEY, str(raised.exception))
                self.assertEqual(request.call_count, 1)

    def test_timeout_and_network_failure_are_distinct(self):
        for failure, kind in ((TimeoutError(KEY), "timeout"), (URLError(TimeoutError(KEY)), "timeout"),
                              (URLError(KEY), "network"), (ConnectionResetError(KEY), "network")):
            with self.subTest(kind=kind), patch("urllib.request.OpenerDirector.open", side_effect=failure):
                with self.assertRaises(ApiError) as raised:
                    OpenAIClient(KEY).check_connection()
                self.assertEqual(raised.exception.kind, kind)
                self.assertNotIn(KEY, str(raised.exception))

    def test_invalid_credentials_and_models_do_not_make_requests(self):
        with patch("urllib.request.OpenerDirector.open") as request:
            for key in ("", "  ", "bad\nkey", "含中文", "x" * 513):
                with self.subTest(key=key), self.assertRaises(ApiError):
                    OpenAIClient(key)
            with self.assertRaises(ApiError):
                OpenAIClient(KEY).complete("json", "code", "unknown-model")
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
