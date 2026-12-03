"""Start a single local Vue workspace with bundled Python and no Node runtime."""

import argparse
import json
import logging
import os
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import BinaryIO

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "后端功能"))


def _json_request(url: str, token: str = "", payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "X-ReviewDesk-Token": token})
    with urllib.request.urlopen(req, timeout=10) as response:
        return json.load(response)


def _try_instance_lock(path: Path) -> BinaryIO | None:
    """Return the held process lock, closing each unsuccessful attempt immediately."""
    lock = path.open("a+b")
    try:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def main() -> int:
    """Start, reuse the existing instance, or exercise the complete offline API."""
    parser = argparse.ArgumentParser(description="ReviewDesk 中文代码阅读工作台")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--smoke-test", type=Path)
    options = parser.parse_args()
    if not 0 <= options.port <= 65535:
        parser.error("端口必须在 0 到 65535 之间")
    from reviewdesk.storage import app_data_dir
    from reviewdesk.workbench import APP_VERSION, BUILD_ID
    if options.data_dir:
        directory = options.data_dir
    elif 'rc' in APP_VERSION and not os.environ.get('REVIEWDESK_DATA_DIR'):
        directory = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'ReviewDeskGenerationPreview'
    else:
        directory = app_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(directory / "workbench.log"), encoding="utf-8", level=logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s", force=True)
    instance_path = directory / "workbench-instance.json"
    lock_path = directory / "workbench.lock"
    lock = _try_instance_lock(lock_path)
    if lock is None:
        for _ in range(15):
            # The earlier process may have exited and removed its metadata after
            # our first lock attempt. Recheck ownership before relying on that file.
            lock = _try_instance_lock(lock_path)
            if lock is not None:
                break
            try:
                info = json.loads(instance_path.read_text(encoding="utf-8"))
                port = int(info["port"])
                if not 1 <= port <= 65535:
                    break
                url = f"http://127.0.0.1:{port}"
                info = _json_request(url + "/api/bootstrap")
                if info.get("application") == "ReviewDesk":
                    if info.get('version') == APP_VERSION and info.get('build_id') == BUILD_ID:
                        if not options.no_browser:
                            webbrowser.open(url)
                        return 0
                    # Stop only an idle authenticated older local instance; never discard its work.
                    jobs = _json_request(url + '/api/jobs', info['token']).get('jobs', [])
                    if any(job['status'] in ('queued', 'running') for job in jobs):
                        raise RuntimeError('旧版后台仍有任务，请等待任务结束后再次打开新版。')
                    _json_request(url + '/api/shutdown', info['token'], {})
                    deadline = time.monotonic() + 15
                    while True:
                        lock = _try_instance_lock(lock_path)
                        if lock is not None:
                            break
                        if time.monotonic() > deadline:
                            raise RuntimeError('旧后台尚未退出，请稍后重新启动新版。') from None
                        time.sleep(.2)
                    break
            except (OSError, ValueError, KeyError):
                time.sleep(.2)
        else:
            raise RuntimeError("工作台已启动但尚未就绪，请稍后再次打开。")
        if lock is None:
            raise RuntimeError("无法连接现有后台，请关闭旧版后重试。")

    import uvicorn
    from reviewdesk.web_api import create_app
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", options.port))
    sock.listen(128)
    port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    instance_path.write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")
    server = None
    app = create_app(directory, shutdown=lambda: setattr(server, "should_exit", True))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None,
                                         access_log=False, loop="asyncio", http="h11", ws="none"))
    outcome = {"ok": False}

    def after_start() -> None:
        try:
            deadline = time.monotonic() + 30
            while not server.started:
                if time.monotonic() > deadline or server.should_exit:
                    raise RuntimeError("本机服务启动超时。")
                time.sleep(.1)
            if options.smoke_test:
                token = _json_request(url + "/api/bootstrap")["token"]

                def wait_job(job: str) -> dict:
                    until = time.monotonic() + 60
                    while time.monotonic() < until:
                        state = _json_request(url + "/api/jobs/" + job, token)
                        if state["status"] == "succeeded":
                            return state["result"]
                        if state["status"] not in {"queued", "running"}:
                            raise RuntimeError(state.get("error") or state["status"])
                        time.sleep(.1)
                    raise RuntimeError("测试任务超时。")

                revision = wait_job(_json_request(url + "/api/demo", token, {})["job_id"])["revision_id"]
                data = _json_request(url + "/api/revisions/" + revision, token)
                generated = wait_job(_json_request(url + "/api/manual", token,
                                                   {"revision_id": revision, "use_ai": False, "detail": "detailed"})["job_id"])
                manual = _json_request(url + "/api/manuals/" + generated["manual_id"], token)
                assert manual["character_count"] > 5000 and manual["auto_exported"]
                assert Path(manual["document_path"]).is_file()
                with urllib.request.urlopen(url + manual["download_url"] + "?token=" + token) as response:
                    downloaded = response.read().decode("utf-8")
                assert downloaded == manual["markdown"]
                # The readable demo is intentionally clean. Use an explicitly
                # defective text fixture to exercise finding verification.
                revision = wait_job(_json_request(url + '/api/import', token,
                    {'project_name': '发布审查测试样本', 'new_project': True,
                     'files': [{'path': 'smoke_fixture.py',
                                'content': 'def collect(value, items=[]):\n    items.append(value)\n    return items + missing_items\n'}]})['job_id'])['revision_id']
                review_data = _json_request(url + '/api/revisions/' + revision, token)
                spec = _json_request(url + '/api/projects/' + review_data['project_id'] + '/specifications', token,
                                     {'text': '发布流程验证：订单处理应保留明确的输入与返回约定。',
                                      'title': '发布测试契约', 'source': 'interface_contract', 'version': 'smoke-v5'})
                review_request = {'revision_id': revision, 'use_ai': False,
                                  'review_dimensions': ['robustness', 'functionality', 'efficiency'],
                                  'specification_id': spec['id'], 'client_request_id': 'smoke-' + str(time.time_ns())}
                first_job = _json_request(url + '/api/review', token, review_request)['job_id']
                assert _json_request(url + '/api/review', token, review_request)['job_id'] == first_job
                reviewed = wait_job(first_job)
                review = _json_request(url + '/api/reviews/' + reviewed['review_id'], token)
                assert review['report']['schema_version'] == 2
                assert review['report']['specification']['id'] == spec['id']
                assert len(review['report']['coverage']['tasks']) == 12, 'Expected 12 coverage tasks'
                assert any(finding['review_dimensions'] for finding in review['report']['findings']), 'Defective smoke fixture produced no dimension-labelled finding'
                evidence = _json_request(url + '/api/revisions/' + revision + '/evidence', token,
                    {'kind': 'test', 'status': 'not_run', 'source_hashes': review['report']['source_hashes'],
                     'environment': {'purpose': 'release-smoke-fixture'},
                     'summary': '仅验证外部证据导入；未执行受审代码或宣称测试通过。'})
                assert evidence['status'] == 'not_run' and evidence['externally_reported']
                verified = _json_request(url + '/api/reviews/' + reviewed['review_id'] + '/verification', token,
                    {'index': 0, 'verification_status': 'inconclusive', 'method': 'human_review',
                     'note': '发布自动验收只验证记录持久化，不计为真实人工评阅。', 'evidence_ids': []})
                assert verified['report']['findings'][0]['verification_status'] == 'inconclusive'
                journal = _json_request(url + '/api/projects/' + review_data['project_id'] + '/journal', token)
                kinds = {event['kind'] for event in journal['events'] if event['revision_id'] == revision}
                assert {'import', 'review', 'evidence', 'verification'}.issubset(kinds)
                from reviewdesk.ruff_adapter import ruff_executable
                assert ruff_executable() is not None, 'Bundled Ruff executable missing'
                assert any(finding['source'] == 'ruff' and finding['rule_id'] == 'F821'
                           for finding in review['report']['findings']), 'Bundled Ruff did not report the fixture error'
                with urllib.request.urlopen(url + "/") as response:
                    assert b"<html" in response.read().lower()
                outcome.update(ok=True, frozen=bool(getattr(sys, "frozen", False)), port=port,
                               files=len(data["sources"]), symbols=len(data["program"]["symbols"]),
                               calls=len(data["program"]["calls"]), character_count=manual["character_count"],
                               auto_exported=True, download_verified=True, api_called=False,
                               frontend_served=True, data_dir=str(directory), version=APP_VERSION, build_id=BUILD_ID,
                               review_saved=True, ruff_verified=True, quality_dimensions=True,
                               specification_snapshot=True, external_evidence=True, verification_record=True,
                               idempotent_submission=True, review_journal=True, source_executed=False)
            elif not options.no_browser:
                webbrowser.open(url)
        except Exception as exc:
            outcome["error"] = type(exc).__name__ + ": " + str(exc)[:500]
            logging.error("Startup check failed: %s", type(exc).__name__)
        finally:
            if options.smoke_test:
                options.smoke_test.parent.mkdir(parents=True, exist_ok=True)
                options.smoke_test.write_text(json.dumps(outcome, ensure_ascii=False, indent=2), encoding="utf-8")
                server.should_exit = True

    starter = threading.Thread(target=after_start, daemon=True)
    starter.start()
    try:
        server.run(sockets=[sock])
    finally:
        instance_path.unlink(missing_ok=True)
        sock.close()
        lock.close()
    return 0 if not options.smoke_test or outcome["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logging.error("Workspace startup failed: %s", type(exc).__name__)
        if os.name == "nt" and (getattr(sys, "frozen", False) or sys.executable.lower().endswith('pythonw.exe')):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "工作台启动失败，请查看用户数据目录中的 workbench.log。\n" + str(exc)[:300],
                                            "ReviewDesk", 0x10)
        else:
            raise
