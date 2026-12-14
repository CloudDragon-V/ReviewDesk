"""用实测数据库副本检查界面；模型调用和系统凭据写入均禁止。"""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "后端功能"))
from reviewdesk.web_api import create_app
import uvicorn


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18907)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "其它" / "测试报告"):
        raise ValueError("仅允许使用项目测试报告内的合成数据")
    target = output / "ui_snapshot"
    target.mkdir(exist_ok=True)
    for source in (output / "workbench").glob("*.db"):
        destination = target / source.name
        if destination.exists():
            raise ValueError("界面副本已存在，拒绝覆盖")
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as read:
            with sqlite3.connect(destination) as write:
                read.backup(write)
    audit = {"provider_calls": 0, "blocked_attempts": []}
    audit_path = target / "network_audit.json"

    def save():
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    def deny(*args, **kwargs):
        audit["blocked_attempts"].append("unexpected provider or credential operation")
        save()
        raise AssertionError("界面证据检查禁止调用模型或修改系统凭据")

    save()
    with ExitStack() as stack:
        stack.enter_context(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        for name in ("reviewdesk.storage.CredentialStore.set_key", "reviewdesk.storage.CredentialStore.delete_key",
                     "reviewdesk.api.DeepSeekClient.complete", "reviewdesk.openai_api.OpenAIClient.complete",
                     "urllib.request.OpenerDirector.open"):
            stack.enter_context(patch(name, deny))
        app = create_app(target)
        print(f"UI_EVIDENCE_READY http://127.0.0.1:{args.port}; provider calls blocked", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
