"""Validate final ZIPs, scan credentials, then run the safely extracted portable app."""

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import marshal
import os
from pathlib import Path, PurePosixPath
import subprocess
from threading import Thread
import time
import types
from urllib.error import HTTPError
from urllib.parse import urlencode
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone

import certifi
from prepare_standalone_python import EXCLUDED_PARTS, PTH_TEXT, verify_runtime

from archive_workbench import (
    CERTIFI_CA_PATH,
    OTHER, RELEASE, PREFIX, VERSION, TAG, RELEASE_INFO, EXCLUDED_DIRECTORIES, EXCLUDED_NAMES,
    FISHING_ART_SOURCE, FISHING_ART_NAMES, FISHING_MEDIA_NAMES,
    credential_bytes, credential_hits, embedded_credential_scan,
)

FORBIDDEN_SUFFIXES = {".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".log", ".key", ".pem", ".spec", ".pyc"}
MAX_ZIP_BYTES = 512 * 1024 * 1024


def inspect_zip(path: Path, kind: str, key: bytes) -> dict:
    """Verify checksums and entry boundaries before any extraction or execution."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) > 10000 or sum(entry.file_size for entry in entries) > MAX_ZIP_BYTES:
            raise RuntimeError("Archive size or entry count exceeds verification limits.")
        if len(set(name.casefold() for name in names)) != len(names):
            raise RuntimeError("Archive has duplicate paths under Windows case comparison.")
        for entry in entries:
            name = entry.filename
            path_parts = PurePosixPath(name)
            if (not name or "\\" in name or ":" in name or path_parts.is_absolute()
                    or ".." in path_parts.parts or str(path_parts) != name
                    or any(ord(character) < 32 for character in name)
                    or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise RuntimeError("Archive contains an unsafe path or symbolic link.")
            parts = set(path_parts.parts)
            if EXCLUDED_DIRECTORIES.intersection(parts) or path_parts.name.casefold() in EXCLUDED_NAMES:
                raise RuntimeError("Archive contains a forbidden environment/user-data path.")
            if entry.file_size > 64 * 1024 * 1024:
                raise RuntimeError("Archive member exceeds verification limits.")
            if kind == "portable" and name == CERTIFI_CA_PATH:
                if archive.read(entry) != Path(certifi.where()).read_bytes():
                    raise RuntimeError("Portable app contains an unexpected TLS certificate bundle.")
            elif path_parts.suffix.casefold() in FORBIDDEN_SUFFIXES or path_parts.name.casefold().startswith(".env."):
                raise RuntimeError("Archive contains a database, log, key or generated spec file.")
        if archive.testzip() is not None:
            raise RuntimeError("Archive CRC check failed.")
        secret_hits = sum(credential_hits(archive.read(entry), key) for entry in entries)
        if secret_hits:
            raise RuntimeError(f"凭据扫描拒绝归档：命中数={secret_hits}。")
        if kind == "source":
            required = {
                "前端功能/workbench.py", "前端功能/启动软件.cmd", "前端功能/启动经典版.cmd",
                "前端功能/web/package.json", "前端功能/web/package-lock.json", "前端功能/web/src/App.vue",
                "前端功能/web/src/fishing.js", "前端功能/web/src/fishing-art.js", "前端功能/web/src/components/PixelFishing.vue",
                "前端功能/web/src/components/FishingPond.vue", "前端功能/web/src/components/CatchSprite.vue",
                "前端功能/web/src/components/pixel-fishing.css", "前端功能/web/tests/fishing-release-smoke.cjs",
                "前端功能/web/tests/fishing.test.js",
                "其它/需求规则目录/0.4.1像素钓鱼.md",
                "前端功能/web/dist/index.html", "后端功能/reviewdesk/web_api.py", "后端功能/reviewdesk/knowledge.py",
                "后端功能/reviewdesk/manual.py", "其它/README.md", "README.md", "其它/scripts/build_workbench.ps1",
                "后端功能/reviewdesk/ruff_adapter.py", "后端功能/reviewdesk/review_workflow.py",
                "后端功能/reviewdesk/providers.py", "后端功能/reviewdesk/openai_api.py",
                "后端功能/reviewdesk/editor_workflow.py", "后端功能/reviewdesk/windows_trash.py", "其它/tests/test_editor_workflow.py",
                "前端功能/web/src/components/ProjectFileMenu.vue",
                "前端功能/web/src/components/CodeEditor.vue",
                "其它/需求规则目录/0.5.8代码编辑工作区.md",
                "其它/需求规则目录/0.5.9GPT模型更新.md",
                "其它/需求规则目录/0.5.10审查日记.md",
                "其它/需求规则目录/0.5.11面板与文件标签.md",
                "其它/需求规则目录/0.5.12编辑器AI对话.md",
                "其它/需求规则目录/0.5.13流式代码对话.md",
                "后端功能/reviewdesk/editor_chat.py", "后端功能/reviewdesk/chat_stream.py", "其它/tests/test_editor_chat.py",
                "其它/tests/test_editor_chat_stream.py",
                "前端功能/web/src/components/CodeChatPanel.vue", "前端功能/web/tests/code-chat.test.js",
                "前端功能/web/src/components/ChatMarkdown.vue", "前端功能/web/src/chat-stream.js",
                "前端功能/web/tests/chat-stream.test.js",
                "后端功能/reviewdesk/review_journal.py", "其它/tests/test_review_journal.py",
                "后端功能/reviewdesk/lab_evidence.py", "其它/tests/test_lab_evidence.py",
                "前端功能/web/src/components/ReviewJournal.vue", "前端功能/web/tests/review-journal.test.js",
                "其它/tests/test_gpt_review.py",
                "后端功能/reviewdesk/project_sources.py",
                "后端功能/reviewdesk/quality_dimensions.py", "后端功能/reviewdesk/production_store.py",
                "后端功能/reviewdesk/production_workflow.py", "后端功能/reviewdesk/git_review.py",
                "后端功能/reviewdesk/benchmark_comparison.py", "其它/tests/test_benchmark_v5.py",
                "前端功能/web/src/components/ProductionPanel.vue", "其它/tests/test_workflow_v5.py",
                "其它/需求规则目录/0.5开发与验收清单.md",
                "其它/需求规则目录/0.5.1导入范围升级.md", "其它/tests/test_import_limit_v051.py",
                "其它/需求规则目录/0.5.2业务目录导入修复.md", "其它/tests/test_build_package_import.py",
                "其它/需求规则目录/0.5.3简洁工作流.md",
                "其它/需求规则目录/0.5.4工作区布局.md",
                "其它/需求规则目录/0.5.5Codex风格工作区.md",
                "其它/需求规则目录/0.5.6渐进展开工作区.md", "其它/需求规则目录/0.5.7GPT审查.md",
                "前端功能/web/src/components/WorkspaceExplorer.vue",
                "前端功能/web/src/components/WorkbenchIcon.vue",
                "前端功能/web/src/workbench-layout.css", "前端功能/web/src/explorer-utils.js",
                "前端功能/web/tests/build-package-import.test.js",
                "其它/tests/v052_packaged_build_import.py", "前端功能/web/tests/v052-build-import-smoke.cjs",
                "其它/需求规则目录/0.5使用与开发说明.md", "其它/evaluation/v05/cases.json",
                "其它/evaluation/v05/freeze_manifest.json", "其它/evaluation/v05/results.json",
                "其它/scripts/evaluate_v05.py",
                "其它/requirements-classic.txt", "其它/requirements-dev.txt",
                "其它/packaging/reviewdesk-workbench.iss", "其它/licenses-workbench/inventory.json",
                "其它/evaluation/v04/sources.zip", "其它/evaluation/v04/sources.json",
                "其它/evaluation/v04/bench.py", "其它/evaluation/v04/trials.py", "其它/evaluation/v04/test_v04.py",
                "其它/evaluation/v04/trial_template.html", "其它/evaluation/v04/README.md", "后端功能/reviewdesk/query_rewrite.py",
                "其它/evaluation/v04/COMMITMENT.json", "其它/evaluation/v04/PROTOCOL.json",
                "其它/evaluation/v04/development.json", "其它/evaluation/v04/sealed/holdout.json",
                f"其它/requirements-{TAG}-lock.txt", "其它/AGENTS.md",
                "其它/scripts/release_metadata.py", "其它/需求规则目录/0.6.1第一人称鱼塘与版本留存.md",
                "其它/需求规则目录/0.6.2代码工作区与调用图.md", "其它/tests/test_empty_project.py",
                "其它/需求规则目录/0.6.3鱼塘贴图与视觉说明.md",
                "前端功能/web/src/components/NewProjectDialog.vue",
                "前端功能/web/tests/empty-project-workspace.test.js",
                "前端功能/web/src/call-graph.js", "前端功能/web/src/components/CallGraph.vue",
                "前端功能/web/src/components/call-graph.css", "前端功能/web/tests/call-graph.test.js",
                "后端功能/reviewdesk/intent_precompile.py", "后端功能/reviewdesk/generation_workflow.py",
                "后端功能/reviewdesk/ty_adapter.py", "后端功能/reviewdesk/generation_checks.py",
                "后端功能/reviewdesk/acceptance.py", "后端功能/reviewdesk/acceptance_runner.py",
                "后端功能/reviewdesk/project_insights.py", "后端功能/reviewdesk/semantic_search.py",
                "后端功能/reviewdesk/ollama_client.py", "后端功能/reviewdesk/generation_metrics.py",
                "前端功能/web/src/components/GenerationMetrics.vue", "前端功能/web/src/components/AcceptancePanel.vue",
                "前端功能/web/src/components/LabPanel.vue", "前端功能/web/tests/acceptance-browser-smoke.cjs",
                "前端功能/web/tests/lab-browser-smoke.cjs", "其它/需求规则目录/自然语言编程开发与验证.md",
                "后端功能/reviewdesk/source_write_guard.py", "其它/tests/test_generation_write_guard.py",
                "其它/tests/test_generation_boundary_http.py", "其它/tests/test_generation_boundary_input.py",
                "其它/tests/test_generation_boundary_proposal.py", "其它/tests/test_generation_boundary_workflow.py",
                "前端功能/web/src/revision-workflow.js", "前端功能/web/tests/editor-workspace.test.js",
                "前端功能/web/tests/revision-browser-smoke.cjs",
                "前端功能/web/tests/performance-browser-smoke.cjs",
                "其它/需求规则目录/0.6.9运行流畅度.md",
                "其它/需求规则目录/0.6.8保存与版本审查.md",
                "后端功能/reviewdesk/execution_workflow.py", "后端功能/reviewdesk/runtime_process.py",
                "其它/tests/test_generation_v1.py", "其它/tests/test_execution_v1.py",
                "其它/tests/test_openai_json_errors.py",
                "前端功能/web/src/components/GenerationPanel.vue", "前端功能/web/src/components/RunPanel.vue",
                "其它/scripts/prepare_standalone_python.py", "其它/scripts/publish_workbench_bundle.py",
                "其它/scripts/compose_fishing_music.py",
                "其它/scripts/verify_generation_live.py", "其它/scripts/verify_generation_live_workflow.py",
                "其它/需求规则目录/需求块生成与最小记事本.md", "其它/需求规则目录/0.6编译运行与版本交付.md",
                "其它/需求规则目录/0.6生成修复与交付检查.md",
            }
            required.update(f"{FISHING_ART_SOURCE}/{name}" for name in (
                *FISHING_MEDIA_NAMES, "generation.json", "creek-reverie.json"))
            if any(name.startswith("其它/evaluation/") and not name.startswith(("其它/evaluation/v04/", "其它/evaluation/v05/")) for name in names):
                raise RuntimeError("Source archive contains non-allowlisted execution evidence.")
            with zipfile.ZipFile(io.BytesIO(archive.read("其它/evaluation/v04/sources.zip"))) as samples:
                if samples.testzip() or not {"colorama/LICENSE.txt", "iniconfig/LICENSE.txt"}.issubset(samples.namelist()):
                    raise RuntimeError("Frozen experiment sample licenses are missing or corrupted.")
                if any(credential_hits(samples.read(item), key) for item in samples.infolist()):
                    raise RuntimeError("Frozen experiment sample archive contains a credential.")
            if {PurePosixPath(name).parts[0] for name in names} - {"README.md", ".gitignore"} != {"前端功能", "后端功能", "其它"}:
                raise RuntimeError("Source archive must have the three project folders and root metadata only.")
            if not any(name.startswith("其它/示例说明书/") and name.endswith(".md") for name in names):
                raise RuntimeError("Source archive is missing the example manual.")
            asset_prefix = "前端功能/web/dist/assets/"
        else:
            required = {CERTIFI_CA_PATH, "ReviewDeskReading/ReviewDeskReading.exe", "ReviewDeskReading/README.md",
                        "ReviewDeskReading/_internal/python314.dll", "ReviewDeskReading/_internal/web/index.html",
                        "ReviewDeskReading/_internal/licenses/inventory.json",
                        "ReviewDeskReading/_internal/tools/ruff.exe"}
            runtime_prefix = "ReviewDeskReading/_internal/python-runtime/"
            required.update(runtime_prefix + name for name in (
                "python.exe", "python314.dll", "python314.zip", "python314._pth", "runtime-manifest.json"))
            required.update("ReviewDeskReading/需求规则目录/" + name for name in (
                "需求块生成与最小记事本.md", "0.6编译运行与版本交付.md", "0.6生成修复与交付检查.md",
                "0.6.3鱼塘贴图与视觉说明.md", "0.6.9运行流畅度.md"))
            if archive.read(runtime_prefix + "python314._pth").decode("utf-8") != PTH_TEXT:
                raise RuntimeError("Portable Python runtime is not isolated.")
            with zipfile.ZipFile(io.BytesIO(archive.read(runtime_prefix + "python314.zip"))) as stdlib:
                if stdlib.testzip() is not None or any(EXCLUDED_PARTS.intersection(PurePosixPath(name).parts) for name in stdlib.namelist()):
                    raise RuntimeError("Portable standard library contains excluded packages or corrupted data.")
                if any(credential_hits(stdlib.read(item), key) for item in stdlib.infolist()):
                    raise RuntimeError("Portable standard library contains a credential.")
            asset_prefix = "ReviewDeskReading/_internal/web/assets/"
        if not required.issubset(names):
            raise RuntimeError("Archive is missing a required application/source component.")
        if not all(any(name.startswith(asset_prefix) and name.endswith(suffix) for name in names) for suffix in (".js", ".css")):
            raise RuntimeError("Archive lacks production JavaScript or CSS resources.")
        editor_chunks = list((OTHER.parent / "前端功能/web/dist/assets").glob("CodeEditor-*"))
        if not {".js", ".css"}.issubset({chunk.suffix for chunk in editor_chunks}):
            raise RuntimeError("Frontend build lacks lazy-loaded editor JavaScript or styles.")
        for chunk in editor_chunks:
            if asset_prefix + chunk.name not in names or archive.read(asset_prefix + chunk.name) != chunk.read_bytes():
                raise RuntimeError("Archive is missing the matching lazy-loaded editor resources.")
        return {"kind": kind, "file_count": len(entries), "uncompressed_bytes": sum(entry.file_size for entry in entries),
                "crc_ok": True, "required_paths_present": True, "forbidden_paths_absent": True,
                "credential_hits": secret_hits, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def verify_checksums() -> int:
    """Check the release manifest and preserved historical manifests."""
    total = 0
    verified_names = set()
    for manifest in [RELEASE / "SHA256SUMS.txt", *sorted(RELEASE.glob("*-SHA256SUMS.txt"))]:
        rows = manifest.read_text(encoding="ascii").splitlines()
        seen = set()
        for row in rows:
            digest, name = row.split("  ", 1)
            if Path(name).name != name or name in seen:
                raise RuntimeError("Invalid checksum manifest entry.")
            seen.add(name)
            if hashlib.sha256((RELEASE / name).read_bytes()).hexdigest() != digest:
                raise RuntimeError("Release checksum mismatch.")
            total += 1
        if manifest.name.endswith("-SHA256SUMS.txt"):
            prefix = manifest.name.removesuffix("-SHA256SUMS.txt")
            expected = {p.name for p in RELEASE.glob(f"{prefix}-*") if p.suffix in {".exe", ".zip"}}
            # Preserve and validate earlier preview-format artifacts without renaming them.
            if (RELEASE / f"{prefix}.zip").is_file():
                expected.add(f"{prefix}.zip")
            if seen != expected:
                raise RuntimeError(f"Incomplete release manifest: {manifest.name}")
        verified_names.update(seen)
    if verified_names != {p.name for p in RELEASE.iterdir() if p.suffix in {".exe", ".zip"}}:
        raise RuntimeError("Some release files have no checksum entry.")
    return total


def compare_packaged_sources(executable: Path, source_archive: Path) -> dict:
    """Prove frozen Python bytecode and Vue assets belong to the delivered source ZIP."""
    from PyInstaller.archive.readers import CArchiveReader

    def normalize(code: types.CodeType) -> types.CodeType:
        return code.replace(co_filename="", co_consts=tuple(
            normalize(value) if isinstance(value, types.CodeType) else value for value in code.co_consts))

    packaged = CArchiveReader(str(executable))
    pyz = packaged.open_embedded_archive(next(name for name in packaged.toc if name.endswith(".pyz")))
    modules = [name for name in pyz.toc if name == "reviewdesk" or name.startswith("reviewdesk.")]
    with zipfile.ZipFile(source_archive) as source:
        for module in modules:
            path = "后端功能/" + ("reviewdesk/__init__.py" if module == "reviewdesk" else module.replace(".", "/") + ".py")
            source_code = compile(source.read(path), path, "exec", dont_inherit=True)
            if normalize(source_code) != normalize(pyz.extract(module)):
                raise RuntimeError("Frozen backend code differs from the source archive; rebuild before release.")
        entry = compile(source.read("前端功能/workbench.py"), "workbench.py", "exec", dont_inherit=True)
        if normalize(entry) != normalize(marshal.loads(packaged.extract("workbench"))):
            raise RuntimeError("Frozen entry point differs from the source archive.")
        assets = [name for name in source.namelist() if name.startswith("前端功能/web/dist/")]
        for name in assets:
            path = executable.parent / "_internal" / "web" / name.removeprefix("前端功能/web/dist/")
            if not path.is_file() or path.read_bytes() != source.read(name):
                raise RuntimeError("Portable Vue resources differ from the source archive.")
        dist_hashes = {hashlib.sha256(source.read(name)).hexdigest() for name in assets
                       if Path(name).suffix.lower() in {".png", ".wav"}}
        if not all(hashlib.sha256(source.read(f"{FISHING_ART_SOURCE}/{name}")).hexdigest() in dist_hashes
                   for name in FISHING_MEDIA_NAMES):
            raise RuntimeError("Fishing image or audio assets are missing or modified in the portable frontend.")
        audio = source.read(f"{FISHING_ART_SOURCE}/creek-reverie.wav")
        audio_metadata = json.loads(source.read(f"{FISHING_ART_SOURCE}/creek-reverie.json"))
        if audio_metadata.get("sha256") != hashlib.sha256(audio).hexdigest() or audio_metadata.get("bytes") != len(audio):
            raise RuntimeError("Fishing audio metadata does not match the delivered WAV.")
    return {"python_modules_verified": len(modules) + 1, "python_bytecode_matches_source": True,
            "frontend_dist_files_verified": len(assets), "frontend_dist_matches_source_archive": True,
            "generated_fishing_pngs_verified": len(FISHING_ART_NAMES), "generated_fishing_pngs_unchanged": True,
            "fishing_media_files_verified": len(FISHING_MEDIA_NAMES), "fishing_media_unchanged": True,
            "fishing_audio_metadata_matches": True}


def verify_frozen_previews(executable: Path, directory: Path, env: dict) -> dict:
    """Exercise packaged search, previews and editor APIs using disposable files."""
    data = directory / "preview-verification"
    proc = subprocess.Popen([str(executable), "--no-browser", "--data-dir", str(data)], env=env,
                            cwd=directory, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(150):
            try:
                info = json.loads((data / "workbench-instance.json").read_text(encoding="utf-8"))
                base = f"http://127.0.0.1:{info['port']}/api/"
                with urllib.request.urlopen(base + "bootstrap", timeout=2) as response:
                    bootstrap = json.load(response)
                break
            except (OSError, ValueError):
                time.sleep(.2)
        else:
            raise RuntimeError("Packaged preview service failed to start.")

        def open_api(path, payload=None):
            body = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(base + path, data=body,
                headers={"X-ReviewDesk-Token": bootstrap["token"], "Content-Type": "application/json"})
            return urllib.request.urlopen(req, timeout=10)

        def api(path, payload=None):
            with open_api(path, payload) as response:
                return json.load(response)

        def finish(submission):
            for _ in range(150):
                job = api("jobs/" + submission["job_id"])
                if job["status"] not in {"running", "queued"}:
                    if job["status"] != "succeeded":
                        raise RuntimeError("Packaged editor verification job failed.")
                    return job["result"]
                time.sleep(.1)
            raise TimeoutError("Packaged editor verification job timed out.")

        files = [{"path": "utils.py", "content": "import functools\n\n@functools.cache\ndef load_record(key):\n    return key\n"},
                 {"path": "use.py", "content": "from utils import load_record\n\ndef process_job(key):\n    return load_record(key)\n"},
                 {"path": "other.py", "content": "def unrelated(x):\n    return x ** 3\n"}]
        job_id = api("import", {"project_name": "Package verification", "files": files})["job_id"]
        for _ in range(100):
            job = api("jobs/" + job_id)
            if job["status"] not in {"running", "queued"}:
                break
            time.sleep(.1)
        revision = job["result"]["revision_id"]
        query = {"query": "load_record", "groups": ["load_record", "process_job"]}
        hits = api("knowledge/search", dict(query, revision_id=revision))["results"]
        selected = [next(hit["id"] for hit in hits if hit["name"].endswith("." + symbol))
                    for symbol in ("load_record", "process_job")]
        payload = {"revision_id": revision, "budget": 2000, "evidence_selection": dict(query, unit_ids=selected)}
        manual = api("manual/preview", payload)
        review = api("review/preview", dict(payload, use_ruff=False))
        question = "这个项目在哪里缓存读取结果？"
        rewrite = api("query-rewrite/preview", {"query": question})
        gpt_models = [item['id'] for item in bootstrap['review_models'] if item['provider'] == 'openai']
        gpt_previews = [api("review/preview", dict(payload, use_ruff=False, model=model, max_cost_cny="5.00"))
                        for model in gpt_models]
        checks = {"same_source_and_evidence": manual['context'] == review['source_context']
                  and manual['estimated_tokens'] == review['source_estimated_tokens']
                  and all(manual[k] == review[k] for k in ('included_spans', 'evidence')),
                  "review_metadata_in_actual_context": review['context'].endswith(review['source_context'])
                  and 'REVIEW_DATA' in review['context'],
                  "selected_files_only": set(review["included_spans"]) == {"use.py", "utils.py"},
                  "decorator_in_context": "L3: @functools.cache" in review["context"],
                  "rewrite_preview_only_question": rewrite["context"] == question,
                  "gpt_models_available": {'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-sol',
                      'gpt-6-astra', 'gpt-5.4-mini', 'gpt-5.4'}.issubset(gpt_models),
                  "gpt_previews_match_selected_models": [item['model'] for item in gpt_previews] == gpt_models,
                  "gpt_preview_provider_and_price": all(item['provider'] == 'openai'
                      and item['price_source'].startswith('https://developers.openai.com/')
                      and item['budget_usd_to_cny'] == '7.20' for item in gpt_previews),
                  "gpt_reasoning_budget": all(item['max_output_tokens'] == 8192 for item in gpt_previews
                      if item['model'] in ('gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-sol', 'gpt-6-astra'))}

        # A structurally invalid history role rejects the request before provider dispatch.
        # The fixed role also distinguishes the actual chat route from a missing endpoint.
        for provider in ("deepseek", "openai"):
            model = next(item["id"] for item in bootstrap["review_models"] if item["provider"] == provider)
            try:
                api("chat", {"model": model, "path": "draft.py", "content": "value = 2",
                             "question": " ", "history": [{"role": "invalid", "content": "fixture"}]})
            except HTTPError as error:
                detail = json.load(error)["detail"]
                checks[f"offline_chat_endpoint_{provider}"] = error.code == 422 and "history.0.role" in detail
            else:
                raise RuntimeError("The packaged chat endpoint accepted an invalid history role.")
            api("settings/key", {"provider": provider, "key": "offline-stream-fixture", "remember": False})
            question = {"model": model, "path": "draft.py", "content": "value = 2", "question": "value 等于几？"}
            try:
                api("chat/stream", dict(question, max_cost_cny="0.000001"))
            except HTTPError as error:
                checks[f"stream_budget_{provider}"] = error.code == 400 and "超过上限" in json.load(error)["detail"]
            else:
                raise RuntimeError("The packaged stream endpoint accepted an over-budget request.")
            with open_api("chat/stream", dict(question, max_cost_cny="100")) as stream:
                events = [json.loads(line) for line in stream if line.strip()]
                checks[f"stream_offline_failure_{provider}"] = (
                    stream.headers.get_content_type() == "application/x-ndjson" and len(events) == 1
                    and events[0]["type"] == "error" and bool(events[0].get("message")))

        opened = api("editor/open", {"revision_id": revision, "path": "other.py"})
        edited = "def unrelated(x):\n    return x ** 4\n"
        saved = finish(api("editor/save", {"revision_id": revision, "path": "other.py", "content": edited,
                      "expected_sha256": opened["expected_sha256"], "disk_sha256": opened.get("disk_sha256")}))
        old = api("revisions/" + revision)
        current = api("revisions/" + saved["revision_id"])
        checks["editor_upload_new_revision"] = saved["revision_id"] != revision and saved["save_target"] == "workspace"
        checks["editor_history_unchanged"] = next(s["content"] for s in old["sources"] if s["path"] == "other.py") == files[2]["content"]
        checks["editor_saved_source"] = next(s["content"] for s in current["sources"] if s["path"] == "other.py") == edited
        latest_preview = api("review/preview", {"revision_id": saved["revision_id"], "use_ruff": False})
        checks["editor_review_uses_saved_content"] = "return x ** 4" in latest_preview["source_context"]

        fixture = directory / "editor-local-fixture"
        fixture.mkdir()
        target = fixture / "stock.py"
        original_bytes = b"# coding: utf-8\r\nstock = 12\r\n"
        target.write_bytes(original_bytes)
        local_revision = finish(api("import-folder", {"project_name": "Packaged editable directory", "path": str(fixture)}))["revision_id"]
        local = api("editor/open", {"revision_id": local_revision, "path": "stock.py"})
        local_saved = finish(api("editor/save", {"revision_id": local_revision, "path": "stock.py",
                    "content": local["content"].replace("12", "24"), "expected_sha256": local["expected_sha256"],
                    "disk_sha256": local["disk_sha256"]}))
        checks["editor_local_file_saved"] = target.read_bytes() == original_bytes.replace(b"12", b"24")
        checks["bound_folder_rejects_detached_import"] = False
        try:
            api("import", {"project_id": local_saved["project_id"],
                           "files": [{"path": "stock.py", "content": "stock = 36\n"}]})
        except HTTPError as error:
            with error:
                checks["bound_folder_rejects_detached_import"] = (
                    error.code == 400 and "本机目录" in json.load(error)["detail"])
        crlf = finish(api("import", {"project_name": "CRLF review", "new_project": True,
                     "files": [{"path": "main.py", "content": "x = b'%d' % 0\r\nprint(missing)\r\ny = 2\r\n"}]}))
        crlf_job = finish(api("review", {"revision_id": crlf["revision_id"], "use_ai": False}))
        exported = api(f"reviews/{crlf_job['review_id']}/download?format=json")
        checks["crlf_ruff_evidence"] = [(item["start_line"], item["evidence"]) for item in exported["findings"]
                                        if item["rule_id"] == "F821"] == [(2, "print(missing)")]
        checks["bytes_formatting"] = not any(item["rule_id"] == "PY006" for item in exported["findings"])
        formatted = api("editor/format", {"content": "stock={\"battery\":12}\n"})
        checks["editor_bundled_ruff_formats"] = formatted["content"] == 'stock = {"battery": 12}\n'
        offline_review = finish(api("review", {"revision_id": saved["revision_id"],
                                                "use_ruff": False, "use_ai": False}))
        evidence_summary = {"kind": "test", "status": "failed", "environment": {"purpose": "release smoke"},
                            "source_hashes": {item["path"]: item["sha256"] for item in current["sources"]},
                            "summary": "测试样本：来料不足", "metrics": {"run_id": "package-test"}}
        warehouse_step = {"run_id": "package-test", "actor": "warehouse", "title": "登记来料",
                          "detail": "收货数量小于采购数量", "status": "done", "sim_minute": 72}
        lab_zip = io.BytesIO()
        with zipfile.ZipFile(lab_zip, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("reviewdesk-evidence.json", json.dumps(evidence_summary))
            archive.writestr("events.jsonl", json.dumps(warehouse_step))
        request = urllib.request.Request(base + "lab/evidence-preview", data=lab_zip.getvalue(),
            headers={"X-ReviewDesk-Token": bootstrap["token"], "Content-Type": "application/zip"})
        with urllib.request.urlopen(request, timeout=10) as response:
            evidence_preview = json.load(response)
        imported_evidence = api("revisions/" + saved["revision_id"] + "/evidence", evidence_preview)
        journal_path = "projects/" + saved["project_id"] + "/journal"
        journal = api(journal_path)
        events = journal["events"]
        checks["journal_import_and_edit"] = (
            any(event["kind"] == "import" and event["revision_id"] == revision for event in events)
            and any(event["kind"] == "edit" and event["revision_id"] == saved["revision_id"] for event in events))
        checks["journal_saved_review"] = any(
            event["kind"] == "review" and event["revision_id"] == saved["revision_id"]
            and event["review_id"] == offline_review["review_id"]
            and event["finding_count"] == offline_review["finding_count"] for event in events)
        checks["journal_lab_evidence"] = any(
            event["kind"] == "evidence" and event["evidence_id"] == imported_evidence["id"]
            and event["match_status"] == "matched" and event["status"] == "failed"
            and any(step["title"] == "登记来料" and step["actor"] == "仓管员 / 质检"
                    and step["sim_minute"] == 72 for step in event["lab_events"])
            for event in events)
        checks["journal_project_scope"] = (journal["project_id"] == saved["project_id"]
            and all(event["revision_id"] in {revision, saved["revision_id"]} for event in events))
        first_page = api(journal_path + "?limit=1")
        second_page = api(journal_path + "?" + urlencode({"limit": 1, "cursor": first_page["next_cursor"]}))
        checks["journal_cursor"] = (first_page["events"] == events[:1] and second_page["events"] == events[1:2])
        blank = finish(api(f"revisions/{saved['revision_id']}/files",
                           {"files": [{"path": "orders.py", "content_base64": ""}]}))
        opened_blank = api("editor/open", {"revision_id": blank["revision_id"], "path": "orders.py"})
        checks["new_tab_file"] = (blank["project_id"] == saved["project_id"] and opened_blank["content"] == ""
                                  and opened_blank["save_target"] == "workspace")
        checks["journal_opens_added_file"] = any(
            event["revision_id"] == blank["revision_id"] and event.get("path") == "orders.py"
            and event["title"] == "添加 1 个文件" for event in api(journal_path)["events"])
        stock_update = b"received = 8\r\n"
        added = finish(api(f"revisions/{local_saved['revision_id']}/files", {"files": [
            {"path": "receive.py", "content_base64": base64.b64encode(stock_update).decode("ascii")}]}))
        opened_file = api("editor/open", {"revision_id": added["revision_id"], "path": "receive.py"})
        checks["add_existing_file_to_folder"] = ((fixture / "receive.py").read_bytes() == stock_update
                                                  and opened_file["save_target"] == "file"
                                                  and added["project_id"] == local_saved["project_id"])

        def snapshot_files(revision_id):
            return {source["path"]: source["content"] for source in api(f"revisions/{revision_id}")["sources"]}

        removed_blank = finish(api(f"revisions/{blank['revision_id']}/files/delete", {"path": "orders.py"}))
        uploaded_files = snapshot_files(removed_blank["revision_id"])
        checks["delete_uploaded_file"] = (removed_blank["project_id"] == saved["project_id"]
                                         and "orders.py" not in uploaded_files
                                         and uploaded_files == snapshot_files(saved["revision_id"]))
        checks["deleted_uploaded_file_in_history"] = (
            snapshot_files(blank["revision_id"]) == {**uploaded_files, "orders.py": opened_blank["content"]})

        removed_local = finish(api(f"revisions/{added['revision_id']}/files/delete", {"path": "receive.py"}))
        remaining_files = snapshot_files(removed_local["revision_id"])
        checks["delete_file_from_project_directory"] = (
            removed_local["project_id"] == local_saved["project_id"] and not (fixture / "receive.py").exists()
            and target.read_bytes() == original_bytes.replace(b"12", b"24")
            and "receive.py" not in remaining_files and remaining_files == snapshot_files(local_saved["revision_id"]))
        checks["deleted_local_file_in_history"] = (
            snapshot_files(added["revision_id"]) == {**remaining_files, "receive.py": opened_file["content"]})
        checks["delete_creates_latest_revision"] = all(
            [item["id"] for item in api(f"projects/{after['project_id']}/revisions")["revisions"][:2]]
            == [after["revision_id"], before["revision_id"]]
            for before, after in ((blank, removed_blank), (added, removed_local)))
        checks["journal_records_removed_files"] = all(
            any(event["kind"] == "remove" and event["title"] == "删除项目文件" and event.get("path") == name
                and event["revision_id"] == result["revision_id"] and event["file_count"] == len(files_after)
                for event in api(f"projects/{result['project_id']}/journal")["events"])
            for result, name, files_after in ((removed_blank, "orders.py", uploaded_files),
                                               (removed_local, "receive.py", remaining_files)))
        empty_project = finish(api("import", {"project_name": "空项目文件操作", "new_project": True,
                                              "files": [{"path": "first.py", "content": "value = 1\n"}]}))
        emptied = finish(api(f"revisions/{empty_project['revision_id']}/files/delete", {"path": "first.py"}))
        refilled = finish(api(f"revisions/{emptied['revision_id']}/files", {
            "files": [{"path": "next.py", "content_base64": ""}]}))
        checks["add_file_after_removing_last_file"] = (
            empty_project["project_id"] == emptied["project_id"] == refilled["project_id"]
            and snapshot_files(emptied["revision_id"]) == {}
            and snapshot_files(refilled["revision_id"]) == {"next.py": ""})
        demo = finish(api("generation/demo", {}))
        preview = api("generation/preview", {"revision_id": demo["revision_id"], "mode": "demo"})
        proposal = finish(api("generation/generate", {"preview_id": preview["preview_id"]}))
        checks["natural_preview"] = bool(preview["plan"]["items"] and preview["context_map"])
        checks["natural_tools"] = proposal["checks"]["complete"] and proposal["usage"] is None
        applied = finish(api("generation/apply", {"proposal_id": proposal["proposal_id"],
                                                  "revision_id": demo["revision_id"]}))
        demo_revision = applied["revision_id"]
        checks["natural_history"] = bool(api("generation/memory/" + demo_revision)["history"])
        checks["natural_compile"] = api("execution/compile", {"revision_id": demo_revision})["status"] == "passed"
        # This is a deterministic, internal demo in a new data directory. Never run imported sources.
        run_id = api("execution/start", {"revision_id": demo_revision, "entry_path": "controller.py"})["run_id"]
        for _ in range(150):
            demo_run = api("execution/runs/" + run_id)
            if demo_run["status"] != "running":
                break
            time.sleep(.1)
        checks["natural_run"] = (demo_run["status"] == "succeeded"
                                 and demo_run["stdout"].splitlines() == ["全部结果: 2", "高风险: 1", "低风险: 1"])
        example = {"mode": "stdio", "path": "controller.py", "function": "", "input": "",
                   "expected": "全部结果: 2\n高风险: 1\n低风险: 1"}
        suite = api("acceptance/confirm", {"revision_id": demo_revision, "cases": [example]})
        accepted = finish(api("acceptance/run", {"revision_id": demo_revision, "suite_id": suite["id"],
                                                 "confirmed": True}))
        checks["natural_acceptance"] = (accepted["passed"] == accepted["total"] == 1
                                        and accepted["results"][0]["passed"]
                                        and api("acceptance/" + demo_revision)["suites"][0]["cases"] == [example])
        overview = api("lab/architecture/" + demo_revision)
        checks["lab_graph"] = len(overview["nodes"]) == 3 and bool(overview["edges"])
        hits = finish(api("lab/search", {"revision_id": demo_revision, "query": "筛选风险", "model": ""}))
        checks["lab_concept_search"] = hits["mode"] == "local" and bool(hits["results"])
        profile = finish(api("lab/profile", {"revision_id": demo_revision, "entry_path": "controller.py",
                                              "stdin": "", "confirmed": True}))
        checks["lab_profiler"] = any(row["name"] == "show_results" and row["calls"] > 0
                                      for row in profile["hotspots"])
        rows = api("lab/metrics/" + demo_revision)["attempts"]
        checks["lab_metrics"] = (len(rows) == 1 and rows[0]["mode"] == "demo"
                                 and rows[0]["version"] == demo_revision and rows[0]["input"] is None
                                 and rows[0]["tests"]["passed"] == 1 and rows[0]["files"] == 3)
        if not all(checks.values()):
            raise RuntimeError("Packaged verification failed: " + ", ".join(k for k, v in checks.items() if not v))
        api("shutdown", {})
        proc.wait(15)
        return dict(checks, version=bootstrap["version"], build_id=bootstrap["build_id"],
                    selected_files=sorted(review["included_spans"]), api_called=False, ok=True)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(10)


def main() -> None:
    """Run final validation only after installer, portable and source archives freeze."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lightweight", action="store_true", help="Skip unchanged legacy HTTP workflows; retain archive/source/runtime and frozen smoke checks.")
    arguments = parser.parse_args()
    evidence = (OTHER / "verification").resolve()
    key = credential_bytes()
    portable = RELEASE / f"{PREFIX}-Portable-win-x64.zip"
    source = RELEASE / f"{PREFIX}-Source.zip"
    report = {"api_called": False, "credential_available": bool(key),
              "verified_at": datetime.now(timezone.utc).isoformat(),
              "portable": inspect_zip(portable, "portable", key),
              "source": inspect_zip(source, "source", key), "checksum_entries_verified": verify_checksums()}
    destination = (evidence / (f"{TAG}-extracted-" + uuid.uuid4().hex[:10])).resolve()
    if not destination.is_relative_to(evidence) or destination.exists():
        raise RuntimeError("Unsafe or existing extraction directory.")
    destination.mkdir()
    with zipfile.ZipFile(portable) as archive:
        for entry in archive.infolist():
            target = (destination / entry.filename).resolve()
            if not target.is_relative_to(destination):
                raise RuntimeError("Extraction path left the verification directory.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(entry))
    executable = destination / "ReviewDeskReading" / "ReviewDeskReading.exe"
    report["embedded"] = embedded_credential_scan(executable, key)
    if report["embedded"]["embedded_credential_hits"]:
        raise RuntimeError("内嵌模块凭据扫描未通过；不运行解压程序。")
    report["source_consistency"] = compare_packaged_sources(executable, source)
    report["independent_python"] = verify_runtime(executable.parent / "_internal" / "python-runtime", evidence / f"{TAG}-extracted-runtime.json")
    env = dict(os.environ)
    # os.environ is case-insensitive on Windows; a copied dict is not.
    system_root = os.environ["SystemRoot"]
    env["PATH"] = os.path.join(system_root, "System32") + os.pathsep + system_root
    env["PYTHONPATH"] = "C:\\ReviewDesk-No-Python"
    env.pop("PYTHONHOME", None)
    smoke = destination / "portable-smoke.json"
    data = destination / "user-data"
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    completed = subprocess.run([str(executable), "--no-browser", "--data-dir", str(data), "--smoke-test", str(smoke)],
                               cwd=destination, env=env, startupinfo=startup,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=180, check=False)
    if completed.returncode or not smoke.is_file():
        raise RuntimeError("Extracted portable application failed to run.")
    result = json.loads(smoke.read_text(encoding="utf-8"))
    if (not all(result.get(field) for field in ("ok", "frozen", "auto_exported", "download_verified",
                                              "frontend_served", "review_saved", "ruff_verified", "quality_dimensions",
                                              "specification_snapshot", "external_evidence", "verification_record",
                                              "idempotent_submission", "review_journal"))
            or result.get("api_called") or result.get("source_executed") or result.get("version") != VERSION
            or result.get("build_id") != RELEASE_INFO["build_id"]):
        raise RuntimeError("Extracted portable smoke assertions failed.")
    previews = {"skipped": True, "reason": "Unchanged legacy HTTP workflows; lightweight UI release verification."}
    if not arguments.lightweight:
        # Exercise the frozen HTTPX transport and its NDJSON error path entirely on this machine.
        proxy_hosts = []

        class OfflineProxy(BaseHTTPRequestHandler):
            def do_CONNECT(self):
                proxy_hosts.append(self.path)
                self.send_error(503)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), OfflineProxy) as proxy:
            worker = Thread(target=proxy.serve_forever, daemon=True)
            worker.start()
            local_env = {k: v for k, v in env.items() if not k.upper().endswith("_PROXY")
                         and k.upper() not in {"SSL_CERT_FILE", "SSL_CERT_DIR"}}
            local_env.update(HTTPS_PROXY=f"http://127.0.0.1:{proxy.server_port}", NO_PROXY="127.0.0.1,localhost")
            try:
                previews = verify_frozen_previews(executable, destination, local_env)
            finally:
                proxy.shutdown()
                worker.join()
        if sorted(proxy_hosts) != ["api.deepseek.com:443", "api.openai.com:443"]:
            raise RuntimeError("The packaged stream did not use the isolated proxy for both providers.")
        previews["offline_proxy_verified"] = True
        (evidence / f"{TAG}-packaged-verification.json").write_text(json.dumps(previews, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report.update(extracted_run=result, packaged_previews=previews, extracted_path=str(destination), system_only_path=env["PATH"],
                  process_exit=completed.returncode, other_physical_computer_tested=False, ok=True)
    (evidence / f"{TAG}-archive-validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
