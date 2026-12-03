"""Offline provider streams through the authenticated editor endpoint."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from reviewdesk.chat_stream import stream_editor_reply
from reviewdesk.context import ReplyRedactor
from reviewdesk.editor_chat import EditorRequest
from reviewdesk.web_api import create_app


def sse(event):
    data = event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)
    return ("data: " + data + "\r\n\r\n").encode()


def deepseek_delta(text=None, finish=None, **extra):
    return {"choices": [{"delta": {"content": text, **extra}, "finish_reason": finish}]}


def fake_client(handler):
    original = httpx.AsyncClient
    return patch("reviewdesk.chat_stream.httpx.AsyncClient",
                 side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw))


class EditorStreamTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        app = create_app(root / "data", root)
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
        self.headers = {"X-ReviewDesk-Token": self.client.get("/api/bootstrap").json()["token"]}
        self.workspace = app.state.workspace
        self.workspace.set_key("key-local-fixture", False)
        self.body = {"model": "deepseek-flash", "path": "src/orders.py", "content": "value = 42", "question": "读取代码"}
        self.calls = []
        self.status = 200
        self.events = []

        def handle(request):
            self.calls.append(request)
            return httpx.Response(self.status, content=b": ping\r\n\r\n" + b"".join(map(sse, self.events)))

        self.enterContext(fake_client(handle))

    def post(self, **changes):
        return self.client.post("/api/chat/stream", headers=self.headers, json=self.body | changes)

    def read(self, **changes):
        result = self.post(**changes)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.headers["content-type"].startswith("application/x-ndjson"))
        return [json.loads(line) for line in result.iter_lines()]

    def test_deepseek_combines_usage_and_hides_reasoning_and_split_key(self):
        self.events = [deepseek_delta(reasoning_content="hidden"), deepseek_delta("值为 "),
                       deepseek_delta("42 key-loc"), deepseek_delta("al-fixture", "stop"),
                       {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 2}}, "[DONE]"]
        frames = self.read(content="password = 'private-fixture'\nvalue = 42")
        self.assertEqual("".join(e["text"] for e in frames[:-1]), "值为 42 [REDACTED]")
        self.assertEqual(frames[-1]["type"], "done")
        self.assertEqual(frames[-1]["usage"]["prompt_tokens"], 12)
        request = self.calls[0]
        self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer key-local-fixture")
        body = json.loads(request.content)
        self.assertTrue(body["stream_options"]["include_usage"])
        self.assertTrue(body["stream"])
        self.assertNotIn("private-fixture", repr(body))

    def test_openai_ignores_nontext_events_and_handles_missing_usage(self):
        self.workspace.set_key("gpt-fixture", False, "openai")
        self.events = [
            {"type": "response.reasoning_summary_text.delta", "delta": "hidden"},
            {"type": "response.output_text.delta", "delta": "第一"},
            {"type": "response.output_text.delta", "delta": "部分。"},
            {"type": "response.output_text.done", "text": "第一部分。"},
            {"type": "response.completed", "response": {"status": "completed"}},
        ]
        frames = self.read(model="gpt-6.2-sol", history=[{"role": "assistant", "content": "早先回答"}])
        self.assertEqual([f.get("text") for f in frames], ["第一", "部分。", None])
        self.assertEqual(frames[-1]["provider"], "openai")
        self.assertFalse(frames[-1]["usage"]["actual"])
        request = self.calls[0]
        self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
        self.assertEqual(request.headers["authorization"], "Bearer gpt-fixture")
        body = json.loads(request.content)
        self.assertTrue(body["stream"])
        self.assertFalse(body["store"])
        self.assertEqual(body["input"][0]["content"], "早先回答")

    def test_truncation_incomplete_and_malformed_data_are_terminal_errors(self):
        for events in ([deepseek_delta("保留部分")],
                       [deepseek_delta("保留部分", "length"), "[DONE]"],
                       [deepseek_delta("保留部分"), "sensitive non-json"],
                       [deepseek_delta("保留部分"), {"error": "sensitive error"}]):
            with self.subTest(events=events):
                self.events = events
                frames = self.read()
                self.assertEqual([e["type"] for e in frames], ["delta", "error"])
                self.assertEqual(frames[0]["text"], "保留部分")
                self.assertNotIn("sensitive", frames[-1]["message"])
        self.assertEqual(len(self.calls), 4)
        self.status = 401
        self.assertIn("401", self.read()[0]["message"])

    def test_openai_completed_and_incomplete_streams_keep_returned_cost(self):
        self.workspace.set_key("gpt-fixture", False, "openai")
        for status, terminal in (("completed", "done"), ("incomplete", "error")):
            with self.subTest(status=status):
                self.events = [
                    {"type": "response.output_text.delta", "delta": "结果"},
                    {"type": "response." + status, "response": {
                        "status": status, "usage": {"input_tokens": 123, "output_tokens": 45}}},
                ]
                frames = self.read(model="gpt-6.2-sol")
                self.assertEqual([frame["type"] for frame in frames], ["delta", terminal])
                usage = frames[-1]["usage"]
                self.assertTrue(usage["actual"])
                self.assertGreater(float(usage["estimated_cost_cny"]), 0)

    def test_preflight_rejects_before_generating(self):
        self.assertEqual(self.client.post("/api/chat/stream", json=self.body).status_code, 403)
        self.assertEqual(self.post(max_cost_cny="0.000001").status_code, 400)
        self.assertEqual(self.post(model="gpt-6.2-sol").status_code, 400)
        self.assertEqual(self.calls, [])

    def test_split_secret_shapes_and_multiline_assignments(self):
        message = ('正文\napi_key = """one\nother secret"""\n再来\nBearer abcdefghijklmnop\n'
                   'url https://user:password@local\nsk-ABCDEFGHIJKLMNOP0123\n'
                   '-----BEGIN RSA PRIVATE KEY-----\nexample-key\n-----END RSA PRIVATE KEY-----\n收尾')
        redactor = ReplyRedactor("test-key-fixture")
        text = "".join(redactor.feed(char) for char in message) + redactor.feed("", final=True)
        for private in ("other secret", "example-key", "user:password", "abcdefghijklmnop", "ABCDEFGHIJKLMNOP"):
            self.assertNotIn(private, text)
        self.assertTrue(text.endswith("收尾"))
        self.assertIn("正文", text)


class StreamLifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_delta_precedes_completion_and_cancel_closes_waiting_upstream(self):
        waiting, closed = asyncio.Event(), asyncio.Event()

        class PausedModel(httpx.AsyncByteStream):
            async def __aiter__(self):
                first = sse(deepseek_delta("你好"))
                for byte in first:
                    yield bytes([byte])
                waiting.set()
                await asyncio.Event().wait()

            async def aclose(self):
                closed.set()

        request = EditorRequest("deepseek-flash", "deepseek", "test-key", [], 10)
        with fake_client(lambda _: httpx.Response(200, stream=PausedModel())):
            output = stream_editor_reply(request)
            first = await asyncio.wait_for(anext(output), 2)
            self.assertEqual(json.loads(first), {"type": "delta", "text": "你好"})
            pending = asyncio.create_task(anext(output))
            await asyncio.wait_for(waiting.wait(), 2)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            self.assertTrue(closed.is_set())
