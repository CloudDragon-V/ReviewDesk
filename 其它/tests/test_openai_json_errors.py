"""Offline regression for JSON input validation and bounded provider errors."""

import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import httpx
from reviewdesk.api import ApiError
from reviewdesk.chat_stream import stream_editor_reply
from reviewdesk.editor_chat import EditorRequest
from reviewdesk.generation_workflow import INSTRUCTIONS
from reviewdesk.openai_api import (
    MAX_ERROR_BODY_BYTES,
    OPENAI_MODELS,
    OpenAIClient,
    http_error,
    response_payload,
)

KEY = "test-only-error-credential"
SOURCE = "private-source-sentinel"
JSON_INPUT_ERROR = {
    "error": {
        "type": "invalid_request_error", "param": "input", "code": None,
        "message": "Response input messages must contain the word 'json' in some form "
                   "to use 'text.format' of type 'json_object'.",
    }
}


def encoded_error(**fields):
    return json.dumps({"error": fields}, ensure_ascii=False).encode("utf-8")


class OpenAIJsonInputTests(unittest.TestCase):
    def test_generation_context_is_verbatim_and_json_instruction_is_in_input_for_every_model(self):
        context = json.dumps({"files": {"中文.py": "## 实现加法 ##\n"}}, ensure_ascii=False)
        self.assertNotIn("json", context.lower())  # This formerly caused the API's HTTP 400.
        for model in OPENAI_MODELS:
            with self.subTest(model=model):
                body = response_payload(INSTRUCTIONS, context, model, 8000, json_output=True)
                self.assertEqual(body["input"], [
                    {"role": "developer", "content": INSTRUCTIONS},
                    {"role": "user", "content": context},
                ])
                self.assertIn("json", body["input"][0]["content"].lower())
                self.assertNotIn("instructions", body)  # No duplicate instruction/token text.
                self.assertEqual(body["max_output_tokens"], 8000)
                self.assertEqual(body["text"]["format"]["type"], "json_object")
                self.assertFalse(body["store"])

    def test_json_messages_preserve_history_without_mutating_caller_list(self):
        messages = [{"role": "assistant", "content": "prior"}, {"role": "user", "content": "code"}]
        original = json.loads(json.dumps(messages))
        body = response_payload("Return JSON.", messages, "gpt-6-astra", 8000, json_output=True)
        self.assertEqual(body["input"][1:], original)
        self.assertEqual(messages, original)
        self.assertIsNot(body["input"], messages)

    def test_plain_chat_and_stream_keep_existing_instructions_and_history(self):
        messages = [{"role": "user", "content": "explain"}]
        for stream in (False, True):
            body = response_payload("Explain code", messages, "gpt-6-astra", 8000, stream=stream)
            self.assertEqual(body["instructions"], "Explain code")
            self.assertEqual(body["input"], messages)
            self.assertEqual(body["stream"], stream)
            self.assertNotIn("text", body)


class OpenAIErrorTests(unittest.TestCase):
    def test_known_json_input_guard_is_actionable_without_echoing_server_message(self):
        fixture = json.loads(json.dumps(JSON_INPUT_ERROR))
        fixture["error"]["message"] += " " + KEY + " " + SOURCE
        error = http_error(400, json.dumps(fixture).encode())
        self.assertEqual(error.kind, "request")
        self.assertIn("输入消息包含 JSON 指令", str(error))
        self.assertIn("参数：input", str(error))
        self.assertNotIn(KEY, str(error))
        self.assertNotIn(SOURCE, str(error))
        self.assertNotIn("Response input", str(error))

    def test_known_parameter_errors_are_identifiable_but_messages_are_not_echoed(self):
        for code, expected in (("unsupported_parameter", "不支持请求中的参数"),
                               ("unsupported_value", "不支持请求中的参数值"),
                               ("context_length_exceeded", "上下文限制"),
                               ("model_not_found", "无权访问"),
                               ("invalid_json_schema", "结构定义无效")):
            with self.subTest(code=code):
                error = http_error(400, encoded_error(code=code, param="reasoning.effort", message=SOURCE))
                self.assertIn(expected, str(error))
                self.assertIn(code, str(error))
                self.assertIn("参数：reasoning.effort", str(error))
                self.assertNotIn(SOURCE, str(error))

    def test_arbitrary_or_malformed_fields_cannot_leak_credentials_or_source(self):
        bodies = [
            encoded_error(code=KEY, param=SOURCE, message=KEY + SOURCE),
            encoded_error(code=[KEY], param={"value": SOURCE}, message=[KEY]),
            json.dumps({"error": KEY}).encode(), b"[1,2]", b"not-json", b"\xff",
            ("[" * 2000 + "]" * 2000).encode(),
            encoded_error(code="unsupported_value", param="model", message=SOURCE)
            + b" " * MAX_ERROR_BODY_BYTES,
        ]
        for body in bodies:
            with self.subTest(size=len(body)):
                error = http_error(400, body)
                self.assertEqual(error.kind, "request")
                self.assertNotIn(KEY, str(error))
                self.assertNotIn(SOURCE, str(error))
        self.assertNotIn("参数：", str(http_error(400, bodies[-1])))

    def test_statuses_keep_existing_semantic_kinds_and_unknown_usage(self):
        for status, kind in ((401, "authentication"), (403, "authentication"),
                             (429, "rate_limit"), (503, "server"), (400, "request")):
            with self.subTest(status=status):
                error = http_error(status, encoded_error(code="insufficient_quota", message=KEY))
                self.assertEqual(error.kind, kind)
                self.assertIn(str(status), str(error))
                self.assertNotIn(KEY, str(error))
                self.assertIsNone(error.usage)

    def test_sync_transport_reads_error_once_with_a_bound_closes_it_and_never_retries(self):
        class ErrorBody(io.BytesIO):
            def read(self, size=-1):
                self.requested_size = size
                return super().read(size)

        body = ErrorBody(json.dumps(JSON_INPUT_ERROR).encode())
        failure = HTTPError("https://api.openai.com/v1/responses", 400, KEY, {}, body)
        with (
            patch("urllib.request.OpenerDirector.open", side_effect=failure) as request,
            self.assertRaises(ApiError) as raised,
        ):
            OpenAIClient(KEY).complete(INSTRUCTIONS, SOURCE, "gpt-6-astra", 8000, list_field="edits")
        self.assertEqual(request.call_count, 1)
        self.assertEqual(body.requested_size, MAX_ERROR_BODY_BYTES + 1)
        self.assertTrue(body.closed)
        self.assertIn("输入消息包含 JSON 指令", str(raised.exception))

    def test_error_body_read_failure_preserves_safe_http_status(self):
        class BrokenBody(io.BytesIO):
            def read(self, size=-1):
                raise OSError(SOURCE)

        body = BrokenBody()
        failure = HTTPError("https://api.openai.com/v1/responses", 400, KEY, {}, body)
        with (
            patch("urllib.request.OpenerDirector.open", side_effect=failure),
            self.assertRaises(ApiError) as raised,
        ):
            OpenAIClient(KEY).check_connection()
        self.assertTrue(body.closed)
        self.assertIn("HTTP 400", str(raised.exception))
        self.assertNotIn(SOURCE, str(raised.exception))


class OpenAIStreamErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_reuses_same_safe_error_without_retry(self):
        calls = []
        body = json.dumps(JSON_INPUT_ERROR).encode()

        def handler(request):
            calls.append(request)
            return httpx.Response(400, content=body)

        original = httpx.AsyncClient
        request = EditorRequest("gpt-6-astra", "openai", KEY, [], 8000)
        with patch("reviewdesk.chat_stream.httpx.AsyncClient", side_effect=lambda **kw:
                   original(transport=httpx.MockTransport(handler), **kw)):
            frames = [json.loads(frame) async for frame in stream_editor_reply(request)]
        self.assertEqual(len(calls), 1)
        self.assertEqual(frames, [{"type": "error", "message": str(http_error(400, body))}])
        self.assertNotIn(KEY, repr(frames))

    async def test_stream_error_body_is_bounded_and_upstream_is_closed(self):
        class EndlessError(httpx.AsyncByteStream):
            chunks = 0
            closed = False

            async def __aiter__(self):
                while True:
                    self.chunks += 1
                    if self.chunks > 6:
                        raise AssertionError("Unbounded provider error read")
                    yield b"x" * 4096

            async def aclose(self):
                self.closed = True

        body = EndlessError()
        original = httpx.AsyncClient
        request = EditorRequest("gpt-6-astra", "openai", KEY, [], 8000)
        with patch("reviewdesk.chat_stream.httpx.AsyncClient", side_effect=lambda **kw:
                   original(transport=httpx.MockTransport(lambda _: httpx.Response(400, stream=body)), **kw)):
            frames = [json.loads(frame) async for frame in stream_editor_reply(request)]
        self.assertTrue(body.closed)
        self.assertLessEqual(body.chunks, 5)
        self.assertEqual(len(frames), 1)
        self.assertIn("HTTP 400", frames[0]["message"])


if __name__ == "__main__":
    unittest.main()
