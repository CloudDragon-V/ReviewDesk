"""Isolated v0.5 browser integration: real Git/SQLite/HTTP, explicitly simulated model transport."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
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


def make_repository(directory: Path) -> dict:
    """Commit known defects and a fix without importing or executing those files."""
    repo = directory / "repository"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True, encoding="utf-8").strip()

    git("init", "-q")
    git("config", "user.name", "ReviewDesk browser fixture")
    git("config", "user.email", "fixture@example.invalid")
    base = "def reserve(stock, sku, quantity):\n    count = stock.get(sku, 0)\n    if count < quantity:\n        return None\n    return count - quantity\n"
    head = "def reserve(stock, sku, quantity):\n    # 输入中的 SKU 允许不存在\n    count = stock.get(sku)\n    # 缺失值在此参与运算\n    return count - quantity\n\ndef matching(items, selected):\n    return [item for item in items if item in list(selected)]\n\ndef history(items=[]):\n    items.append(1)\n    return items\n"
    sentinel = directory / "REVIEWED_CODE_WAS_EXECUTED"
    (repo / "sentinel.py").write_text(f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('unexpected execution')\nraise RuntimeError('do not execute reviewed code')\n", encoding="utf-8")
    (repo / "orders.py").write_text(base, encoding="utf-8")
    git("add", "."); git("commit", "-qm", "fixture base")
    base_commit = git("rev-parse", "HEAD")
    (repo / "orders.py").write_text(head, encoding="utf-8")
    git("add", "."); git("commit", "-qm", "fixture defects")
    head_commit = git("rev-parse", "HEAD")
    (repo / "orders.py").write_text(base + "\ndef matching(items, selected):\n    selected_set = set(selected)\n    return [item for item in items if item in selected_set]\n\ndef history(items=None):\n    items = [] if items is None else items\n    items.append(1)\n    return items\n", encoding="utf-8")
    git("add", "."); git("commit", "-qm", "fixture fix")
    fix_commit = git("rev-parse", "HEAD")
    (repo / "uncommitted.txt").write_text("fixture: not included in committed review", encoding="utf-8")
    return {"repo_path": str(repo), "base_commit": base_commit, "head_commit": head_commit,
            "fix_commit": fix_commit, "sentinel": str(sentinel)}


def main():
    local_only = os.environ.get("REVIEWDESK_V5_LOCAL_ONLY") == "1"
    with tempfile.TemporaryDirectory(prefix="reviewdesk-v5-browser-") as temp, ExitStack() as cleanup:
        directory = Path(temp)
        fixture = make_repository(directory)
        app = create_app(directory / "workspace")
        app.state.workspace.session_key = "explicit-test-only-fixture"
        calls = []

        def complete(self, prompt, context, model, *args, **kwargs):
            calls.append({"model": model, "context": context})
            spec_refs = list(dict.fromkeys(re.findall(r"spec-[0-9a-f]{16}", context)))
            findings = [{"title": "缺失 SKU 直接参与减法（模拟模型）", "path": "orders.py", "start_line": 5,
                         "end_line": 5, "evidence": "return count - quantity", "category": "correctness",
                         "severity": "high", "condition": "SKU 不存在且 stock.get 返回 None",
                         "recommendation": "按照需求处理缺失库存，避免对 None 做减法。", "review_dimensions": ["robustness", "functionality"],
                         "primary_dimension": "functionality", "assumptions": ["允许传入缺失 SKU"], "spec_refs": spec_refs,
                         "evidence_locations": [{"path": "orders.py", "start_line": 3, "end_line": 3,
                                                 "evidence": "count = stock.get(sku)", "role": "cause"}]},
                        {"title": "循环中重复构造列表（模拟模型）", "path": "orders.py", "start_line": 8,
                         "end_line": 8, "evidence": "return [item for item in items if item in list(selected)]",
                         "category": "optimization", "severity": "medium", "condition": "items 包含多项且 selected 可重复迭代",
                         "recommendation": "先确认语义，再考虑在循环外构造查询集合。", "review_dimensions": ["efficiency"],
                         "primary_dimension": "efficiency", "assumptions": ["需要先确认可哈希性与重复元素语义"], "spec_refs": []}]
            findings.append({**findings[0], "title": "模型伪造已验证状态，应拒绝", "verification_status": "supported"})
            return {"findings": findings}, Usage(model=model, actual=True, prompt_tokens=100, completion_tokens=50,
                                                note="浏览器测试的模拟用量；没有真实模型请求。")

        cleanup.enter_context(patch("reviewdesk.api.DeepSeekClient.complete", complete))
        cleanup.enter_context(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        listener = cleanup.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.025)
            output = Path(os.environ.get("REVIEWDESK_TEST_OUTPUT", ROOT / "其它/verification/v05-ui"))
            output.mkdir(parents=True, exist_ok=True)
            fixture_path = directory / "fixture.json"
            fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
            subprocess.run(["node", str(ROOT / "前端功能/web/tests/v5-browser-smoke.cjs")], check=True,
                           env={**os.environ, "REVIEWDESK_TEST_URL": f"http://127.0.0.1:{listener.getsockname()[1]}",
                                "REVIEWDESK_TEST_FIXTURE": str(fixture_path), "REVIEWDESK_TEST_OUTPUT": str(output),
                                "REVIEWDESK_TEST_MODEL_FIXTURE": "0" if local_only else "1"})
            expected = 0 if local_only else 1
            assert len(calls) == expected, f"expected {expected} explicitly simulated model requests, got {len(calls)}"
            assert not Path(fixture["sentinel"]).exists(), "reviewed source was executed"
            print(f"V5_BROWSER_OK; real isolated Git/SQLite/HTTP; {expected} simulated model responses; zero provider requests")
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
