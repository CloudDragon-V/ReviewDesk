"""Local code-reading workspace: immutable knowledge, jobs and long manuals."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import logging
from pathlib import Path
import threading
import time
from typing import Callable
from uuid import uuid4

from .analysis import analyze_sources, scan_project
from .api import ApiError
from .demo_project import DEMO_FILES
from .models import SourceFile, Usage
from .service import scrub
from .storage import CredentialStore, app_data_dir
from .workbench_store import WorkbenchStore
from .review_workflow import ReviewWorkflow
from .production_workflow import ProductionWorkflow
from .editor_workflow import EditorWorkflow

APP_VERSION = "0.8.0"
BUILD_ID = "20261212.7"


class Workbench(ReviewWorkflow, ProductionWorkflow, EditorWorkflow):
    """One bounded worker, durable status, and no automatic external calls."""

    def __init__(self, directory: Path | None = None):
        from .knowledge import KnowledgeStore
        self.directory = Path(directory) if directory else app_data_dir()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.knowledge = KnowledgeStore(self.directory / "knowledge.db")
        self.store = WorkbenchStore(self.directory)
        self.store.recover_jobs()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reading-workbench")
        self.lock = threading.RLock()
        self.pending = 0
        self.closed = False
        self.session_key = ""
        self.openai_session_key = ""
        self.previews: dict[str, dict] = {}
        self.futures = {}
        self._execution = None

    def execution(self):
        """Create the explicit project runner only when its UI is used."""
        with self.lock:
            if self.closed:
                raise ValueError('工作台正在关闭，不能再编译或运行。')
            if self._execution is None:
                from .execution_workflow import ExecutionManager
                self._execution = ExecutionManager(self)
            return self._execution

    def execution_active(self) -> bool:
        return bool(self._execution and self._execution.has_active())

    @staticmethod
    def _credential(provider: str) -> CredentialStore:
        targets = {'deepseek': 'ReviewDesk/DeepSeek', 'openai': 'ReviewDesk/OpenAI'}
        if provider not in targets:
            raise ValueError('请选择 DeepSeek 或 GPT。')
        return CredentialStore(targets[provider])

    def key(self, provider: str = 'deepseek') -> str:
        """Read a session or OS credential without exposing it through API."""
        credential = self._credential(provider)
        session_key = self.session_key if provider == 'deepseek' else self.openai_session_key
        if session_key:
            return session_key
        try:
            return credential.get_key()
        except RuntimeError:
            return ""

    def set_key(self, key: str, remember: bool, provider: str = 'deepseek') -> None:
        """Persist only when explicitly requested by the settings form."""
        credential = self._credential(provider)
        if not isinstance(key, str) or not key.strip() or len(key) > 512:
            raise ValueError("密钥不能为空，且不得超过 512 个字符。")
        if remember:
            credential.set_key(key)
        if provider == 'deepseek':
            self.session_key = key.strip()
        else:
            self.openai_session_key = key.strip()

    def _register_preview(self, kind: str, **payload) -> str:
        """Register a one-use preview in the shared ten-minute cache."""
        with self.lock:
            now = time.monotonic()
            self.previews = {key: entry for key, entry in self.previews.items() if now - entry["created"] < 600}
            if len(self.previews) >= 32:
                self.previews.pop(next(iter(self.previews)))
            identifier = uuid4().hex
            self.previews[identifier] = {"kind": kind, "created": now, **payload}
            return identifier

    def preview_rewrite(self, query: str, model: str, max_cost_cny: str) -> dict:
        from .query_rewrite import preview_query
        prepared = preview_query(query, model, max_cost_cny)
        return {**prepared, "preview_id": self._register_preview("rewrite", prepared=prepared)}

    def start_rewrite(self, preview_id: str) -> str:
        from .query_rewrite import rewrite_query
        key = self.key()
        if not key:
            raise ValueError("请先设置 DeepSeek 密钥，或直接使用本地检索。")

        def run(job_id: str) -> dict:
            model = prepared["model"]
            unknown = Usage(model=model, note="搜索词改写用量未知，请查看平台账单。")
            self.store.record_usage(job_id, "submitted", asdict(unknown))
            try:
                groups, usage = rewrite_query(prepared, key)
            except ApiError as exc:
                self.store.record_usage(job_id, "failed_with_usage" if exc.usage and exc.usage.actual
                                        else "outcome_unknown", asdict(exc.usage or unknown))
                raise
            self.store.record_usage(job_id, "response_received", asdict(usage))
            return {"query": prepared["context"], "groups": groups, "usage": asdict(usage)}

        with self.lock:
            preview = self.previews.get(preview_id)
            if not preview or preview["kind"] != "rewrite" or time.monotonic()-preview["created"] >= 600:
                raise ValueError("请重新预览改写问题与费用。")
            prepared = preview["prepared"]
            job_id = self.submit("rewrite", run)
            self.previews.pop(preview_id)
            return job_id

    def delete_key(self, provider: str = 'deepseek') -> None:
        """Clear this application credential and its memory-only override."""
        self._credential(provider).delete_key()
        if provider == 'deepseek':
            self.session_key = ""
        else:
            self.openai_session_key = ""

    def submit(self, kind: str, function: Callable[[str], dict], *,
               client_request_id: str | None = None, fingerprint: str | None = None) -> str:
        """Limit queued tasks to prevent repeated clicks exhausting memory."""
        def execute() -> None:
            failure = None
            try:
                self.store.record_stage(identifier, 'started', '开始处理已登记的任务')
                self.store.update_job(identifier, "running", 5, "开始处理")
                result = function(identifier)
            except Exception as exc:
                failure = exc
            # Once HTTP clients see a terminal status, deletion must also see
            # completed queue bookkeeping. Keep both under the deletion lock.
            with self.lock:
                try:
                    if failure is not None:
                        raise failure
                    message = ("说明书已保存；自动导出失败，可下载正文或仅重试导出。"
                               if result.get("export_status") == "failed" else "处理完成")
                    self.store.update_job(identifier, "succeeded", 100, message, result)
                    # A missing progress entry must not demote an already committed
                    # result or make a successfully retired checkpoint necessary.
                    try:
                        self.store.record_stage(identifier, 'complete', message)
                    except Exception:
                        logging.warning("Job %s completed without a final stage entry", identifier)
                except (ValueError, RuntimeError, OSError) as exc:
                    message = scrub(str(exc))[:1000] or "处理失败，请缩小项目后重试。"
                    self.store.update_job(identifier, "failed", 100, "处理失败", error=message)
                    self.store.record_stage(identifier, 'failed', '处理失败；已保存的阶段和用量回执保留。')
                except Exception:
                    logging.error("Job %s failed; error category captured without source or credentials", identifier,
                                  exc_info=False)
                    self.store.update_job(identifier, "failed", 100, "处理失败",
                                          error="处理时出现异常；已有版本和说明书保留，请缩小输入后重试。")
                    self.store.record_stage(identifier, 'failed', '处理失败；请查看已有结果与用量回执。')
                finally:
                    finished(None)

        def finished(future) -> None:
            with self.lock:
                # A cancelled queued task is cleaned by its callback; running
                # tasks already finish bookkeeping alongside terminal status.
                if self.futures.pop(identifier, None) is not None:
                    self.pending -= 1

        # Queue and close share a lock; a shutdown cannot strand a queued job.
        with self.lock:
            previous = self.store.find_submission(kind, client_request_id, fingerprint)
            if previous:
                return previous
            if self.closed:
                raise ValueError("后台正在退出，请重新启动软件。")
            if self.pending >= 4:
                raise ValueError("已有四个任务正在处理或排队，请等待完成。")
            identifier, created = self.store.reserve_job(kind, client_request_id, fingerprint)
            if not created:
                return identifier
            self.pending += 1
            try:
                future = self.executor.submit(execute)
                self.futures[identifier] = future
                future.add_done_callback(finished)
            except RuntimeError:
                self.pending -= 1
                self.store.update_job(identifier, "failed", 100, "任务未提交",
                                      error="后台已关闭；未发送模型请求，请重新打开软件。")
                raise ValueError("后台已关闭，请重新打开软件。") from None
        return identifier

    def wait_for_job(self, identifier: str) -> dict:
        """Wait off the GUI thread for this process's job, then read its durable status."""
        from concurrent.futures import CancelledError

        with self.lock:
            future = self.futures.get(identifier)
        if future is not None:
            try:
                future.result()
            except CancelledError:
                # cancel_job publishes cancellation while holding the workspace lock.
                with self.lock:
                    return self.store.get_job(identifier)
        return self.store.get_job(identifier)

    def cancel_job(self, identifier: str) -> dict:
        """Cancel only queued work; an already sent paid request cannot be undone."""
        with self.lock:
            self.store.get_job(identifier)
            future = self.futures.get(identifier)
            if future is None or not future.cancel():
                raise ValueError("任务已经开始或结束，不能撤回；已发送的模型请求可能计费，请等待并查看任务记录。")
            self.store.update_job(identifier, "cancelled", 0, "已取消排队任务；未发送本次模型请求。")
            self.store.record_stage(identifier, 'cancelled', '已取消排队任务，未发送请求。')
            return self.store.get_job(identifier)

    def recover_review_job(self, identifier: str) -> dict:
        """Resume only publishing a completed report; never repeat model inference."""
        from .storage import result_from_dict
        with self.lock:
            job = self.store.get_job(identifier)
            if job['status'] == 'succeeded':
                return job
            checkpoint = self.store.get_checkpoint(identifier)
            if job['status'] not in {'failed', 'interrupted'} or not checkpoint or checkpoint['kind'] != 'review_result':
                raise ValueError('没有可恢复保存的完整报告；不会自动重发模型请求，请核对任务记录。')
            saved = checkpoint['payload']
            self.knowledge.require_revision(saved['revision_id'])
            report = result_from_dict(saved['report'])
            self.store.record_stage(identifier, 'recovering', '只恢复已完成报告的保存，不调用模型。')
            published = self._review_store().save(saved['revision_id'], report, task_id=identifier)
            result = {'review_id': published['id'], 'revision_id': saved['revision_id'],
                      'mode': report.mode, 'finding_count': len(report.findings), 'recovered_without_api': True}
            self.store.record_stage(identifier, 'report_saved', '已恢复保存报告，未重新发送请求。')
            self.store.update_job(identifier, 'succeeded', 100, '报告已恢复保存，未重新调用模型。', result)
            return self.store.get_job(identifier)

    def create_empty_project(self, name: str = "未命名 Python 项目") -> str:
        """Create a distinct zero-file project through the normal snapshot transaction."""
        if (not isinstance(name, str) or not name.strip() or len(name) > 150
                or any(ord(character) < 32 for character in name)):
            raise ValueError("项目名称须为 1 至 150 个字符，不能为空或包含控制字符。")

        def create(job: str) -> dict:
            result = self._index(job, name, [], "python", new_project=True)
            return {**result, "empty_project": True}

        return self.submit("create_project", create)

    def import_files(self, name: str, files: list[dict], language: str = "python", *,
                     project_id: str | None = None, root_prefix: str | None = None,
                     new_project: bool = False) -> str:
        """Validate before queueing and preserve a stable sanitized snapshot."""
        from .project_sources import prepare_uploaded_sources
        if project_id is not None:
            if new_project:
                raise ValueError("新建项目与导入现有项目版本不能同时选择。")
            self.knowledge.snapshot_project(project_id)
        sources, limitations = prepare_uploaded_sources(files, language, root_prefix=root_prefix)
        return self.submit("import", lambda job: self._index(
            job, name, sources, language, limitations, project_id=project_id, new_project=new_project))

    def import_folder(self, name: str, path: str, language: str = "python", *,
                      project_id: str | None = None, allow_empty: bool = False) -> str:
        """Read only the local folder deliberately chosen by the current user."""
        from .languages import get_adapter
        get_adapter(language)
        if language != "python":
            raise ValueError("目录导入目前仅支持 Python。")
        target = Path(path).expanduser().absolute()
        if not target.is_dir():
            raise ValueError("项目目录不存在，请填写本机已有的文件夹路径。")

        def index(job: str) -> dict:
            self.store.update_job(job, "running", 10, "只读扫描 Python 文件")
            from .project_sources import prepare_uploaded_sources
            snapshot = scan_project(target, analyze=False)
            sources, limitations = ([], [])
            if snapshot.files or (not project_id and not allow_empty):
                sources, limitations = prepare_uploaded_sources([asdict(s) for s in snapshot.files], language)
            return self._index(job, name or target.name, sources, language,
                               snapshot.limitations + limitations, project_id=project_id,
                               source_path=str(target.resolve()))
        return self.submit("import", index)

    def refresh_project(self, project_id: str) -> str:
        """Refresh a remembered folder, or explicitly recheck an uploaded snapshot."""
        project = self.knowledge.get_project(project_id)
        if project["source_path"]:
            return self.import_folder(project["name"], project["source_path"], project_id=project_id)

        def refresh(job: str) -> dict:
            # An earlier queued save may have published a new version since the click.
            current = self.knowledge.snapshot_project(project_id)
            revision = self.knowledge.get_revision(current["latest_revision_id"])
            sources = [SourceFile(item["path"], item["content"], item["sha256"]) for item in revision["sources"]]
            limitations = ["本次复查保存的源码快照。如需检查源文件改动，请导入新版本。"]
            return self._index(job, current["name"], sources, revision["language"], limitations,
                               project_id=project_id, expected_revision_id=current["latest_revision_id"])

        return self.submit("refresh", refresh)

    def import_demo(self) -> str:
        """Import teaching examples exactly as user source data."""
        return self.import_files("购物订单 · 三模块教学示例",
                                 [{"path": path, "content": content} for path, content in DEMO_FILES.items()])

    def _index(self, job: str, name: str, sources: list[SourceFile], language: str,
               extra_limitations: list[str] | None = None, *, project_id: str | None = None,
               source_path: str | None = None, new_project: bool = False,
               expected_revision_id: str | None = None) -> dict:
        from .editor_workflow import _editor_program
        from .understanding import ANALYSIS_VERSION
        from .review_workflow import REVIEW_ENGINE_VERSION
        name = scrub(name.strip()) or "未命名 Python 项目"
        cached = self.knowledge.find_unchanged_revision(
            name, sources, language, ANALYSIS_VERSION, REVIEW_ENGINE_VERSION,
            project_id=project_id, source_path=source_path, new_project=new_project)
        if cached:
            cached["limitations"] = list(dict.fromkeys(extra_limitations or []))
            cached["source_path"] = self.knowledge.get_project(cached["project_id"])["source_path"]
            cached["refresh_mode"] = "folder" if cached["source_path"] else "snapshot"
            return cached
        self.store.update_job(job, "running", 25, "解析函数、调用与变量变化")
        program = _editor_program(sources, language, extra_limitations or [],
                                  review_version=REVIEW_ENGINE_VERSION, check=analyze_sources)
        if new_project and not sources:
            program["creation"] = {"kind": "empty_project", "source": "new_project"}
        self.store.update_job(job, "running", 75, "保存版本快照与可检索代码单元")
        result = self.knowledge.save_revision(name, sources, program, project_id=project_id,
                                              source_path=source_path, new_project=new_project, latest_only=True,
                                              expected_revision_id=expected_revision_id)
        result["limitations"] = program["limitations"]
        result["source_path"] = self.knowledge.get_project(result["project_id"])["source_path"]
        result["refresh_mode"] = "folder" if result["source_path"] else "snapshot"
        result["unchanged"] = not result["created"]
        return result

    def get_revision(self, identifier: str) -> dict:
        """Expose one immutable version and the review findings that belong to it."""
        revision = self.knowledge.get_revision(identifier)
        revision["findings"] = revision["program"].get("findings", [])
        return revision

    def project_journal(self, project_id: str, limit: int = 50, cursor: str | None = None) -> dict:
        """Return project history across its code versions, reports and evidence."""
        from .review_journal import read_project_journal
        return read_project_journal(self, project_id, limit, cursor)

    def _prepared(self, request: dict) -> dict:
        from .manual_ai import prepare_context, preview_request
        from .manual_scope import select_scope
        selection = request.get("evidence_selection")
        if selection:
            if request.get("scope_path") or request.get("scope_symbol"):
                raise ValueError("定向说明请使用所选证据作为范围。")
            revision = self.get_revision(request["revision_id"])
            hits = self.knowledge.selected_hits(revision["revision_id"], selection)
            prepared = prepare_context(revision, hits, selection["query"], request.get("budget", 24000), targeted=True)
            return preview_request(prepared, request.get("model", "deepseek-flash"), request.get("max_cost_cny", "0.20"))
        revision = select_scope(self.get_revision(request["revision_id"]),
                                request.get("scope_path", ""), request.get("scope_symbol", ""))
        focus = request.get("focus", "")
        query = focus or "入口 主流程 函数 输入 返回 变量 调用 计算 保存"
        hits = self.knowledge.search(request["revision_id"], query, limit=8, strategy="hybrid")
        paths = {source['path'] for source in revision['sources']}
        hits = [hit for hit in hits if hit['path'] in paths]
        if request.get('scope_symbol'):
            symbol = next(s for s in revision['program']['symbols'] if s['id'] == request['scope_symbol'])
            hits = [hit for hit in hits if symbol['start_line'] <= hit['start_line']
                    and hit['end_line'] <= symbol['end_line']]
        return preview_request(prepare_context(revision, hits, focus, request.get("budget", 24000)),
                               request.get("model", "deepseek-flash"), request.get("max_cost_cny", "0.20"))

    @staticmethod
    def _preview_parameters(request: dict) -> tuple:
        return tuple(request.get(k, default) for k, default in (
            ("revision_id", None), ("focus", ""), ("budget", 24000),
            ("model", "deepseek-flash"), ("max_cost_cny", "0.20"),
            ("detail", "summary"), ("scope_path", ""), ("scope_symbol", ""), ("evidence_selection", None)))

    def preview_manual(self, request: dict) -> dict:
        """Freeze exact context for a one-use, ten-minute send confirmation."""
        prepared = self._prepared(request)
        identifier = self._register_preview("manual", prepared=prepared, parameters=self._preview_parameters(request))
        return {**prepared, "preview_id": identifier}

    def generate_manual(self, request: dict) -> str:
        """Always retain a complete offline manual even when AI enhancement fails."""
        from .manual_scope import select_scope, build_scoped_document
        self.get_revision(request["revision_id"])
        prepared, preview, api_key = None, None, ""
        if request.get("use_ai"):
            api_key = self.key()
            if not api_key:
                raise ValueError("请先在设置中填写 DeepSeek API Key。")
            with self.lock:
                preview = self.previews.get(request.get("preview_id"))
                if (not preview or preview.get("kind") != "manual" or time.monotonic()-preview["created"] >= 600
                        or preview["parameters"] != self._preview_parameters(request)):
                    raise ValueError("请重新预览并确认本次将发送的源码与费用。")
                prepared = preview["prepared"]

        def generate(job: str) -> dict:
            revision = self.get_revision(request["revision_id"])
            self.store.update_job(job, "running", 20, "撰写模块、函数、调用与变量的完整静态说明")
            selection = request.get("evidence_selection")
            if selection:
                from .manual import source_reference, _text
                if request.get("scope_path") or request.get("scope_symbol"):
                    raise ValueError("定向说明请使用所选证据作为范围。")
                evidence = prepared
                if evidence is None:
                    from .manual_ai import prepare_context
                    hits = self.knowledge.selected_hits(revision["revision_id"], selection)
                    evidence = prepare_context(revision, hits, selection["query"], request.get("budget", 24000), targeted=True)
                rows = ["# 定向代码说明", "", _text(selection["query"]), "", "本次所选源码", ""]
                for item in evidence["evidence"]:
                    link = source_reference(item["path"], item["start_line"], item["end_line"])
                    rows.append(f"- {item['id']} {link} {_text(item['reason'])}")
                markdown, parts = "\n".join(rows), []
            else:
                scoped = select_scope(revision, request.get('scope_path', ''), request.get('scope_symbol', ''))
                markdown, parts = build_scoped_document(scoped, request.get('detail', 'summary'))
            markdown = scrub(markdown)
            parts = [{"title": scrub(part['title']), "markdown": scrub(part['markdown'])} for part in parts]
            # Validate before any paid call and reserve room for generation metadata.
            if len(markdown) > 1_850_000:
                raise ValueError("该项目的完整说明超过单份文档容量，请分模块导入后生成；尚未发送模型请求。")
            if prepared is not None and len(markdown) > 1_600_000:
                raise ValueError("该项目静态说明已很长，请先使用离线说明，或分模块生成模型讲解；尚未产生本次 API 调用。")
            mode, usage = "local", asdict(Usage(note="离线静态讲解，未调用模型 API。"))
            limitations = list(revision["program"].get("limitations", []))
            if prepared is not None:
                from .manual_ai import expand_manual
                self.store.update_job(job, "running", 55, "DeepSeek 正在生成讲解")
                limitations.extend(prepared["limitations"])
                self.store.record_usage(job, "submitted", asdict(Usage(model=request.get("model", "deepseek-flash"),
                                                                      note="模型请求已提交，结果或用量尚未返回。")))
                try:
                    prose, usage, warnings = expand_manual(prepared, api_key, request.get("model", "deepseek-flash"))
                    self.store.record_usage(job, "response_received", usage)
                    mode = "ai"
                    title, _, details = markdown.partition("\n")
                    markdown = (title + "\n\n## DeepSeek 辅助讲解\n\n"
                                "先阅读整体讲解，再通过源码引用查看具体实现。\n\n"
                                + prose + "\n\n---\n\n## 静态结构与逐项源码索引\n" + details)
                    limitations.extend(warnings)
                except ApiError as exc:
                    mode = "partial"
                    usage = asdict(exc.usage or Usage(model=request.get("model", "deepseek-flash"),
                                                      note="模型请求失败，是否产生费用未知，请检查平台账单。"))
                    self.store.record_usage(job, "failed_with_usage" if usage["actual"] else "outcome_unknown", usage)
                    limitations.append("模型辅助讲解未完成：" + str(exc))
                    markdown += "\n\n## 模型讲解状态\n\n" + str(exc) + " 完整静态说明已保留。\n"
            markdown += ("\n\n## 本次生成记录\n\n"
                         f"- 项目版本：`{request['revision_id']}`\n"
                         f"- 生成方式：{'离线静态说明' if mode == 'local' else '静态说明与模型辅助讲解'}\n"
                         f"- API 用量：{'已返回真实 token' if usage['actual'] else usage['note']}\n")
            if usage["actual"]:
                markdown += (f"- 输入 / 输出 token：{usage['prompt_tokens']} / {usage['completion_tokens']}\n"
                             f"- 估算费用：¥{usage['estimated_cost_cny']}，以平台账单为准。\n")
            if limitations:
                markdown += "\n### 处理记录\n\n" + "\n".join("- " + scrub(t) for t in dict.fromkeys(limitations))
            self.store.update_job(job, "running", 90, "保存说明书；超过 5000 字自动生成 Markdown 文档")
            manual = self.store.save_manual(request["revision_id"], revision["project_name"],
                                            markdown, mode, usage, list(dict.fromkeys(limitations)), parts=parts)
            return {"manual_id": manual["id"], "revision_id": request["revision_id"],
                    "character_count": manual["character_count"], "auto_exported": manual["auto_exported"],
                    "export_status": manual["export_status"], "export_error": manual["export_error"]}
        with self.lock:
            if prepared is not None and self.previews.get(request.get('preview_id')) is not preview:
                raise ValueError("发送确认已使用，请重新预览。")
            identifier = self.submit("manual", generate)
            if prepared is not None:
                self.previews.pop(request['preview_id'], None)
            return identifier

    def export_manual(self, identifier: str) -> dict:
        """Serialize manual export retries with project deletion, without API calls."""
        with self.lock:
            return self.store.export_manual(identifier)

    def delete_project(self, project_id: str) -> None:
        """Do not race a running import/manual with deletion."""
        with self.lock:
            if self.pending:
                raise ValueError("请等待当前任务完成，再删除项目。")
            revisions = self.knowledge.list_revisions(project_id)
            self.store.delete_revision_manuals([r.get("id", r.get("revision_id")) for r in revisions])
            self.delete_revision_reviews([r.get("id", r.get("revision_id")) for r in revisions])
            self.delete_production_project(project_id)
            self.store.delete_project_job_content(project_id, [r.get('id', r.get('revision_id')) for r in revisions])
            self.knowledge.delete_project(project_id)
            self.previews.clear()

    def close(self) -> None:
        """Finish already submitted work before releasing the local worker."""
        with self.lock:
            self.closed = True
            execution = self._execution
        if execution is not None:
            execution.close()
        self.executor.shutdown(wait=True)
