"""Run the production web UI on loopback with SQLite and a deterministic model fixture."""

from contextlib import ExitStack
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "后端功能"))
from reviewdesk.models import Usage
from reviewdesk.web_api import create_app


def main():
    with tempfile.TemporaryDirectory(prefix="reviewdesk-v4-browser-") as temp, ExitStack() as cleanup:
        app = create_app(Path(temp))
        app.state.workspace.session_key = "test-only-fixture"
        workspace = app.state.workspace
        job = workspace.import_files("定向审查浏览器测试", [
            {"path": "amount.py", "content": "from functools import cache\nfrom policy import read_price\n\n@cache\ndef quote():\n    return read_price()\n"},
            {"path": "policy.py", "content": "current_price = 10\n\ndef read_price():\n    return current_price\n\ndef set_price(amount):\n    global current_price\n    current_price = amount\n"},
            {"path": "unrelated.py", "content": "def unrelated(text):\n    return eval(text)\n"},
        ])
        workspace.executor.submit(lambda: None).result(timeout=20)
        assert workspace.store.get_job(job)["status"] == "succeeded"
        calls = []

        def complete(self, prompt, context, model, *args, **kwargs):
            if kwargs.get("list_field") == "groups":
                kind, result = "rewrite", {"groups": ["quote cache", "set_price"]}
                assert "def " not in context and "amount.py" not in context
            elif "evidence_ids" in prompt:
                kind, result = "manual", {"sections": [{"title": "价格变更与缓存",
                    "body": "定价函数缓存了第一次读取的结果。另一个模块更新了价格，调用者可能继续收到旧值。",
                    "evidence_ids": ["E1", "E2"]}]}
            else:
                kind, result = "review", {"findings": [{"title": "变价后仍返回缓存价格",
                    "path": "amount.py", "start_line": 4, "end_line": 4, "evidence": "@cache",
                    "related_evidence": {"path": "policy.py", "start_line": 8, "end_line": 8,
                                         "evidence": "current_price = amount"},
                    "category": "correctness", "severity": "medium", "condition": "先报价再修改价格",
                    "recommendation": "修改价格时使报价缓存失效。"}]}
            calls.append((kind, context))
            return result, Usage(model=model, actual=True, prompt_tokens=55, completion_tokens=12)

        cleanup.enter_context(patch("reviewdesk.api.DeepSeekClient.complete", complete))
        cleanup.enter_context(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        listener = cleanup.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.025)
            subprocess.run(["node", str(ROOT / "前端功能/web/tests/v4-browser-smoke.cjs")], check=True,
                           env={**os.environ, "REVIEWDESK_TEST_URL": f"http://127.0.0.1:{port}"})
            assert [kind for kind, _ in calls] == ["rewrite", "manual", "review"]
            assert calls[1][1] == calls[2][1]
            print("V4_BROWSER_OK; 3 synthetic model responses; zero provider calls")
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
