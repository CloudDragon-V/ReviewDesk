"""Exercise native model discovery and dispatch with synthetic HTTP responses only."""

import io
import json
import tempfile
import time
import unittest
from http.client import HTTPMessage
from pathlib import Path
from unittest.mock import patch
from urllib.response import addinfourl

from reviewdesk import generation_workflow, model_catalog
from reviewdesk.api import ApiError
from reviewdesk.editor_chat import editor_reply
from reviewdesk.generation_metrics import evaluation
from reviewdesk.intent_precompile import DEMO_FILES, demo_response
from reviewdesk.providers import provider_for_model, review_estimate_cost
from reviewdesk.workbench import Workbench

MODELS = {"openai": "gpt-8.7-orbit", "deepseek": "deepseek-v7-nova"}
BASE = {"openai": "https://api.openai.com/v1", "deepseek": "https://api.deepseek.com"}
POST = {"openai": "/responses", "deepseek": "/chat/completions"}
KEYS = {name: f"offline-{name}-fixture" for name in MODELS}


class DesktopDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(model_catalog, "_recognised", {name: set() for name in MODELS}))
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        self.enterContext(patch("urllib.request.getproxies", return_value={}))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("offline only")))
        # Leave urllib's redirect handlers, request construction and body limits in place.
        self.enterContext(patch("urllib.request.HTTPSHandler.https_open", autospec=True, side_effect=self._respond))
        self.requests = []
        self.response = {}
        self.status = 200

    def _respond(self, _handler, request):
        self.requests.append(request)
        headers = HTTPMessage()
        if self.status == 302:
            headers["Location"] = "https://redirect.invalid/collect"
        raw = self.response if isinstance(self.response, bytes) else json.dumps(self.response).encode()
        response = addinfourl(io.BytesIO(raw), headers, request.full_url, self.status)
        response.msg = "fixture"
        return response

    def test_get_only_filters_models_without_implicitly_trusting_them(self):
        for provider, model in MODELS.items():
            with self.subTest(provider=provider):
                self.requests.clear()
                other = next(value for value in MODELS.values() if value != model)
                bad = [None, 42, [], other, "../" + model, model + "/../secret", model + "\n",
                       model + "<script>", model + "a" * 100, model + "-" + KEYS[provider],
                       model + "-audio", model + ".audio", model + "-embedding", model + "-image", model + "-realtime"]
                snapshot = model + "-mini-2026-11-01"
                self.response = {"data": [
                    {"id": model, "name": "<script>", "output_modalities": ["text", "audio"]},
                    {"id": model}, {"id": model + "-2026-11-01"}, {"id": snapshot},
                    {"id": model + "-a", "input_modalities": ["audio"]},
                    {"id": model + "-b", "output_modalities": ["image"]},
                    {"id": model + "-c", "output_modalities": "text"},
                    None, "bad", {}, *({"id": value} for value in bad),
                ]}
                ids = model_catalog.fetch_models(provider, KEYS[provider])
                self.assertCountEqual((model, snapshot), ids)
                request, = self.requests
                self.assertEqual("GET", request.get_method())
                self.assertEqual(BASE[provider] + "/models", request.full_url)
                self.assertEqual("Bearer " + KEYS[provider], request.get_header("Authorization"))
                self.assertIsNone(request.data)
                self.assertGreater(request.timeout, 0)
                self.assertLessEqual(request.timeout, 10)
                with self.assertRaises(ValueError):
                    provider_for_model(model)
                model_catalog.recognise(provider, (*ids, other, model + "-audio", "../" + model))
                self.assertEqual(provider, provider_for_model(model))
                for invalid in (other, model + "-audio", "../" + model):
                    self.assertFalse(model_catalog.discovered(provider, invalid))

    def test_redirect_never_forwards_authorization_or_echoes_remote_content(self):
        self.status = 302
        for provider, key in KEYS.items():
            with self.subTest(provider=provider):
                self.requests.clear()
                self.response = {"error": {"message": key}}
                with self.assertRaises(ApiError) as error:
                    model_catalog.fetch_models(provider, key)
                self.assertNotIn(key, str(error.exception))
                self.assertEqual([BASE[provider] + "/models"], [r.full_url for r in self.requests])

    def test_rejects_bad_catalogues_and_unrecognised_services(self):
        with self.assertRaises(ValueError):
            model_catalog.fetch_models("https://other.invalid", "offline")
        for provider in MODELS:
            with self.assertRaises(ApiError):
                model_catalog.fetch_models(provider, "")
        self.assertFalse(self.requests)
        for provider, model in MODELS.items():
            cases = [b"", b"not JSON", [], {}, {"data": None}, {"data": []},
                     {"data": [{"id": model + "-image"}]},
                     {"data": [{"id": f"{model}-{i}"} for i in range(1025)]},
                     {"data": [{"id": model}], "padding": "x" * 2_000_001}]
            for index, response in enumerate(cases):
                self.response = response
                with self.subTest(provider=provider, case=index), self.assertRaises((ApiError, ValueError)):
                    model_catalog.fetch_models(provider, KEYS[provider])
            self.assertFalse(model_catalog.discovered(provider, model))

    def _workspace(self):
        work = Workbench(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.addCleanup(work.close)
        for provider, model in MODELS.items():
            work.set_key(KEYS[provider], False, provider)
            self.response = {"data": [{"id": model}]}
            model_catalog.recognise(provider, model_catalog.fetch_models(provider, KEYS[provider]))
        self.requests.clear()
        return work

    def _finish(self, work, identifier):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            job = work.store.get_job(identifier)
            if job["status"] not in {"queued", "running"}:
                self.assertEqual("succeeded", job["status"], job)
                return job["result"]
            time.sleep(.01)
        self.fail("Temporary Workbench job timed out")

    def _reply(self, provider, text):
        if provider == "openai":
            return {"status": "completed", "output": [
                {"type": "message", "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 40, "output_tokens": 7, "input_tokens_details": {"cached_tokens": 3}}}
        return {"choices": [{"finish_reason": "stop", "message": {"content": text}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 7, "prompt_cache_hit_tokens": 3}}

    def _assert_send(self, provider, usage):
        request, = self.requests
        self.requests.clear()
        self.assertEqual("POST", request.get_method())
        self.assertEqual(BASE[provider] + POST[provider], request.full_url)
        self.assertEqual("Bearer " + KEYS[provider], request.get_header("Authorization"))
        body = json.loads(request.data)
        self.assertEqual(MODELS[provider], body["model"])
        for key in KEYS.values():
            self.assertNotIn(key.encode(), request.data)
        if provider == "openai":
            self.assertIs(body["store"], False)
            self.assertNotIn("reasoning", body)
        self.assertEqual(provider, usage["provider"])
        self.assertEqual(MODELS[provider], usage["model"])
        self.assertIs(usage["actual"], True)
        self.assertEqual((40, 7, 3), (usage["prompt_tokens"], usage["completion_tokens"], usage["cache_hit_tokens"]))
        self.assertEqual("未知", usage["estimated_cost_cny"])
        self.assertIsNone(usage["estimated_cost_usd"])

    def test_unpriced_chat_routes_by_provider_and_respects_explicit_limits(self):
        work = self._workspace()
        for provider, model in MODELS.items():
            with self.subTest(provider=provider):
                self.assertIsNone(review_estimate_cost(model, 40, 7))
                args = {"model": model, "path": "main.py", "question": "解释", "content": "value = 1", "history": []}
                with self.assertRaisesRegex(ValueError, "上限"):
                    editor_reply(work, **args, max_cost_cny="5")
                self.assertFalse(self.requests)
                self.response = self._reply(provider, "离线答复")
                result = editor_reply(work, **args, max_cost_cny=None, uncapped=True)
                self.assertEqual("离线答复", result["reply"])
                self._assert_send(provider, result["usage"])

    def test_unpriced_generation_and_review_keep_tokens_without_fabricating_cost(self):
        work = self._workspace()
        revision = self._finish(work, work.import_files("模拟项目", [
            {"path": path, "content": text} for path, text in DEMO_FILES.items()]))["revision_id"]
        for provider, model in MODELS.items():
            with self.subTest(provider=provider):
                preview = generation_workflow.preview_generation(
                    work, revision_id=revision, active_path="controller.py", model=model, uncapped=True)
                self.assertTrue(preview["generation_allowed"])
                self.assertIsNone(preview["estimated_cost_usd"])
                self.assertIsNone(preview["estimated_cost_cny"])
                self.assertFalse(self.requests)
                self.response = self._reply(provider, json.dumps(demo_response(DEMO_FILES)))
                proposal = self._finish(work, generation_workflow.start_generation(work, preview["preview_id"]))
                self._assert_send(provider, proposal["usage"])
                attempt = evaluation(work, revision)["attempts"][0]
                self.assertEqual((40, 7, None), (attempt["input"], attempt["output"], attempt["cost_usd"]))

                request = {"revision_id": revision, "model": model, "use_ai": True, "use_ruff": False, "max_cost_cny": None}
                with self.assertRaisesRegex(ValueError, "上限"):
                    work.preview_review(dict(request, max_cost_cny="5"))
                review = work.preview_review(request)
                self.assertIsNone(review["estimated_cost_cny"])
                self.assertFalse(self.requests)
                self.response = self._reply(provider, '{"findings":[]}')
                result = self._finish(work, work.generate_review(dict(request, preview_id=review["preview_id"])))
                self._assert_send(provider, work.get_review(result["review_id"])["report"]["usage"])
